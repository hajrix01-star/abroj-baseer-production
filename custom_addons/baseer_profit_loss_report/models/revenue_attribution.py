"""Attribute posted revenue to verified point-of-sale and imported payment channels."""

from collections import Counter
from datetime import date
from decimal import Decimal
import re

from odoo import _, api, models
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.fields import Domain

from .profit_loss import NoorixSourceConflict
from .revenue_channels import (
    UNALLOCATED, allocate_channels, estimate_noorix_net, noorix_gross_channels,
    reconcile_order_amounts, tender_matches_order,
)


class ProfitLossRevenueAttribution(models.AbstractModel):
    _inherit = 'baseer.profit.loss.report'

    def _order_channels(self, order, amount, company, _payment_ids=None):
        """Use original payment method IDs, not channel names or inference."""
        try:
            order.check_access('read')
            if order.company_id != company or order.currency_id != company.currency_id:
                return {UNALLOCATED: ('', amount)}
            payments = order.payment_ids
            payments.check_access('read')
            if _payment_ids is None:
                self.env['pos.payment'].flush_model(['pos_order_id'])
                self.env.cr.execute('SELECT id FROM pos_payment WHERE pos_order_id=%s', [order.id])
                _payment_ids = {item[0] for item in self.env.cr.fetchall()}
            if set(payments.ids) != _payment_ids:
                return {UNALLOCATED: ('', amount)}
            methods = payments.payment_method_id
            methods.check_access('read')
            if any(method.company_id != company for method in methods):
                return {UNALLOCATED: ('', amount)}
            tenders = [
                ('payment_%s' % payment.payment_method_id.id,
                 payment.payment_method_id.name, self._decimal(payment.amount))
                for payment in payments.sorted('id')
            ]
            rounding = self._decimal(company.currency_id.rounding)
            total = self._decimal(order.amount_total)
            total = -abs(total) if order.is_refund else total
            if not tender_matches_order(tenders, total, rounding):
                return {UNALLOCATED: ('', amount)}
            return allocate_channels(amount, tenders, rounding)
        except AccessError:
            return {UNALLOCATED: ('', amount)}

    def _channel_child_ids(self, orders):
        """Fresh identity-only inverse census for already searched POS parents.

        Never a financial source or a visibility grant. Each caller still checks
        each declared child relation's access and exact IDs at the scalar boundary.
        """
        order_ids = sorted(set(orders.ids))
        result = {'lines': {}, 'payments': {}}
        if not order_ids:
            return result
        self.env['pos.order.line'].flush_model(['order_id'])
        self.env['pos.payment'].flush_model(['pos_order_id'])
        for offset in range(0, len(order_ids), 1000):
            selected = order_ids[offset:offset + 1000]
            for key, query in (
                ('lines', 'SELECT order_id, id FROM pos_order_line WHERE order_id=ANY(%s)'),
                ('payments', 'SELECT pos_order_id, id FROM pos_payment WHERE pos_order_id=ANY(%s)'),
            ):
                result[key].update({order_id: set() for order_id in selected})
                self.env.cr.execute(query, [selected])
                while batch := self.env.cr.fetchmany(1000):
                    for order_id, child_id in batch:
                        result[key][order_id].add(child_id)
        return result

    @staticmethod
    def _claim_export_channel(budget, account_id, channel_key):
        if budget is None:
            return
        key = (account_id, channel_key)
        if key not in budget['keys']:
            if len(budget['keys']) >= budget['limit']:
                raise ValidationError(_('The export is limited to 5,000 rows. Narrow the period or selected journals.'))
            budget['keys'].add(key)

    def _native_channel_accounts(self, orders, line_ids_by_order):
        """Prepare unchanged native bases in bounded chunks, then prove accounts.

        Nothing is returned until every child relation, native result identity,
        and account has passed. The caller retains its move/account-local fallback.
        """
        source_ids = []
        for order in orders:
            lines = order.lines
            lines.check_access('read')
            if set(lines.ids) != line_ids_by_order[order.id]:
                raise AccessError(_('POS source is not available.'))
            source_ids.extend(lines.ids)
        if len(set(source_ids)) != len(source_ids):
            raise AccessError(_('POS source is not available.'))
        source_lines = self.env['pos.order.line'].browse(source_ids)
        prepared = {}
        for offset in range(0, len(source_lines), 1000):
            chunk = source_lines[offset:offset + 1000]
            chunk = chunk.with_prefetch(chunk.ids)
            bases = chunk._prepare_tax_base_line_values()
            expected, seen, accounts_by_env = set(chunk.ids), set(), {}
            for base in bases:
                record = base['record']
                if record._name != 'pos.order.line' or len(record) != 1 or record.id not in expected or record.id in seen:
                    raise AccessError(_('POS source is not available.'))
                seen.add(record.id)
                account = base.get('account_id')
                if account:
                    # Keep the exact environment returned by native preparation:
                    # do not change company, user or fiscal-position context.
                    accounts_by_env[account.env] = accounts_by_env.get(account.env, account.browse()) | account
                prepared[record.id] = account
            if seen != expected:
                raise AccessError(_('POS source is not available.'))
            for accounts in accounts_by_env.values():
                accounts.check_access('read')
        return prepared

    def _closed_pos_accounting_amounts(self, orders, move, company, line_ids_by_order,
                                       original_session_move=None):
        """Rebuild the read-only tax bases used by native POS session posting."""
        sessions = orders.session_id
        currency = company.currency_id
        session_move = original_session_move or move
        if (len(sessions) != 1 or sessions.state != 'closed' or sessions.move_id != session_move
                or sessions.company_id != company or sessions.currency_id != currency
                or move.state != 'posted' or move.company_id != company
                or move.currency_id != currency
                or session_move.state != 'posted' or session_move.company_id != company
                or session_move.currency_id != currency or session_move.journal_id != move.journal_id
                or any(order.account_move or order.currency_id != currency for order in orders)):
            return None

        move_lines = move.line_ids
        move_lines.check_access('read')
        Move = self.env['account.move']
        if Move.search_count(Domain('id', '=', move.id) & Domain(
                'line_ids', 'any!', Domain('id', 'not in', move_lines.ids)), limit=1):
            return None
        self._verify_links(move_lines)
        if any(line.company_id != company or line.currency_id != currency for line in move_lines):
            return None
        move_lines.tax_repartition_line_id.check_access('read')
        move_lines.tax_line_id.check_access('read')

        def minor_amount(value):
            return self._decimal(currency.round(value))

        def add(amounts, key, value):
            if value:
                amounts[key] = amounts.get(key, Decimal('0')) + value

        def nonzero(amounts):
            return {key: amount for key, amount in amounts.items() if amount}

        ledger_revenue, ledger_tax = {}, {}
        for line in move_lines:
            if line.tax_repartition_line_id:
                if not line.tax_line_id:
                    return None
                add(ledger_tax, line.tax_line_id.id, self._decimal(line.balance))
            elif line.account_id.account_type in ('income', 'income_other'):
                add(ledger_revenue, line.account_id.id, -self._decimal(line.balance))
        # Saved POS order totals prove the net at order level, but do not
        # disambiguate a historical split between multiple income accounts.
        if len(nonzero(ledger_revenue)) != 1:
            return None
        income_account_id = next(iter(nonzero(ledger_revenue)))

        Tax = self.env['account.tax']
        reconstructed_revenue, reconstructed_tax = {}, {}
        by_order = {}
        for order in orders:
            bases = order.with_context(linked_to_pos=True)._prepare_tax_base_line_values()
            records = [base['record'] for base in bases]
            if (any(record._name != 'pos.order.line' or len(record) != 1 for record in records)
                    or len(records) != len(line_ids_by_order[order.id])
                    or {record.id for record in records} != line_ids_by_order[order.id]):
                return None
            Tax.browse(sorted({tax.id for base in bases for tax in base['tax_ids']})).check_access('read')
            Tax._add_tax_details_in_base_lines(bases, company)
            Tax._round_base_lines_tax_details(bases, company)
            taxes = Tax.browse(sorted({item['tax'].id for base in bases
                                      for item in base['tax_details']['taxes_data']}))
            taxes.check_access('read')
            if any(tax.company_id != company for tax in taxes):
                return None
            order_amounts = {}
            gross = Decimal('0')
            tax_total = Decimal('0')
            for base in bases:
                account = base['account_id']
                account.check_access('read')
                if not account or company not in account.company_ids:
                    return None
                details = base['tax_details']
                sign = base['sign']
                # Same signed base amount as account.tax._prepare_tax_lines.
                # Tags and repartition-line generation are unnecessary here.
                net = -sign * minor_amount(details['total_excluded_currency']
                                           + details['delta_total_excluded_currency'])
                if net and account.id != income_account_id:
                    return None
                gross += net
                add(order_amounts, account.id, net)
                add(reconstructed_revenue, account.id, net)
                for item in details['taxes_data']:
                    if item['is_reverse_charge']:
                        return None
                    value = sign * minor_amount(item['tax_amount_currency'])
                    gross -= value
                    tax_total -= value
                    add(reconstructed_tax, item['tax'].id, value)
            total = minor_amount(order.amount_total)
            saved_tax = minor_amount(order.amount_tax)
            if order.is_refund:
                total, saved_tax = -abs(total), -abs(saved_tax)
            if gross != total or tax_total != saved_tax:
                return None
            by_order[order.id] = order_amounts
        if (nonzero(reconstructed_revenue) != nonzero(ledger_revenue)
                or nonzero(reconstructed_tax) != nonzero(ledger_tax)):
            return None
        return by_order

    def _channel_move_census(self, company, move_ids):
        """Batch only identity checks for the caller's already verified moves."""
        self.env['pos.order'].flush_model(['company_id', 'state', 'account_move', 'session_id'])
        self.env['pos.session'].flush_model(['move_id'])
        self.env.cr.execute('''SELECT COALESCE(o.account_move, s.move_id), array_agg(o.id)
            FROM pos_order o LEFT JOIN pos_session s ON s.id=o.session_id
            WHERE o.company_id=%s AND o.state IN ('paid', 'done', 'invoiced')
              AND (o.account_move=ANY(%s) OR (o.account_move IS NULL AND s.move_id=ANY(%s)))
            GROUP BY 1''', [company.id, move_ids, move_ids])
        orders = {move_id: set(ids) for move_id, ids in self.env.cr.fetchall()}
        self.env['account.partial.reconcile'].flush_model(['debit_move_id', 'credit_move_id'])
        self.env.cr.execute('''WITH linked AS (
            SELECT p.id, d.move_id AS scoped_move, d.move_id AS debit_move, c.move_id AS credit_move
            FROM account_move_line d
            JOIN account_partial_reconcile p ON p.debit_move_id=d.id
            JOIN account_move_line c ON c.id=p.credit_move_id
            WHERE d.move_id=ANY(%s)
            UNION
            SELECT p.id, c.move_id, d.move_id, c.move_id
            FROM account_move_line c
            JOIN account_partial_reconcile p ON p.credit_move_id=c.id
            JOIN account_move_line d ON d.id=p.debit_move_id
            WHERE c.move_id=ANY(%s)
        )
        SELECT scoped_move, array_agg(linked.id) FROM linked
        JOIN account_move dm ON dm.id=debit_move
        JOIN account_move cm ON cm.id=credit_move
        WHERE dm.ref LIKE 'POS-%%-ADMIN-CORRECTION-%%' OR cm.ref LIKE 'POS-%%-ADMIN-CORRECTION-%%'
        GROUP BY scoped_move''', [move_ids, move_ids])
        return orders, dict(self.env.cr.fetchall())

    def _pos_correction_pair(self, move, company, partial_ids):
        """Prove one isolated, explicitly reconciled POS correction, or return None.

        The census supplies IDs only. Values and relationships still require
        the caller's ORM access checks.
        """
        if (move.state != 'posted' or move.company_id != company
                or move.currency_id != company.currency_id):
            return None
        move.check_access('read')
        Partial = self.env['account.partial.reconcile']
        suspected = bool((move.ref or '').startswith('POS-') and '-ADMIN-CORRECTION-' in move.ref)
        if not partial_ids:
            return {} if suspected else None
        move_lines = move.line_ids
        move_lines.check_access('read')
        self._verify_links(move_lines)
        if self.env['account.move'].search_count(Domain('id', '=', move.id) & Domain(
                'line_ids', 'any!', Domain('id', 'not in', move_lines.ids)), limit=1):
            return {}
        Partial.browse().check_access('read')
        partials = Partial.browse(partial_ids).exists()
        partials.check_access('read')
        candidates = []
        pattern = re.compile(r'^POS-([1-9][0-9]*)-ADMIN-CORRECTION-([0-9]{8})$')
        for partial in partials:
            debit, credit = partial.debit_move_id, partial.credit_move_id
            (debit | credit).check_access('read')
            (debit.move_id | credit.move_id).check_access('read')
            for correction_line, original_line in ((debit, credit), (credit, debit)):
                correction = correction_line.move_id
                match = pattern.fullmatch(correction.ref or '')
                if not match or (move != correction and move != original_line.move_id):
                    continue
                expected = correction.ref + ' / reverse ONLY original closing difference'
                if correction_line.name not in (expected + str(original_line.id),
                                                 expected + ' ' + str(original_line.id)):
                    continue
                candidates.append((partial, original_line, correction_line, match))
        if len(candidates) != 1:
            return {}
        partial, original_line, correction_line, match = candidates[0]
        original, correction = original_line.move_id, correction_line.move_id
        if len(match[1]) > 10:
            return {}
        order_id = int(match[1])
        if order_id > 2147483647:
            return {}
        if (original == correction or original.state != 'posted' or correction.state != 'posted'
                or original.move_type != 'entry' or correction.move_type != 'entry'
                or original.company_id != company or correction.company_id != company
                or original.currency_id != company.currency_id or correction.currency_id != company.currency_id
                or original.journal_id != correction.journal_id
                or original_line.company_id != company or correction_line.company_id != company
                or original_line.currency_id != company.currency_id or correction_line.currency_id != company.currency_id
                or original_line.account_id != correction_line.account_id
                or original_line.account_id.account_type != 'asset_receivable'
                or not original_line.full_reconcile_id
                or original_line.full_reconcile_id != correction_line.full_reconcile_id
                or partial.full_reconcile_id != original_line.full_reconcile_id
                or self._decimal(original_line.balance) >= 0
                or self._decimal(correction_line.balance) != -self._decimal(original_line.balance)
                or self._decimal(partial.amount) != abs(self._decimal(original_line.balance))):
            return {}
        original_line.full_reconcile_id.check_access('read')
        try:
            correction_date = date(int(match[2][:4]), int(match[2][4:6]), int(match[2][6:]))
        except ValueError:
            return {}
        if correction.date != correction_date:
            return {}
        # Both reconciliation endpoints must have exactly this one complete edge.
        for line in (original_line, correction_line):
            self.env.cr.execute('''SELECT id FROM account_partial_reconcile
                WHERE debit_move_id=%s OR credit_move_id=%s''', [line.id, line.id])
            if {row[0] for row in self.env.cr.fetchall()} != {partial.id}:
                return {}
            visible = line.matched_debit_ids | line.matched_credit_ids
            visible.check_access('read')
            if visible.ids != partial.ids:
                return {}
            if (self._decimal(line.amount_currency) != self._decimal(line.balance)
                    or self._decimal(partial.debit_amount_currency) != self._decimal(partial.amount)
                    or self._decimal(partial.credit_amount_currency) != self._decimal(partial.amount)):
                return {}

        # A second correction or a hidden competing reference makes linkage ambiguous.
        ref_prefix = 'POS-%s-ADMIN-CORRECTION-' % order_id
        Move = self.env['account.move']
        refs = Move.search([('company_id', '=', company.id), ('ref', '=like', ref_prefix + '%'),
                            ('state', '!=', 'cancel')])
        refs.check_access('read')
        Move.flush_model(['company_id', 'ref', 'state'])
        self.env.cr.execute('''SELECT id FROM account_move WHERE company_id=%s
            AND ref LIKE %s AND state != 'cancel' ''', [company.id, ref_prefix + '%'])
        if set(refs.ids) != {row[0] for row in self.env.cr.fetchall()} or refs.ids != correction.ids:
            return {}
        Order = self.env['pos.order']
        Order.browse().check_access('read')
        Order.flush_model(['company_id', 'state', 'account_move', 'session_id'])
        self.env['pos.session'].flush_model(['move_id'])
        # The correction must not already own native POS orders by either path.
        self.env.cr.execute('''SELECT o.id FROM pos_order o LEFT JOIN pos_session s ON s.id=o.session_id
            WHERE o.account_move=%s OR s.move_id=%s''', [correction.id, correction.id])
        if self.env.cr.fetchone():
            return {}
        order = Order.browse(order_id).exists()
        order.check_access('read')
        if (not order or order.company_id != company or order.currency_id != company.currency_id
                or order.state not in ('paid', 'done') or order.is_refund or order.is_invoiced
                or order.account_move or self._decimal(order.amount_total) <= 0
                or self._decimal(order.amount_total) != self._decimal(partial.amount)):
            return {}
        session = order.session_id
        session.check_access('read')
        if (not session or session.state != 'closed' or session.company_id != company
                or session.currency_id != company.currency_id or session.move_id != original
                or session.config_id.journal_id != original.journal_id):
            return {}
        orders = Order.search([
            ('company_id', '=', company.id), ('state', 'in', ('paid', 'done', 'invoiced')),
            '|', ('account_move', '=', original.id),
            '&', ('account_move', '=', False), ('session_id.move_id', '=', original.id),
        ])
        orders.check_access('read')
        self.env.cr.execute('''SELECT o.id FROM pos_order o LEFT JOIN pos_session s ON s.id=o.session_id
            WHERE o.state IN ('paid','done','invoiced')
            AND (o.account_move=%s OR (o.account_move IS NULL AND s.move_id=%s))''',
            [original.id, original.id])
        if set(orders.ids) != {row[0] for row in self.env.cr.fetchall()} or order not in orders:
            return {}
        remaining = orders - order
        if (not remaining or remaining.session_id != session
                or any(item.account_move or item.is_invoiced for item in remaining)):
            return {}
        census = self._channel_child_ids(orders)
        self._native_channel_accounts(orders, census['lines'])
        original_basis = self._closed_pos_accounting_amounts(remaining, original, company, census['lines'])
        correction_basis = self._closed_pos_accounting_amounts(
            order, correction, company, census['lines'], original_session_move=original)
        if original_basis is None or correction_basis is None:
            return {}
        original_accounts = {key for amounts in original_basis.values() for key, value in amounts.items() if value}
        correction_accounts = {key for amounts in correction_basis.values() for key, value in amounts.items() if value}
        if len(original_accounts) != 1 or original_accounts != correction_accounts:
            return {}
        account_id = next(iter(original_accounts))
        # Every payment must be independently visible and reconcilable to its order.
        for item in orders:
            portions = self._order_channels(item, original_basis[item.id].get(account_id, Decimal('0'))
                                            if item != order else correction_basis[item.id].get(account_id, Decimal('0')),
                                            company, _payment_ids=census['payments'][item.id])
            if not portions or UNALLOCATED in portions:
                return {}
        return {
            original.id: (remaining, original_basis, census),
            correction.id: (order, correction_basis, census),
        }

    @api.model
    def _revenue_channels(self, company, domain, provenance=None, _export_channel_budget=None,
                          _tax_evidence=None, payment_scope=None):
        """Only attribute a whole move/account after exact POS net matching."""
        currency = company.currency_id
        partial_move_ids = set()
        if payment_scope is not None:
            alloc = self._collect_payment_allocations(
                company, payment_scope['start'], payment_scope['end'],
                payment_scope['journal_ids'], extra_domain=payment_scope.get('extra_domain'),
                derive=True,
            )
            lines = alloc['lines']
            effective_domain = Domain('id', 'in', lines.ids) if lines else Domain.FALSE
            posted_by_move_account = {}
            for line, (num, den) in alloc['line_ratios']:
                key = (line.move_id.id, line.account_id.id)
                scaled_bal = (
                    self._scale_amount(self._decimal(line.debit), num, den, currency)
                    - self._scale_amount(self._decimal(line.credit), num, den, currency)
                )
                posted_by_move_account[key] = posted_by_move_account.get(key, Decimal('0')) - scaled_bal
            partial_move_ids = {
                move_id for move_id, (num, den) in alloc['ratio_by_move_id'].items()
                if num != den
            }
        else:
            lines = self.env['account.move.line'].search(domain)
            self._verify_links(lines)
            effective_domain = domain
            posted_by_move_account = {}
            for line in lines:
                key = (line.move_id.id, line.account_id.id)
                posted_by_move_account[key] = posted_by_move_account.get(key, Decimal('0')) - self._decimal(line.balance)
        grouped = dict(posted_by_move_account)
        noorix = {}
        method_by_account = {}
        approved_mappings = []
        inclusive = self.env.context.get('_baseer_pl_inclusive')
        if inclusive:
            # Reuse verified data only if this page contains exactly the same
            # visible source lines. Different pages require a fresh proof.
            if (_tax_evidence and _tax_evidence.get('line_ids') == frozenset(lines.ids)
                    and 'adjustments' in _tax_evidence):
                noorix.update(_tax_evidence['noorix_sources'])
                adjustments = _tax_evidence['adjustments']
            elif payment_scope is not None:
                raw_adjustments = (
                    self._inclusive_adjustments(effective_domain, noorix_sources=noorix)
                    if lines else {}
                )
                ratio_by_line = alloc['ratio_by_line_id']
                adjustments = {}
                for line, delta in raw_adjustments.items():
                    num, den = ratio_by_line.get(line.id, (Decimal('1'), Decimal('1')))
                    scaled = self._scale_amount(delta, num, den, currency)
                    if scaled:
                        adjustments[line] = scaled
            else:
                adjustments = self._inclusive_adjustments(domain, noorix_sources=noorix)
            for line, delta in adjustments.items():
                key = (line.move_id.id, line.account_id.id)
                grouped[key] = grouped.get(key, Decimal('0')) + delta
        dates = [line.date for line in lines if line.date]
        if dates and not inclusive:
            try:
                noorix, _incomplete = self._verified_noorix_gross_channels(
                    company, min(dates), max(dates), effective_domain)
            except AccessError:
                # Report-only users retain the posted net, without learning
                # whether an inaccessible source or evidence record exists.
                noorix = {}
        if noorix and dates:
            if inclusive:
                method_by_account = self._noorix_payment_methods(company)
            try:
                approved_mappings = self._noorix_display_mappings(company, min(dates), max(dates))
            except AccessError:
                if inclusive:
                    raise
                noorix = {}
        result = {}
        # Only IDs are reused within this invocation; no context, cross-request,
        # amount or visibility cache. Guard failures retain their original scope.
        child_ids = {'lines': {}, 'payments': {}}
        accounting_amounts = {}
        correction_pairs = {}
        order_census = None
        for (move_id, account_id), amount in grouped.items():
            allocation = {UNALLOCATED: ('', amount)}
            if move_id in partial_move_ids:
                target = result.setdefault(account_id, {})
                for key, (name, value) in allocation.items():
                    self._claim_export_channel(_export_channel_budget, account_id, key)
                    if provenance is not None:
                        provenance.append({'move_id': move_id, 'account_id': account_id,
                                           'channel_key': key, 'name': name, 'value': value})
                    previous = target.get(key, (name, Decimal('0')))
                    target[key] = (name, previous[1] + value)
                continue
            posted_net = posted_by_move_account.get((move_id, account_id), Decimal('0'))
            source = noorix.get((move_id, account_id))
            if source is not None and not inclusive:
                source_channels, _funding_accounts = source
                move = lines.env['account.move'].browse(move_id)
                estimated = self._noorix_net_estimate(move, company, posted_net,
                                                       source_channels, approved_mappings)
                if estimated is not None:
                    allocation = estimated
                source = False  # Do not mix this source with POS attribution.
            if source:
                source_channels, funding_accounts = source
                names = {
                    'cash': ('نقدي', 'Cash'), 'bank': ('بنك', 'Bank'),
                    'keeta': ('كيتا', 'Keeta'), 'hunger': ('هنقرستيشن', 'HungerStation'),
                    'jahez': ('جاهز', 'Jahez'),
                }
                arabic = (self.env.lang or '').startswith('ar')
                allocation = {}
                account_counts = Counter(funding_accounts.values())
                for key, value in source_channels.items():
                    account_id_for_channel = funding_accounts[key]
                    source_date = lines.env['account.move'].browse(move_id).date
                    selected = [item for item in approved_mappings
                                if item[0] == key and item[1] <= source_date <= item[2]]
                    if selected:
                        method = selected[0][3]
                    else:
                        method = (method_by_account.get(account_id_for_channel)
                                  if account_counts[account_id_for_channel] == 1 else None)
                    channel = 'payment_' + str(method.id) if method else 'noorix_' + key
                    name = method.display_name if method else names[key][0 if arabic else 1]
                    previous = allocation.get(channel, (name, Decimal('0')))
                    allocation[channel] = (name, previous[1] + value)
            if source is None and not (not inclusive and
                                       'NOORIX-SALES' in (lines.env['account.move'].browse(move_id).ref or '').upper()):
                try:
                    Order = self.env['pos.order']
                    Order.browse().check_access('read')
                    if order_census is None:
                        move_ids = sorted({key[0] for key in grouped})
                        move_orders, correction_census = self._channel_move_census(company, move_ids)
                        verified_orders = Order.search([
                            ('id', 'in', sorted({order_id for ids in move_orders.values() for order_id in ids})),
                            ('company_id', '=', company.id), ('state', 'in', ('paid', 'done', 'invoiced')),
                        ])
                        order_rank = {order_id: index for index, order_id in enumerate(verified_orders.ids)}
                        order_census = move_orders
                    order_ids = order_census.get(move_id, set())
                    # Rules may silently hide some orders. IDs are used only to
                    # prove completeness, never to expose hidden amounts/names.
                    if not order_ids <= order_rank.keys():
                        raise AccessError(_('POS source is not available.'))
                    orders = Order.browse(sorted(order_ids, key=order_rank.__getitem__))
                    orders.check_access('read')
                    orders.session_id.check_access('read')
                    if move_id not in correction_pairs:
                        try:
                            pair = self._pos_correction_pair(
                                lines.env['account.move'].browse(move_id), company,
                                correction_census.get(move_id, []))
                        except UserError:
                            # A failed correction proof must not fall back to an
                            # ordinary POS attribution of the same source.
                            pair = {}
                        correction_pairs[move_id] = pair
                        if pair:
                            correction_pairs.update({key: pair for key in pair})
                    pair = correction_pairs[move_id]
                    order_amounts = None
                    payment_census = child_ids['payments']
                    if pair is not None:
                        if move_id in pair:
                            pair_orders, basis, census = pair[move_id]
                            rebuilt = [(item, basis[item.id].get(account_id, Decimal('0'))) for item in pair_orders]
                            if sum((net for _order, net in rebuilt), Decimal('0')) == posted_net:
                                order_amounts = rebuilt
                                payment_census = census['payments']
                    else:
                        missing = orders.filtered(lambda order: order.id not in child_ids['lines'])
                        if missing:
                            census = self._channel_child_ids(missing)
                            for key in child_ids:
                                child_ids[key].update(census[key])
                        prepared_accounts = self._native_channel_accounts(orders, child_ids['lines'])
                        order_amounts = []
                        for order in orders:
                            net = Decimal('0')
                            for source in order.lines:
                                account = prepared_accounts[source.id]
                                if account and account.id == account_id:
                                    subtotal = self._decimal(source.price_subtotal)
                                    net += -abs(subtotal) if order.is_refund else subtotal
                            order_amounts.append((order, net))
                        order_amounts = reconcile_order_amounts(
                            order_amounts, posted_net, self._decimal(company.currency_id.rounding))
                        if order_amounts is None and orders:
                            if move_id not in accounting_amounts:
                                move = lines.env['account.move'].browse(move_id)
                                try:
                                    accounting_amounts[move_id] = self._closed_pos_accounting_amounts(
                                        orders, move, company, child_ids['lines'])
                                except UserError:
                                    accounting_amounts[move_id] = None
                            recovered = accounting_amounts[move_id]
                            if recovered is not None:
                                rebuilt = [(order, recovered[order.id].get(account_id, Decimal('0')))
                                           for order in orders]
                                if sum((net for _order, net in rebuilt), Decimal('0')) == posted_net:
                                    order_amounts = rebuilt
                    if order_amounts is not None and inclusive:
                        gross_orders = [(order, -abs(self._decimal(order.amount_total)) if order.is_refund
                                         else self._decimal(order.amount_total))
                                        for order, _net in order_amounts]
                        if sum((gross for _order, gross in gross_orders), Decimal('0')) == amount:
                            order_amounts = gross_orders
                        else:
                            order_amounts = None
                    if order_amounts is not None:
                        allocation = {}
                        for order, net in order_amounts:
                            for key, (name, value) in self._order_channels(
                                    order, net, company, _payment_ids=payment_census[order.id]).items():
                                prior = allocation.get(key, (name, Decimal('0')))
                                allocation[key] = (name, prior[1] + value)
                except (AccessError, KeyError):
                    # POS is an optional source for an accounting-only installation.
                    pass
            target = result.setdefault(account_id, {})
            for key, (name, value) in allocation.items():
                self._claim_export_channel(_export_channel_budget, account_id, key)
                if provenance is not None:
                    provenance.append({'move_id': move_id, 'account_id': account_id,
                                       'channel_key': key, 'name': name, 'value': value})
                previous = target.get(key, (name, Decimal('0')))
                target[key] = (name, previous[1] + value)
        return result

    def _noorix_net_estimate(self, move, company, posted_net, source_channels, mappings):
        """Return explicitly labelled management estimates, never actual tax."""
        if (move.move_type != 'entry' or company.currency_id.name != 'SAR'
                or self._decimal(company.currency_id.rounding) != Decimal('0.01')
                or 'pos.order' not in self.env):
            return None
        # Legacy untagged imports lack a stable external identity. If another
        # posted summary names the same source and day, at least one untagged
        # entry prevents us from proving that they represent distinct sales.
        # Test existence only: competitors hidden by record rules are never read.
        ref = move.ref or ''
        branch = re.search(r'NOORIX-SALES[ \t]+([A-Z][A-Z0-9_-]*)[ \t]+', ref)
        if not branch:
            return None
        tagged = bool(re.search(r'(?<!\S)src:([A-Za-z0-9_-]+)(?=\s|$)', ref))
        ref_pattern = r'NOORIX-SALES[[:space:]]+' + re.escape(branch[1]) + r'[[:space:]]+'
        self.env['account.move'].flush_model(['company_id', 'state', 'date', 'ref'])
        self.env.cr.execute('''SELECT 1 FROM account_move
                               WHERE company_id=%s AND state='posted' AND date=%s AND id<>%s
                                 AND ref ~ %s
                                 AND (%s OR ref !~ %s)
                               LIMIT 1''', [company.id, move.date, move.id, ref_pattern,
                                            not tagged, r'(^|[[:space:]])src:[A-Za-z0-9_-]+([[:space:]]|$)'])
        if self.env.cr.fetchone():
            return None
        # An existence-only census prevents duplicate attribution even if a POS
        # order is hidden by a record rule; no hidden values are disclosed.
        self.env['pos.order'].flush_model(['account_move', 'session_id'])
        self.env['pos.session'].flush_model(['move_id'])
        self.env.cr.execute('''SELECT 1 FROM pos_order o LEFT JOIN pos_session s ON s.id=o.session_id
                               WHERE o.account_move=%s OR s.move_id=%s LIMIT 1''', [move.id, move.id])
        if self.env.cr.fetchone():
            return None
        by_method, methods = {}, {}
        for key, gross in source_channels.items():
            selected = [item for item in mappings if item[0] == key and item[1] <= move.date <= item[2]]
            if len(selected) != 1 or not selected[0][3]:
                return None
            method = selected[0][3]
            if method.company_id != company or method.id in methods:
                return None
            methods[method.id] = method
            by_method[method.id] = gross
        portions = estimate_noorix_net(posted_net, by_method)
        if portions is None:
            return None
        ar = (self.env.lang or '').startswith('ar')
        suffix = ' — تقديري إداري' if ar else ' — management estimate'
        return {'estimated_payment_%s' % method_id:
                (methods[method_id].display_name + suffix, amount)
                for method_id, amount in portions.items()}

    def _noorix_display_mappings(self, company, start, end):
        """Load only authorized, explicit mappings; unavailable methods remain separate."""
        Mapping = self.env['baseer.pl.noorix.channel.mapping']
        mappings = Mapping.search([('company_id', '=', company.id), ('date_from', '<=', end),
                                   ('date_to', '>=', start)])
        mappings.check_access('read')
        Mapping.flush_model(['company_id', 'date_from', 'date_to'])
        self.env.cr.execute('''SELECT id FROM baseer_pl_noorix_channel_mapping
            WHERE company_id=%s AND date_from<=%s AND date_to>=%s''', [company.id, end, start])
        if set(mappings.ids) != {row[0] for row in self.env.cr.fetchall()}:
            raise AccessError(_('A payment display mapping is not available.'))
        if not mappings:
            return []
        active = mappings.filtered(lambda item: not item.revoked)
        for index, mapping in enumerate(active):
            if any(other.date_from <= mapping.date_to and other.date_to >= mapping.date_from
                   and (other.source_channel == mapping.source_channel
                        or other.payment_method_id == mapping.payment_method_id)
                   for other in active[index + 1:]):
                raise ValidationError(_('Conflicting payment display mappings require review.'))
        try:
            Method = self.env['pos.payment.method'].with_context(active_test=False)
            methods = Method.search([('company_id', '=', company.id),
                                     ('id', 'in', mappings.mapped('payment_method_id'))])
            methods.check_access('read')
            by_id = {method.id: method for method in methods}
        except (AccessError, KeyError):
            by_id = {}
        return [(mapping.source_channel, mapping.date_from, mapping.date_to,
                 None if mapping.revoked else by_id.get(mapping.payment_method_id))
                for mapping in mappings.sorted(key=lambda item: (item.revoked, item.id))]

    @api.model
    def _verified_noorix_gross_channels(self, company, start, end, domain):
        """Prove only selected Noorix entries, without reading unrelated amounts."""
        if 'baseer.noorix.sales.evidence' not in self.env:
            return {}, []
        Line = self.env['account.move.line']
        scoped = Line.search(domain)
        self._verify_links(scoped)
        moves = scoped.mapped('move_id').filtered(
            lambda move: 'NOORIX-SALES' in (move.ref or '').upper())
        if not moves:
            return {}, []
        Evidence = self.env['baseer.noorix.sales.evidence'].with_company(company)
        Evidence.check_access('read')
        Evidence._ledger_check_complete_lines(moves)
        candidates = Evidence._ledger_tax_candidates(moves)
        evidence = Evidence.search([('move_id', 'in', moves.ids)])
        # Existence-only guard; no hidden identity or value is exposed.
        self.env.cr.execute(
            'SELECT 1 FROM baseer_noorix_sales_evidence WHERE move_id=ANY(%s) AND NOT (id=ANY(%s)) LIMIT 1',
            [moves.ids, evidence.ids])
        if self.env.cr.fetchone():
            raise AccessError(_('A Noorix source has inaccessible reporting evidence.'))
        evidence_amounts = evidence._validated_amounts()
        by_move = {}
        for line in scoped:
            by_move.setdefault(line.move_id.id, set()).add(line.account_id.id)
        sources, incomplete = {}, []
        seen = set()
        Move = self.env['account.move']
        for move in moves:
            try:
                if move.reversed_entry_id or Move.search_count(
                        Domain('id', '=', move.id) & Domain('reversal_move_ids', 'any!', Domain([])), limit=1):
                    incomplete.append(move.id)
                    continue
                identity = Evidence._ledger_source_identity(move, company)
                if identity in seen:
                    raise NoorixSourceConflict(_('A Noorix source identity is represented more than once.'))
                seen.add(identity)
                # Existing tagged source identities must be unique across the
                # company even if a competing entry is outside these journals.
                source_id = identity[2]
                if isinstance(source_id, str):
                    search = [('company_id', '=', company.id), ('state', '=', 'posted'),
                              ('ref', 'ilike', 'src:' + source_id)]
                    visible = Move.search(search).filtered(
                        lambda other: source_id in re.findall(r'(?<!\S)src:([A-Za-z0-9_-]+)(?=\s|$)', other.ref or '', re.IGNORECASE))
                    Move.flush_model(['company_id', 'state', 'ref'])
                    self.env.cr.execute(
                        'SELECT id FROM account_move WHERE company_id=%s AND state=%s AND ref ~ %s',
                        [company.id, 'posted', r'(^|[[:space:]])[sS][rR][cC]:' + source_id + r'([[:space:]]|$)'])
                    if set(visible.ids) != {row[0] for row in self.env.cr.fetchall()}:
                        raise AccessError(_('A competing Noorix source is not available.'))
                    for other in visible - move:
                        tokens = re.findall(r'(?<!\S)src:([A-Za-z0-9_-]+)(?=\s|$)', other.ref or '')
                        if tokens == [source_id] and Evidence._ledger_source_identity(other, company) == identity:
                            raise NoorixSourceConflict(_('A Noorix source identity is represented more than once.'))
                linked = evidence.filtered(lambda item: item.move_id == move)
                if len(linked) > 1:
                    raise NoorixSourceConflict(_('A Noorix entry has conflicting evidence.'))
                if linked:
                    amount = evidence_amounts[linked.id]
                elif not any(line.tax_ids or line.tax_line_id or line.tax_repartition_line_id or line.tax_tag_ids
                             for line in move.line_ids):
                    amount = self._noorix_untaxed_amount(move, company)
                else:
                    amount = Evidence._ledger_sales_amount(move, company, candidates)
                result = noorix_gross_channels({'original': True, 'move': move, 'amount': amount}, company)
                if result is None or result[0] not in by_move[move.id]:
                    incomplete.append(move.id)
                    continue
                account_id, amounts, funding_accounts = result
                sources[(move.id, account_id)] = (amounts, funding_accounts)
            except NoorixSourceConflict:
                raise
            except ValidationError:
                # Unsupported selected entries remain visible as incomplete.
                # The inclusive amount collector will refuse ambiguity.
                incomplete.append(move.id)
        return sources, incomplete

    def _noorix_untaxed_amount(self, move, company):
        """Prove an original, all-visible, untaxed sales and funding entry."""
        error = _('The Noorix source is not a proved tax-free sale.')
        revenue = funding = Decimal('0')
        for line in move.line_ids:
            line.check_access('read')
            line.account_id.check_access('read')
            line.tax_ids.check_access('read')
            line.tax_line_id.check_access('read')
            line.tax_repartition_line_id.check_access('read')
            line.tax_tag_ids.check_access('read')
            if (line.company_id != company or company not in line.account_id.company_ids
                    or line.currency_id != company.currency_id or line.tax_ids or line.tax_line_id
                    or line.tax_repartition_line_id or line.tax_tag_ids):
                raise ValidationError(error)
            value = self._decimal(line.balance)
            if line.account_id.account_type in ('income', 'income_other'):
                if value > 0:
                    raise ValidationError(error)
                revenue -= value
            elif line.account_id.internal_group == 'asset':
                if value < 0:
                    raise ValidationError(error)
                funding += value
            else:
                raise ValidationError(error)
        if revenue <= 0 or revenue != funding:
            raise ValidationError(error)
        return revenue

    def _noorix_payment_methods(self, company):
        """Match ledger accounts to one visible, explicitly configured POS method."""
        try:
            Method = self.env['pos.payment.method'].with_context(active_test=False)
            methods = Method.search([('company_id', '=', company.id)])
            methods.check_access('read')
            Method.flush_model(['company_id'])
            self.env.cr.execute('SELECT id FROM pos_payment_method WHERE company_id=%s', [company.id])
            if set(methods.ids) != {row[0] for row in self.env.cr.fetchall()}:
                return {}
            methods.journal_id.check_access('read')
            methods.receivable_account_id.check_access('read')
            methods.outstanding_account_id.check_access('read')
            methods.journal_id.default_account_id.check_access('read')
        except AccessError:
            return {}
        candidates = {}
        for method in methods:
            accounts = method.receivable_account_id | method.outstanding_account_id | method.journal_id.default_account_id
            for account in accounts:
                candidates.setdefault(account.id, set()).add(method.id)
        return {account_id: methods.browse(next(iter(ids))) for account_id, ids in candidates.items() if len(ids) == 1}
