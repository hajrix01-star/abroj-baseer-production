"""Log observed POS query profiles in the Odoo integration environment."""
import logging
import os
import re
import time
import traceback
from collections import Counter, defaultdict
from contextlib import contextmanager, nullcontext
from copy import deepcopy
from unittest.mock import patch
from uuid import uuid4

from odoo import Command, fields
from odoo.sql_db import Cursor
from odoo.tests.common import TransactionCase, tagged

_logger = logging.getLogger(__name__)


def _normalize(query):
    # Never interpolate parameters: only statement structure is useful here.
    query = str(getattr(query, 'code', query))
    query = re.sub(r"'(?:''|[^'])*'", '?', query)
    query = re.sub(r'\b\d+(?:\.\d+)?\b', '?', query)
    query = re.sub(r'%\([^)]+\)s|%s', '?', query)
    query = re.sub(r'\(\s*\?(?:\s*,\s*\?)+\s*\)', '(?)', query)
    return re.sub(r'\s+', ' ', query).strip()


def _sites():
    result = []
    for frame in traceback.extract_stack()[:-2]:
        path = frame.filename
        match = re.search(r'/(?:addons|custom_addons|baseer-addons)/(.+)$', path)
        if match:
            result.append('%s:%s:%s' % (match.group(1), frame.lineno, frame.name))
    return tuple(result[-3:])


@contextmanager
def _query_profile():
    stats = {'total': 0, 'verbs': Counter(), 'for_update': 0,
             'statements': Counter(), 'sites': Counter(), 'statement_sites': defaultdict(Counter)}
    original = Cursor.execute

    def execute(cursor, query, *args, **kwargs):
        normalized = _normalize(query)
        verb_match = re.match(r'\s*(SELECT|INSERT|UPDATE|DELETE)\b', normalized, re.I)
        verb = verb_match.group(1).upper() if verb_match else 'OTHER'
        sites = _sites()
        stats['total'] += 1
        stats['verbs'][verb] += 1
        stats['for_update'] += bool(re.search(r'\bFOR\s+UPDATE\b', normalized, re.I))
        stats['statements'][normalized] += 1
        stats['statement_sites'][normalized][sites] += 1
        stats['sites'][sites[-1] if sites else '<no addons frame>'] += 1
        return original(cursor, query, *args, **kwargs)

    start = time.perf_counter()
    try:
        with patch.object(Cursor, 'execute', execute):
            yield stats
    finally:
        stats['elapsed'] = time.perf_counter() - start


def _report(name, lines, stats, paid=False):
    verbs = stats['verbs']
    _logger.warning('BASEER_SYNC_PROFILE scenario=%s lines=%s total=%s SELECT=%s INSERT=%s UPDATE=%s DELETE=%s OTHER=%s FOR_UPDATE=%s elapsed=%.3fs',
                    name, lines, stats['total'], verbs['SELECT'], verbs['INSERT'],
                    verbs['UPDATE'], verbs['DELETE'], verbs['OTHER'], stats['for_update'], stats['elapsed'])
    for statement, count in stats['statements'].most_common(40 if paid else 30):
        sites = stats['statement_sites'][statement].most_common(2)
        site_text = ' | '.join('%s x%s' % (' > '.join(site) or '<no addons frame>', n)
                               for site, n in sites)
        _logger.warning('BASEER_SYNC_PROFILE statement scenario=%s count=%s sql=%s sites=%s',
                        name, count, statement[:160], site_text[:400])
    for site, count in stats['sites'].most_common(40 if paid else 25):
        _logger.warning('BASEER_SYNC_PROFILE callsite scenario=%s count=%s site=%s', name, count, site[:400])


