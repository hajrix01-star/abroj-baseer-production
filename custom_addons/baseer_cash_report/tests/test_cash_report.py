from unittest.mock import patch

from odoo import Command
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import TransactionCase, tagged

from ..hooks import post_init_hook
from ..models.cash_report import _LEGACY_CASH_MODULE, _LEGACY_REPORT_MODEL


@tagged('post_install', '-at_install')
class TestCashReportViewer(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        company_a = cls.env.company
        company_b, company_c = cls.env['res.company'].create([
            {'name': name, 'currency_id': cls.env.ref('base.SAR').id}
            for name in ('Cash Report Assigned Company', 'Cash Report Other Company')
        ])
        cls.company_a, cls.company_b, cls.company_c = company_a, company_b, company_c
        cls.reader_group = cls.env.ref('baseer_cash_report.group_cash_report_reader')
        cls.accounting_group = cls.env.ref('account.group_account_readonly')
        cls.legacy_group = cls.env.ref('eh_account_base.group_eh_auditor', raise_if_not_found=False)
        group_ids = cls.reader_group.ids + cls.accounting_group.ids
        cls.reader = cls._make_user('native_cash_reader', group_ids + (cls.legacy_group.ids if cls.legacy_group else []))
        cls.viewer = cls.env['baseer.cash.report.viewer'].with_user(cls.reader).with_context(
            allowed_company_ids=company_a.ids,
        )
        cls.filters = {'company_id': company_b.id, 'months': ['2041-04'], 'include_tax': True}

        fixture = cls.env['account.move'].with_context(allowed_company_ids=company_b.ids)
        bank, income = fixture.env['account.account'].create([
            {'code': code, 'name': name, 'account_type': kind, 'company_ids': [Command.set(company_b.ids)]}
            for code, name, kind in [('100100', 'Cash report bank', 'asset_cash'),
                                     ('400100', 'Cash report income', 'income')]
        ])
        journal = fixture.env['account.journal'].create({
            'name': 'Cash report journal', 'code': 'RCW', 'type': 'general', 'company_id': company_b.id,
        })
        move = fixture.create({
            'company_id': company_b.id,
            'journal_id': journal.id,
            'date': '2041-04-04',
            'line_ids': [
                Command.create({'account_id': bank.id, 'debit': 40}),
                Command.create({'account_id': income.id, 'credit': 40}),
            ],
        })
        move._post(soft=False)
        cls.bank_line = move.line_ids.filtered(lambda line: line.account_id == bank)

    @classmethod
    def _make_user(cls, login, group_ids):
        return cls.env['res.users'].with_context(no_reset_password=True).create({
            'name': login,
            'login': login,
            'company_id': cls.company_a.id,
            'company_ids': [Command.set((cls.company_a | cls.company_b).ids)],
            'group_ids': [Command.set(group_ids)],
        })

    def test_non_active_assigned_company_and_native_drill(self):
        bootstrap = self.viewer.bootstrap()
        self.assertEqual({company['id'] for company in bootstrap['companies']},
                         {self.company_a.id, self.company_b.id})
        self.assertEqual(bootstrap['options']['company_id'], self.company_a.id)
        payload = self.viewer.load_report(self.filters)
        self.assertEqual(payload['meta']['company_ids'], self.company_b.ids)
        self.assertEqual(payload['currency']['name'], 'SAR')
        self.assertEqual(payload['meta']['exact_totals']['actual_net_movement'], '40.00')
        self.assertIsNone(payload['meta']['exact_rows']['baseer-total-opening_cash_balance']['amount'])
        action = self.viewer.drill_report(self.filters, 'baseer-total-actual_net_movement', 'month_2041_04')
        self.assertEqual(action['res_model'], 'account.move.line')
        self.assertEqual(action['domain'], [('id', 'in', self.bank_line.ids)])
        self.assertEqual(action['context']['allowed_company_ids'], self.company_b.ids)
        self.assertEqual(self.viewer.env.company, self.company_a)

    def test_cash_movement_menu_is_visible_only_to_report_readers(self):
        menu = self.env.ref('baseer_cash_report.menu_cash_movement')
        self.assertEqual(menu.parent_id, self.env.ref('account.menu_finance_reports'))
        self.assertEqual(menu.action, self.env.ref('baseer_cash_report.action_cash_movement'))
        self.assertEqual(menu.action.tag, 'baseer_cash_movement')
        self.assertEqual(menu.group_ids, self.reader_group)
        accountant = self._make_user('cash_menu_accountant', self.accounting_group.ids)
        menus = self.env['ir.ui.menu']
        self.assertIn(menu.id, menus.with_user(self.reader)._visible_menu_ids())
        self.assertNotIn(menu.id, menus.with_user(accountant)._visible_menu_ids())

    def test_permission_and_options_fail_closed(self):
        legacy_ids = self.legacy_group.ids if self.legacy_group else []
        accountant = self._make_user('native_cash_no_permission', self.accounting_group.ids + legacy_ids)
        with self.assertRaises(AccessError):
            self.viewer.with_user(accountant).bootstrap()
        if not self.legacy_group:
            without_accounting = self._make_user('native_cash_no_accounting', self.reader_group.ids)
            with self.assertRaises(AccessError):
                self.viewer.with_user(without_accounting).load_report(self.filters)

        forged = {**self.filters, 'company_id': self.company_c.id}
        with self.assertRaises(AccessError):
            self.viewer.load_report(forged)
        with self.assertRaises(AccessError):
            self.viewer.drill_report(forged, 'baseer-total-actual_net_movement', 'month_2041_04')
        for invalid in ({**self.filters, 'company_id': True}, {**self.filters, 'include_tax': 1},
                        {**self.filters, 'allowed_company_ids': [self.company_c.id]}):
            with self.subTest(invalid=invalid), self.assertRaises(ValidationError):
                self.viewer.load_report(invalid)
        with self.assertRaises(UserError):
            self.viewer.load_report({**self.filters, 'months': ['2041-04', '2041-04']})
        with self.assertRaises(UserError):
            self.viewer.drill_report(self.filters, 'baseer-total-actual_net_movement', 'month_2041_05')

    def test_seed_access_and_revocation_with_legacy(self):
        if not self.env.ref('baseer_cash_categories.report_cash_categories', raise_if_not_found=False):
            self.skipTest('Requires the installed legacy cash presentation')
        auditor = self._make_user('native_cash_legacy_auditor', self.legacy_group.ids)
        plain = self._make_user('native_cash_legacy_plain', self.accounting_group.ids)
        with self.assertRaises(AccessError):
            self.viewer.with_user(auditor).bootstrap()

        post_init_hook(self.env)
        self.assertIn(self.reader_group, auditor.group_ids)
        self.assertNotIn(self.reader_group, plain.group_ids)
        self.assertEqual(self.viewer.with_user(auditor).bootstrap()['options']['company_id'], self.company_a.id)

        auditor.write({'group_ids': [Command.unlink(self.legacy_group.id), Command.link(self.accounting_group.id)]})
        self.assertIn(self.reader_group, auditor.group_ids)
        with self.assertRaises(AccessError):
            self.viewer.with_user(auditor).bootstrap()

    def test_native_entitlement_after_legacy_adapter_removal(self):
        reader = self._make_user('native_cash_after_adapter', self.reader_group.ids + self.accounting_group.ids)
        accountant = self._make_user('native_cash_unassigned_after_adapter', self.accounting_group.ids)
        viewer = self.viewer.with_user(reader)
        modules = self.env['ir.module.module']
        adapter = modules.search([('name', '=', _LEGACY_CASH_MODULE)], limit=1)
        if not adapter:
            adapter = modules.create({'name': _LEGACY_CASH_MODULE})
        adapter.state = 'uninstalled'

        env_type = type(self.env)
        original_contains = env_type.__contains__
        data_type = type(self.env['ir.model.data'])
        original_lookup = data_type._xmlid_to_res_model_res_id
        menu_xmlid = f'{_LEGACY_CASH_MODULE}.menu_cash_categories'
        report_xmlid = f'{_LEGACY_CASH_MODULE}.report_cash_categories'
        legacy_xmlids = {menu_xmlid: (False, False), report_xmlid: (False, False)}

        def contains(env, model):
            return model == _LEGACY_REPORT_MODEL or original_contains(env, model)

        def lookup(model_data, xmlid, raise_if_not_found=False):
            if xmlid in legacy_xmlids:
                return legacy_xmlids[xmlid]
            return original_lookup(model_data, xmlid, raise_if_not_found=raise_if_not_found)

        with (
            patch.object(env_type, '__contains__', contains),
            patch.object(data_type, '_xmlid_to_res_model_res_id', lookup),
        ):
            self.assertEqual(viewer.bootstrap()['options']['company_id'], self.company_a.id)
            post_init_hook(self.env)
            self.assertNotIn(self.reader_group, accountant.group_ids)
            with self.assertRaises(AccessError):
                self.viewer.with_user(accountant).bootstrap()

            for state in ('installed', 'to upgrade', 'to remove', 'to install'):
                adapter.state = state
                with self.subTest(adapter_state=state), self.assertRaises(AccessError):
                    viewer.bootstrap()

            adapter.state = 'uninstalled'
            for xmlid, model in ((menu_xmlid, 'ir.ui.menu'), (report_xmlid, _LEGACY_REPORT_MODEL)):
                legacy_xmlids[xmlid] = (model, 1)
                with self.subTest(present_xmlid=xmlid), self.assertRaises(AccessError):
                    viewer.bootstrap()
                legacy_xmlids[xmlid] = (False, False)