@tagged('post_install', '-at_install', 'baseer_sync_profile')
class TestSyncQueryProfile(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        cls.currency = cls.company.currency_id
        cls.income = cls.env['account.account'].search([
            ('company_ids', 'in', cls.company.ids), ('account_type', '=', 'income'),
        ], limit=1)
        if not cls.income:
            cls.income = cls.env['account.account'].create({
                'name': 'Profile income', 'code': '987650', 'account_type': 'income',
                'company_ids': [Command.set(cls.company.ids)],
            })
        cls.tax = cls.env['account.tax'].create({
            'name': 'Profile VAT 15%', 'amount': 15, 'amount_type': 'percent',
            'type_tax_use': 'sale', 'company_id': cls.company.id,
        })
        cls.product = cls.env['product.product'].create({
            'name': 'Profile service', 'type': 'service', 'available_in_pos': True,
            'list_price': 100, 'property_account_income_id': cls.income.id,
            'taxes_id': [Command.set(cls.tax.ids)],
        })
        cls.cashier = cls.env['res.users'].with_context(no_reset_password=True).create({
            'name': 'Profile cashier', 'login': 'profile-' + uuid4().hex,
            'company_id': cls.company.id, 'company_ids': [Command.set(cls.company.ids)],
            'group_ids': [Command.set([cls.env.ref('base.group_user').id,
                                       cls.env.ref('point_of_sale.group_pos_user').id])],
        })

    def _config(self, restaurant, paid=False):
        values = {'name': 'Profile %s' % uuid4().hex, 'module_pos_restaurant': restaurant}
        if 'baseer_substitution_enabled' in self.env['pos.config']._fields:
            values['baseer_substitution_enabled'] = True
        if 'baseer_global_discount_enabled' in self.env['pos.config']._fields:
            discount = self.env['product.product'].create({
                'name': 'Profile discount', 'type': 'service', 'available_in_pos': True,
                'company_id': self.company.id, 'taxes_id': [Command.clear()],
            })
            values.update(baseer_global_discount_enabled=True, baseer_global_discount_product_id=discount.id)
        if restaurant:
            agent = self.env['baseer.print.agent'].create({
                'name': 'Profile agent', 'device_uid': 'profile-' + uuid4().hex,
                'allowed_company_ids': [Command.set(self.company.ids)],
            })
            agent.with_context(baseer_print_internal=True).write({'state': 'online', 'agent_version': '1.4.6'})
            printer = self.env['baseer.print.printer'].with_context(baseer_print_discovery=True).create({
                'name': 'Profile printer', 'agent_id': agent.id, 'active': True,
                'machine_identifier': 'PROFILE-' + uuid4().hex,
                'allowed_company_ids': [Command.set(self.company.ids)],
            })
            values.update(baseer_direct_print_enabled=True, baseer_receipt_printer_id=printer.id,
                          baseer_native_receipt_enabled=False)
        config = self.env['pos.config'].create(values)
        if paid and not config.payment_method_ids.filtered('is_cash_count'):
            suffix = uuid4().hex[:6].upper()
            account = self.env['account.account'].create({
                'name': 'Profile cash', 'code': 'PC' + suffix, 'account_type': 'asset_cash',
                'company_ids': [Command.set(self.company.ids)],
            })
            journal = self.env['account.journal'].create({
                'name': 'Profile cash', 'code': 'P' + suffix[:4], 'type': 'cash',
                'company_id': self.company.id, 'default_account_id': account.id,
            })
            method = self.env['pos.payment.method'].create({
                'name': 'Profile cash', 'is_cash_count': True,
                'journal_id': journal.id, 'company_id': self.company.id,
            })
            config.write({'payment_method_ids': [Command.link(method.id)]})
        if restaurant:
            self.env['baseer.print.route'].create({'pos_config_id': config.id, 'printer_id': printer.id})
        config.open_ui()
        session = config.current_session_id
        session.set_opening_control(0, 'Profile fixture')
        return config, session

    def _line(self):
        totals = self.tax.compute_all(100, self.currency, 1, product=self.product)
        return {'uuid': str(uuid4()), 'product_id': self.product.id, 'qty': 1, 'price_unit': 100,
                'discount': 0, 'price_subtotal': totals['total_excluded'],
                'price_subtotal_incl': totals['total_included'], 'tax_ids': [Command.set(self.tax.ids)],
                'full_product_name': self.product.display_name}

    def _payload(self, session, count, paid=False):
        total = 115 * count
        payload = {'uuid': str(uuid4()), 'session_id': session.id, 'company_id': self.company.id,
                   'user_id': self.cashier.id, 'state': 'paid' if paid else 'draft',
                   'amount_total': total, 'amount_tax': 15 * count, 'amount_paid': total if paid else 0,
                   'amount_return': 0, 'lines': [Command.create(self._line()) for _ in range(count)],
                   'payment_ids': []}
        if paid:
            cash = session.config_id.payment_method_ids.filtered('is_cash_count')[:1]
            self.assertTrue(cash, 'No cash payment method configured')
            payload['payment_ids'] = [Command.create({'payment_method_id': cash.id, 'amount': total,
                                                       'payment_date': fields.Datetime.now()})]
        return payload

    def _run(self, name, count, restaurant=False, paid=False, update=False, kitchen=False, load=False,
             draft_first=False):
        config, session = self._config(restaurant, paid=paid)
        Pos = self.env['pos.order'].with_user(self.cashier).with_context(allowed_company_ids=self.company.ids)
        self.assertFalse(Pos.env.su)
        self.assertFalse(self.cashier.has_group('point_of_sale.group_pos_manager'))
        for repeat in range(2):
            if load:
                with _query_profile() as profile:
                    result = session.with_user(self.cashier).load_data([])
                self.assertTrue(result)
            else:
                payload = self._payload(session, count, paid)
                if update or kitchen or draft_first:
                    draft = deepcopy(payload)
                    if draft_first:
                        draft.update(state='draft', amount_paid=0, payment_ids=[])
                    Pos.sync_from_ui([draft])
                    order = Pos.search([('uuid', '=', payload['uuid'])])
                    self.assertEqual(len(order), 1)
                    if update:
                        payload.update(lines=[Command.create(self._line())], amount_total=115 * (count + 1),
                                       amount_tax=15 * (count + 1))
                    elif kitchen:
                        payload['lines'] = []
                        payload['baseer_preparation_action'] = {
                            'action_uuid': str(uuid4()), 'action_type': 'send',
                            'lines': [{'line_uuid': line.uuid, 'expected_quantity': 0, 'new_quantity': 1,
                                       'reason_code': '', 'reason_note': ''} for line in order.lines],
                        }
                    else:
                        payload['lines'] = []
                with _query_profile() as profile:
                    Pos.sync_from_ui([deepcopy(payload)])
                order = Pos.search([('uuid', '=', payload['uuid'])])
                self.assertEqual(len(order), 1)
                self.assertEqual(len(order.lines), count + int(update))
                self.assertAlmostEqual(order.amount_total, 115 * (count + int(update)), places=2)
                self.assertAlmostEqual(order.amount_tax, 15 * (count + int(update)), places=2)
                if paid:
                    self.assertEqual(order.state, 'paid')
            self.assertGreater(profile['total'], 0)
            if repeat == 1:
                _report(name, count + int(update), profile, paid=paid)
        return profile['total']

    def test_sync_query_profiles(self):
        scenarios = [
            ('draft_5', 5, {}), ('draft_20', 20, {}), ('update_20_add_1', 20, {'update': True}),
            ('paid_5', 5, {'paid': True}), ('paid_20', 20, {'paid': True}),
            ('restaurant_paid_after_draft_5', 5, {'restaurant': True, 'paid': True, 'draft_first': True}),
            ('paid_after_draft_20', 20, {'paid': True, 'draft_first': True}),
            ('restaurant_kitchen_5', 5, {'restaurant': True, 'kitchen': True}),
            ('restaurant_load_data', 0, {'restaurant': True, 'load': True}),
        ]
        _logger.warning('BASEER_SYNC_PROFILE_SKIP scenario=paid_invoice_5 reason=no proven invoiced sync_from_ui payload in tests')
        successes = 0
        totals = {}
        for name, count, options in scenarios:
            try:
                with self.env.cr.savepoint():
                    totals[name] = self._run(name, count, **options)
                successes += 1
            except Exception as exc:
                message = str(exc).replace('\n', '\\n').replace('\r', '\\r')
                _logger.exception('BASEER_SYNC_PROFILE_ERROR scenario=%s error=%s', name, message)
        self.assertGreater(successes, 0, 'No query profiling scenario succeeded')
        for name, limit in (('paid_after_draft_20', 200), ('paid_5', 110), ('draft_20', 150)):
            self.assertIn(name, totals, 'Required profiling scenario failed: %s' % name)
            self.assertLess(totals[name], limit, name)
        self.assertIn('paid_20', totals, 'Required profiling scenario failed: paid_20')
        self.assertLessEqual(totals['paid_20'] - totals['paid_5'], 6 * 15)

    def test_paid_invoice_query_budget(self):
        # Needs the separate invoice-budget workflow (accounting setup); skipped in the main POS sync job.
        if os.environ.get('BASEER_INVOICE_BUDGET') != '1':
            self.skipTest('invoice budget runs only in test-baseer-pos-invoice-budget.yml')
        config, session = self._config(False, paid=True)
        partner = self.env['res.partner'].create({'name': 'Invoice budget customer'})
        Pos = self.env['pos.order'].with_user(self.cashier).with_context(allowed_company_ids=self.company.ids)
        signature_model = type(self.env['account.move'])
        signature = (patch.object(signature_model, '_l10n_sa_get_digital_signature', return_value='test-signature')
                     if hasattr(signature_model, '_l10n_sa_get_digital_signature') else nullcontext())
        totals = []
        with signature:
            for count in (1, 5):
                payload = self._payload(session, count, paid=True)
                payload.update(partner_id=partner.id, to_invoice=True)
                draft = deepcopy(payload)
                draft.update(state='draft', amount_paid=0, payment_ids=[])
                Pos.sync_from_ui([draft])
                payload['lines'] = []
                with _query_profile() as profile:
                    Pos.sync_from_ui([payload])
                order = Pos.search([('uuid', '=', payload['uuid'])])
                self.assertEqual(len(order), 1)
                self.assertEqual(len(order.lines), count)
                self.assertTrue(order.account_move)
                self.assertEqual(order.account_move.state, 'posted')
                self.assertEqual(order.state, 'done')
                totals.append(profile['total'])
        self.assertLessEqual(max(totals), 900)
        self.assertLessEqual(totals[1] - totals[0], 160)
