"""A deliberately incomplete, read-only gross-operations calculator.

Sales come from original invoice/POS sources. Purchases enter only through
the limited, proven cash/bank outflows below; posting a bill or an outstanding
payment alone never creates an operation.
"""

from collections import Counter
from datetime import datetime, time, timedelta
from decimal import Decimal
from hashlib import sha256
import json

from pytz import UTC, timezone
from pytz.exceptions import AmbiguousTimeError, NonExistentTimeError, UnknownTimeZoneError

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, ValidationError

from odoo.addons.baseer_profit_loss_report.models.profit_loss import (
    EXPENSE_KEYS, SECTION_GROUPS, SECTION_KEYS,
)
from odoo.addons.baseer_profit_loss_report.models.revenue_channels import (
    UNALLOCATED, allocate_channels, tender_matches_order,
)


ROW_KEYS = (
    'income', 'cost_of_sales', 'gross_profit', 'expense',
    'net_operating_income', 'other_income', 'other_expense',
    'net_other_income', 'net_income',
)
INVOICE_TYPES = ('out_invoice', 'out_refund', 'out_receipt')
POS_STATES = ('paid', 'done', 'invoiced')
NATIVE_PAYMENT_CENSUS_BATCH_SIZE = 1000
DISPLAY_SECTIONS = {
    'income': ('income',),
    'cost_of_sales': ('expense_direct_cost',),
    'expense': SECTION_GROUPS['expense'],
    'other_income': ('income_other',),
    'other_expense': ('expense_other',),
}
INFORMATIONAL_EXCLUSIONS = frozenset({
    'linked_pos_invoice', 'linked_pos_invoice_not_readded',
    'nonrecoverable_tax_amls_not_readded', 'proven_internal_transfer',
    'unconfirmed_payment_link', 'census_sales_documents',
    'census_pos_orders', 'pos_session_income_not_readded',
    'pos_invoice_reversal_not_readded', 'proven_representative_advance',
    'empty_zero_native_pos_orders',
    'native_pos_tax_rounding',
    'proven_noncash_advance_reclass',
})


class BaseerOperationsReport(models.AbstractModel):
    _name = 'baseer.operations.report'
    _description = 'Baseer Limited Gross Operations Source'

    @staticmethod
    def _decimal(value):
        return Decimal(str(value or 0))

    @staticmethod
    def _pos_totals_consistent(gross, net, tax, total, sign, line_count,
                               rounding):
        # Proven gross allocations must sum exactly to the order header.
        # Legacy line caches may differ from Odoo's global tax allocation;
        # that source is verified separately, never accepted by tolerance.
        # Only the legacy net/tax cross-check may
        # differ by the single minor unit observed in the source.
        return (sign * gross == total
                and abs(sign * net + tax - total)
                <= (rounding if line_count > 1 else Decimal('0')))

    @staticmethod
    def _coverage_complete(excluded):
        """Unknown and unsupported source classes are never silently accepted."""
        return all(not count for key, count in excluded.items()
                   if key not in INFORMATIONAL_EXCLUSIONS)

    @staticmethod
    def _blocking_exclusions(excluded):
        return {key: count for key, count in excluded.items()
                if key not in INFORMATIONAL_EXCLUSIONS and count}

    @api.model
    def _deny_incomplete_source(self):
        raise AccessError(_('An operations source is unavailable or changed while reading.'))

    @api.model
    def _require_read(self, names):
        for name in names:
            self.env[name].browse().check_access('read')

    @api.model
    def _owner_check_read(self, records, read_facts=None):
        """Check read access once per exact record identity in one owner read.

        This is deliberately narrower than a model-ACL cache.  Odoo's
        ``check_access`` also evaluates record rules, so a successful proof is
        retained only for the same Environment, model, operation and record
        ID.  Callers retain their original check location; empty recordsets
        still execute the normal model-level check.
        """
        if read_facts is None or not records:
            records.check_access('read')
            return
        key = (records.env, records._name, 'read')
        known = read_facts.setdefault(key, set())
        pending = set(records.ids) - known
        if pending:
            records.browse(sorted(pending)).check_access('read')
            # Never retain a partial or failed check.
            known.update(pending)

    @api.model
    def _assert_visible(self, table, domain, params, records, read_facts=None):
        """SQL only detects a hidden ID; no unruled amount enters the report."""
        self.env.cr.execute('SELECT id FROM ' + table + ' WHERE ' + domain, params)
        if set(row[0] for row in self.env.cr.fetchall()) != set(records.ids):
            self._deny_incomplete_source()
        self._owner_check_read(records, read_facts)

    @api.model
    def _native_payment_identity_census(self, payments):
        """Read only relation identities for the native-payment proof cache.

        This intentionally has no ORM search, ACL check, eligibility decision,
        or financial validation.  It merely records the raw parent/child edges
        that the scalar proof below will still validate in its original order.
        Missing parents are deliberately absent (rather than cached as empty)
        so their old per-parent proof remains the fallback.
        """
        cache = {'ids': {}, 'partial_edges': {}}

        def chunks(ids):
            for offset in range(0, len(ids), NATIVE_PAYMENT_CENSUS_BATCH_SIZE):
                yield ids[offset:offset + NATIVE_PAYMENT_CENSUS_BATCH_SIZE]

        def add(table, field, rows):
            for record_id, parent_id in rows:
                cache['ids'].setdefault((table, field, parent_id), set()).add(record_id)

        payment_ids = payments.ids
        if not payment_ids:
            return cache
        payment_model = self.env['account.payment']
        move_model = self.env['account.move']
        line_model = self.env['account.move.line']
        partial_model = self.env['account.partial.reconcile']
        payment_model.flush_model(['move_id'])
        move_model.flush_model(['reversed_entry_id'])
        line_model.flush_model(['move_id'])
        partial_model.flush_model(['debit_move_id', 'credit_move_id'])

        payment_moves = set()
        for ids in chunks(payment_ids):
            self.env.cr.execute(
                'SELECT id, move_id FROM account_payment WHERE id=ANY(%s)', [ids])
            rows = self.env.cr.fetchall()
            payment_moves.update(move_id for _payment_id, move_id in rows if move_id)
        if not payment_moves:
            return cache

        def children(table, field, parent_ids):
            for ids in chunks(sorted(parent_ids)):
                self.env.cr.execute(
                    'SELECT id, %s FROM %s WHERE %s=ANY(%%s)' % (field, table, field), [ids])
                rows = self.env.cr.fetchall()
                for parent_id in ids:
                    cache['ids'].setdefault((table, field, parent_id), set())
                add(table, field, rows)

        children('account_move_line', 'move_id', payment_moves)
        children('account_move', 'reversed_entry_id', payment_moves)
        payment_line_ids = set().union(*(
            cache['ids'].get(('account_move_line', 'move_id', move_id), set())
            for move_id in payment_moves
        ))
        if not payment_line_ids:
            return cache

        credit_line_ids = set()
        for ids in chunks(sorted(payment_line_ids)):
            self.env.cr.execute(
                'SELECT id, debit_move_id, credit_move_id '
                'FROM account_partial_reconcile WHERE debit_move_id=ANY(%s)', [ids])
            rows = self.env.cr.fetchall()
            for parent_id in ids:
                cache['ids'].setdefault(
                    ('account_partial_reconcile', 'debit_move_id', parent_id), set())
            for partial_id, debit_id, credit_id in rows:
                cache['ids'].setdefault(
                    ('account_partial_reconcile', 'debit_move_id', debit_id), set()).add(partial_id)
                cache['partial_edges'][partial_id] = (debit_id, credit_id)
                if credit_id:
                    credit_line_ids.add(credit_id)
        if not credit_line_ids:
            return cache

        bill_moves = set()
        for ids in chunks(sorted(credit_line_ids)):
            self.env.cr.execute(
                'SELECT id, move_id FROM account_move_line WHERE id=ANY(%s)', [ids])
            bill_moves.update(move_id for _line_id, move_id in self.env.cr.fetchall() if move_id)
            self.env.cr.execute(
                'SELECT id, debit_move_id, credit_move_id '
                'FROM account_partial_reconcile WHERE credit_move_id=ANY(%s)', [ids])
            rows = self.env.cr.fetchall()
            for parent_id in ids:
                cache['ids'].setdefault(
                    ('account_partial_reconcile', 'credit_move_id', parent_id), set())
            for partial_id, debit_id, credit_id in rows:
                cache['ids'].setdefault(
                    ('account_partial_reconcile', 'credit_move_id', credit_id), set()).add(partial_id)
                cache['partial_edges'][partial_id] = (debit_id, credit_id)
        if bill_moves:
            children('account_move_line', 'move_id', bill_moves)
            children('account_move', 'reversed_entry_id', bill_moves)
            # A hint only: stored-field access remains lazy at the original
            # scalar bill point below.  Keep each prefetch set bounded and do
            # not use it as an access or eligibility proof.
            cache['bill_move_prefetch_groups'] = tuple(
                tuple(ids) for ids in chunks(sorted(bill_moves))
            )
        return cache

    @api.model
    def _native_payment_cached_visible(self, cache, table, field, parent_id, records,
                                       read_facts=None):
        """Use a raw identity census only when it proves this exact edge."""
        key = (table, field, parent_id)
        if key not in cache['ids']:
            return False
        if cache['ids'][key] != set(records.ids):
            self._deny_incomplete_source()
        self._owner_check_read(records, read_facts)
        if table == 'account_partial_reconcile':
            for partial in records:
                if cache['partial_edges'].get(partial.id) != (
                        partial.debit_move_id.id, partial.credit_move_id.id):
                    self._deny_incomplete_source()
        return True

    @api.model
    def _scope(self, filters):
        if not isinstance(filters, dict):
            raise ValidationError(_('Select a report period.'))
        # The existing P&L server-side parser is the period/journal contract.
        # A caller cannot select a different company even if it is allowed.
        scoped = dict(filters)
        if scoped.get('company_id', self.env.company.id) != self.env.company.id:
            raise AccessError(_('Only the active company may be reported.'))
        scoped['company_id'] = self.env.company.id
        pl = self.env['baseer.profit.loss.report']
        company, journal_ids = pl._base_filters(scoped)
        periods, period_control, comparison_control = pl._resolve_periods(company, scoped)
        self._require_read((
            'account.move', 'account.move.line', 'account.account',
            'account.tax', 'account.tax.repartition.line', 'account.journal',
            'pos.order', 'pos.order.line', 'pos.session', 'pos.config',
            'baseer.pos.summary', 'res.partner',
            'product.product', 'account.fiscal.position', 'account.fiscal.position.account',
            'account.bank.statement.line', 'account.partial.reconcile',
            'account.payment',
        ))
        return company, journal_ids, periods, period_control, comparison_control

    @api.model
    def _invoice_records(self, company, start, end, journal_ids):
        domain = [
            ('company_id', '=', company.id), ('state', '=', 'posted'),
            ('move_type', 'in', INVOICE_TYPES),
            ('invoice_date', '>=', start), ('invoice_date', '<=', end),
        ]
        sql = ("company_id=%s AND state='posted' AND move_type IN %s "
               "AND invoice_date >= %s AND invoice_date <= %s")
        params = [company.id, INVOICE_TYPES, start, end]
        if journal_ids:
            domain.append(('journal_id', 'in', journal_ids))
            sql += ' AND journal_id = ANY(%s)'
            params.append(journal_ids)
        moves = self.env['account.move'].search(domain, order='id')
        self.env['account.move'].flush_model([
            'company_id', 'state', 'move_type', 'invoice_date', 'journal_id',
        ])
        self._assert_visible('account_move', sql, params, moves)
        return moves

    @api.model
    def _company_timezone(self, company):
        company.partner_id.check_access('read')
        name = company.partner_id.tz
        if not name:
            calendar = company.resource_calendar_id
            if calendar:
                calendar.check_access('read')
                name = calendar.tz
        if not name:
            self._deny_incomplete_source()
        try:
            return timezone(name)
        except (UnknownTimeZoneError, AttributeError, TypeError):
            self._deny_incomplete_source()

    @api.model
    def _local_utc_bounds(self, company, start, end):
        zone = self._company_timezone(company)
        try:
            lower = zone.localize(datetime.combine(start, time.min), is_dst=None)
            upper = zone.localize(
                datetime.combine(end + timedelta(days=1), time.min),
                is_dst=None,
            )
        except (AmbiguousTimeError, NonExistentTimeError, OverflowError):
            self._deny_incomplete_source()
        return (
            lower.astimezone(UTC).replace(tzinfo=None),
            upper.astimezone(UTC).replace(tzinfo=None),
        )

    @api.model
    def _pos_records(self, company, start, end, journal_ids):
        # Native POS date_order is a real UTC timestamp; external-summary
        # date_order is synthetic and must never be used as its business day.
        lower, upper = self._local_utc_bounds(company, start, end)
        native_domain = [
            ('company_id', '=', company.id), ('source', '=', 'pos'),
            ('state', 'in', POS_STATES),
            ('date_order', '>=', lower), ('date_order', '<', upper),
        ]
        native = self.env['pos.order'].search(native_domain, order='id')
        self.env['pos.order'].flush_model([
            'company_id', 'source', 'state', 'date_order',
        ])
        self._assert_visible(
            'pos_order',
            'company_id=%s AND source=%s AND state IN %s '
            'AND date_order >= %s AND date_order < %s',
            [company.id, 'pos', POS_STATES, lower, upper], native,
        )
        summary_domain = [
            ('company_id', '=', company.id), ('state', '=', 'approved'),
            ('business_date', '>=', start), ('business_date', '<=', end),
        ]
        summaries = self.env['baseer.pos.summary'].search(summary_domain, order='id')
        self.env['baseer.pos.summary'].flush_model([
            'company_id', 'state', 'business_date', 'order_id',
        ])
        self._assert_visible(
            'baseer_pos_summary',
            'company_id=%s AND state=%s AND business_date >= %s '
            'AND business_date <= %s',
            [company.id, 'approved', start, end], summaries,
        )
        summary_ids = []
        for summary in summaries:
            order = summary.order_id
            if summary.zero_sales:
                if (order or summary.session_id or summary.amount_gross
                        or summary.amount_net or summary.amount_tax):
                    self._deny_incomplete_source()
                # An approved no-sales day has no POS order by design.
                continue
            if (not order or order.company_id != company
                    or order.source != 'baseer_summary'
                    or order.state not in POS_STATES
                    or order.baseer_summary_id != summary):
                self._deny_incomplete_source()
            summary_ids.append(order.id)
        if len(summary_ids) != len(set(summary_ids)):
            self._deny_incomplete_source()
        linked = self.env['pos.order'].search([
            ('id', 'in', summary_ids), ('company_id', '=', company.id),
            ('source', '=', 'baseer_summary'), ('state', 'in', POS_STATES),
        ], order='id')
        if set(linked.ids) != set(summary_ids):
            self._deny_incomplete_source()
        linked.check_access('read')
        orders = native | linked
        if journal_ids:
            # Never silently drop an order because its config/journal link is
            # hidden or absent. Verify links before applying the user filter.
            for order in orders:
                session = order.session_id
                if not session or not session.config_id or not session.config_id.journal_id:
                    self._deny_incomplete_source()
                session.check_access('read')
                session.config_id.check_access('read')
                session.config_id.journal_id.check_access('read')
            orders = orders.filtered(
                lambda order: order.session_id.config_id.journal_id.id in journal_ids,
            )
        return orders

    @api.model
    def _invoice_lines(self, move, read_facts=None):
        lines = move.invoice_line_ids
        self._owner_check_read(lines, read_facts)
        source_lines = lines.filtered(lambda line: line.display_type == 'product')
        self.env['account.move.line'].flush_model(['move_id', 'display_type'])
        if read_facts is None:
            self._assert_visible('account_move_line',
                                 'move_id=%s AND display_type=%s',
                                 [move.id, 'product'], source_lines)
        else:
            self._assert_visible('account_move_line',
                                 'move_id=%s AND display_type=%s',
                                 [move.id, 'product'], source_lines,
                                 read_facts=read_facts)
        return source_lines

    @api.model
    def _pos_lines(self, order):
        order.ensure_one()
        return self._pos_lines_batch(order)[order.id]

    @api.model
    def _pos_lines_batch(self, orders):
        """Prove membership per parent, not just the union's line count."""
        orders.check_access('read')
        lines = orders.lines
        lines.check_access('read')
        self.env['pos.order.line'].flush_model(['order_id'])
        self.env.cr.execute(
            'SELECT order_id, id FROM pos_order_line WHERE order_id=ANY(%s)',
            [orders.ids],
        )
        actual = set(self.env.cr.fetchall())
        if actual != {(line.order_id.id, line.id) for line in lines}:
            self._deny_incomplete_source()
        result = {order.id: self.env['pos.order.line'] for order in orders}
        for line in lines:
            result[line.order_id.id] |= line
        return result

    @api.model
    def _is_proven_empty_native_pos_order(self, order, company, lines):
        """An empty native zero order is not a sale or a missing sale line.

        Callers retain the order/session/company checks. Prove inverse links
        with the same SQL-ID/ORM visibility check as sale lines: an invisible
        payment or reversal must never turn into an apparently empty order.
        """
        if (lines or order.source != 'pos'
                or order.currency_id != company.currency_id
                or order.is_refund or order.account_move
                or any(self._decimal(order[name]) != 0 for name in (
                    'amount_total', 'amount_tax', 'amount_paid', 'amount_return',
                ))):
            return False
        self._require_read(('pos.payment',))
        payments = order.payment_ids
        self.env['pos.payment'].flush_model(['pos_order_id'])
        self._assert_visible('pos_payment', 'pos_order_id=%s', [order.id], payments)
        reversals = order.reversed_move_ids
        inverse = order._fields['reversed_move_ids'].inverse_name
        self.env['account.move'].flush_model([inverse])
        self._assert_visible('account_move', inverse + '=%s', [order.id], reversals)
        return not payments and not reversals

    @api.model
    def _native_global_pos_amounts(self, order, company, lines, bases=None):
        """Read Odoo's native tax allocation, without recomputing stored data.

        POS stores rounded display-line totals before distributing global tax
        deltas. Prove that entire cache against the native pipeline, then use
        its final per-line allocation. No unexplained header/line difference
        or cash-rounding amount is admitted by this path.
        """
        # Optional bases are local to _pos_amounts, in the same source context.
        # Accounting's linked_to_pos bases are intentionally never shared here.
        if bases is None:
            bases = lines._prepare_tax_base_line_values()
        return self._native_global_pos_amounts_batch([(order, lines, bases)], company)[order.id]

    @api.model
    def _native_global_pos_amounts_batch(self, order_bases, company):
        """Batch only read-access checks; native tax math stays per order."""
        currency = company.currency_id
        tax_model = self.env['account.tax']
        if len({order.id for order, _lines, _bases in order_bases}) != len(order_bases):
            self._deny_incomplete_source()
        for order, lines, bases in order_bases:
            if (len(bases) != len(lines)
                    or {base['record'].id for base in bases} != set(lines.ids)):
                self._deny_incomplete_source()
            for base in bases:
                if (base['record']._name != 'pos.order.line'
                        or base['record'].order_id != order
                        or base['currency_id'] != currency):
                    self._deny_incomplete_source()
        tax_model.browse(sorted({
            tax.id for _order, _lines, bases in order_bases
            for base in bases for tax in base['tax_ids']
        })).check_access('read')
        for _order, _lines, bases in order_bases:
            tax_model._add_tax_details_in_base_lines(bases, company)
            tax_model._round_base_lines_tax_details(bases, company)
        tax_model.browse(sorted({
            item['tax'].id for _order, _lines, bases in order_bases
            for base in bases for item in base['tax_details']['taxes_data']
        })).check_access('read')
        return {order.id: self._native_global_pos_amounts_from_details(order, company, bases)
                for order, _lines, bases in order_bases}

    @api.model
    def _native_global_pos_amounts_from_details(self, order, company, bases):
        currency = company.currency_id
        pl = self.env['baseer.profit.loss.report']
        tax_model = self.env['account.tax']

        def money(value):
            return Decimal(pl._format_money(self._decimal(value), currency).replace(',', ''))

        net_by_line, gross_by_line = {}, {}
        tax_total = Decimal('0')
        for base in bases:
            line, details = base['record'], base['tax_details']
            # These are the frozen fields used by POS's display-line cache;
            # raw_total_included is not the same rounding operation.
            if (self._decimal(line.price_subtotal) != money(details['total_excluded_currency'])
                    or self._decimal(line.price_subtotal_incl)
                    != money(details['total_included_currency'])):
                self._deny_incomplete_source()
            net = (money(details['total_excluded_currency'])
                   + money(details['delta_total_excluded_currency']))
            tax = sum((money(item['tax_amount_currency'])
                       for item in details['taxes_data']), Decimal('0'))
            net_by_line[line.id], gross_by_line[line.id] = net, net + tax
            tax_total += tax
        native = tax_model._get_tax_totals_summary(
            base_lines=bases, currency=currency, company=company, cash_rounding=None,
        )
        sign = -1 if order.is_refund else 1
        gross = sum(gross_by_line.values(), Decimal('0'))
        if (gross != money(native['total_amount_currency'])
                or tax_total != money(native['tax_amount_currency'])
                or sign * gross != self._decimal(order.amount_total)
                or sign * tax_total != money(order.amount_tax)):
            self._deny_incomplete_source()
        return net_by_line, gross_by_line, money(order.amount_tax)

    @api.model
    def _record(self, sections, section, account, amount, source, event=None,
                read_facts=None):
        self._record_many(
            sections, [(section, account, amount, source, event)], read_facts=read_facts)

    @api.model
    def _record_many(self, sections, entries, read_facts=None):
        # Re-browse in this caller's environment: never inherit a privileged
        # environment from an account passed by another source helper.
        entries = list(entries)
        accounts = self.env['account.account'].browse(sorted({
            account.id for _section, account, _amount, _source, _event in entries
        }))
        self._owner_check_read(accounts, read_facts)
        for section, account, amount, source, event in entries:
            self._record_entry(sections, section, accounts.browse(account.id), amount, source, event)

    @api.model
    def _record_entry(self, sections, section, account, amount, source, event):
        if section not in SECTION_KEYS:
            self._deny_incomplete_source()
        entry = sections[section].setdefault(account.id, {
            'account': account, 'raw': Decimal('0'), 'count': 0,
            'source_counts': Counter(), 'events': [],
        })
        entry['raw'] += amount
        entry['count'] += 1
        entry['source_counts'][source] += 1
        if event is not None:
            entry['events'].append({**event, 'amount': amount})

    @api.model
    def _invoice_amounts(self, move, company, sections, excluded, line_entries=None,
                         read_facts=None):
        self._owner_check_read(move, read_facts)
        self._owner_check_read(move.journal_id, read_facts)
        if move.company_id != company:
            self._deny_incomplete_source()
        # A linked original order may be outside this report period. Compare
        # the unruled link IDs with the visible relation before classifying
        # the invoice; a hidden order must never turn into a second sale.
        self.env['pos.order'].flush_model(['account_move'])
        self.env.cr.execute(
            'SELECT id FROM pos_order WHERE account_move = %s', (move.id,),
        )
        linked_ids = {row[0] for row in self.env.cr.fetchall()}
        linked_orders = self.env['pos.order'].browse(sorted(linked_ids))
        self._owner_check_read(linked_orders, read_facts)
        if linked_ids:
            for order in linked_orders:
                if order.account_move != move or order.company_id != company:
                    self._deny_incomplete_source()
            excluded['linked_pos_invoice'] += 1
            return
        source_lines = self._invoice_lines(move, read_facts=read_facts)
        self._owner_check_read(source_lines.mapped('account_id'), read_facts)
        self._owner_check_read(source_lines.mapped('tax_ids'), read_facts)
        base_lines, _tax_lines = move._get_rounded_base_and_tax_lines()
        self.env['account.tax']._add_accounting_data_in_base_lines_tax_details(
            base_lines, company,
        )
        def money(value):
            return self._decimal(company.currency_id.round(float(value)))

        by_id = {base['record'].id: base for base in base_lines
                 if base['record']._name == 'account.move.line'
                 and base['record'].move_id == move
                 and base['record'].display_type == 'product'}
        if set(by_id) != set(source_lines.ids) or len(by_id) != len(source_lines):
            self._deny_incomplete_source()
        for line in source_lines:
            base = by_id[line.id]
            details = base.get('tax_details') or {}
            if not {'total_excluded', 'delta_total_excluded', 'taxes_data'} <= details.keys():
                self._deny_incomplete_source()
            # Odoo includes the allocated rounding delta in the posted base.
            posted_base = money(details['total_excluded'] + details['delta_total_excluded'])
            if abs(posted_base) != abs(money(line.balance)):
                self._deny_incomplete_source()
            source_tax = Decimal('0')
            for tax_data in details['taxes_data']:
                tax = tax_data.get('tax')
                if not tax:
                    self._deny_incomplete_source()
                self._owner_check_read(tax, read_facts)
                amount = money(tax_data.get('tax_amount'))
                if tax.amount < 0:
                    excluded['unsupported_negative_tax_lines'] += 1
                    source_tax = None
                    break
                reps = tax_data.get('tax_reps_data') or []
                rep_total = Decimal('0')
                for rep in reps:
                    rep_line = rep.get('tax_repartition_line')
                    if rep_line:
                        self._owner_check_read(rep_line, read_facts)
                    rep_account = rep.get('account')
                    if rep_account:
                        self._owner_check_read(rep_account, read_facts)
                    rep_total += money(rep.get('tax_amount'))
                if money(rep_total) != amount:
                    self._deny_incomplete_source()
                # Odoo's signed tax detail may reverse for credit notes. The
                # tax's magnitude is sourced here, then oriented by the actual
                # posted P&L base below; never infer it from a flat VAT rate.
                source_tax += abs(amount)
            if source_tax is None:
                continue
            account = line.account_id
            section = account.account_type
            if section not in SECTION_KEYS:
                excluded['non_pl_invoice_lines'] += 1
                continue
            # The rounded base is in company currency. The source tax is also
            # in company currency; invoice price_total may be foreign currency.
            net = (-self._decimal(line.balance) if section not in EXPENSE_KEYS
                   else self._decimal(line.balance))
            if not net and source_tax:
                excluded['tax_only_invoice_lines'] += 1
                continue
            signed_tax = source_tax.copy_sign(net) if source_tax else Decimal('0')
            if line_entries is not None:
                line_entries.append((line.id, section, account, net + signed_tax))
            self._record(
                sections, section, account, net + signed_tax, 'invoice',
                None if line_entries is not None else {
                    'source_model': 'account.move', 'source_id': move.id,
                    'line_model': 'account.move.line', 'line_id': line.id,
                    'date': fields.Date.to_string(move.invoice_date),
                }, read_facts=read_facts,
            )
        # Tax AML is accounting evidence, never an additional operation.
        self._owner_check_read(move.line_ids.filtered('tax_line_id'), read_facts)
        excluded['nonrecoverable_tax_amls_not_readded'] += len(
            move.line_ids.filtered(
                lambda item: item.tax_line_id and
                item.account_id.account_type in SECTION_KEYS,
            ),
        )

    @api.model
    def _pos_amounts(self, orders, company, sections, excluded):
        """Batch reads and access proofs; native rounding remains per order."""
        orders.check_access('read')
        if not orders:
            return orders
        sessions = orders.session_id
        sessions.check_access('read')
        sessions.config_id.check_access('read')
        sessions.config_id.journal_id.check_access('read')
        closed = sessions.filtered(lambda session: session.state == 'closed')
        closed.move_id.check_access('read')
        eligible = self.env['pos.order']
        for order in orders:
            session = order.session_id
            if (order.company_id != company or not session
                    or not session.config_id or not session.config_id.journal_id
                    or session.company_id != company
                    or (session.state == 'closed' and (
                        not session.move_id or session.move_id.state != 'posted'))):
                self._deny_incomplete_source()
            # Do not start line/tax/account evidence for an excluded currency.
            if order.currency_id != company.currency_id:
                excluded['foreign_pos_orders'] += 1
                continue
            eligible |= order
        summaries = eligible.filtered(lambda order: order.source == 'baseer_summary').baseer_summary_id
        summaries.check_access('read')
        eligible.account_move.check_access('read')
        eligible.reversed_move_ids.check_access('read')
        for order in eligible:
            if order.source == 'baseer_summary':
                summary = order.baseer_summary_id
                if not summary or summary.state != 'approved' or summary.order_id != order:
                    self._deny_incomplete_source()
            if order.account_move:
                if order.account_move.state != 'posted' or order not in order.account_move.pos_order_ids:
                    self._deny_incomplete_source()
                excluded['linked_pos_invoice_not_readded'] += 1
        by_order = self._pos_lines_batch(eligible)
        lines = eligible.lines
        lines.product_id.check_access('read')
        lines.tax_ids.check_access('read')
        self._pos_evidence_taxes(lines)
        self._pos_evidence_fiscal_positions(eligible.fiscal_position_id)
        account_by_line = {}
        bases_by_order = {}
        prefetch_line_ids = lines._ids
        for order in eligible:
            # Retain the complete batch prefetch set while each native tax
            # calculation still receives this order's lines only.
            order_lines = by_order[order.id].with_prefetch(prefetch_line_ids)
            bases = order_lines._prepare_tax_base_line_values()
            if (len(bases) != len(order_lines)
                    or {base['record'].id for base in bases} != set(order_lines.ids)):
                self._deny_incomplete_source()
            for base in bases:
                line, account = base['record'], base.get('account_id')
                if (line._name != 'pos.order.line' or line.order_id != order
                        or not account or account._name != 'account.account'):
                    self._deny_incomplete_source()
                account_by_line[line.id] = account.id
            bases_by_order[order.id] = bases
        accounts = self.env['account.account'].browse(sorted(set(account_by_line.values())))
        accounts.check_access('read')
        account_by_id = {account.id: account for account in accounts}
        native_amounts = self._native_global_pos_amounts_batch([
            (order, by_order[order.id], bases_by_order[order.id]) for order in eligible
            if by_order[order.id] and order.source == 'pos'
            and company.tax_calculation_rounding_method == 'round_globally'
            and not order.session_id.config_id.cash_rounding
        ], company)
        del bases_by_order
        # Same company/timezone for this invocation, not an inter-call cache.
        zone = self._company_timezone(company) if eligible.filtered(lambda order: order.source != 'baseer_summary') else None
        entries = []
        for order in eligible:
            lines = by_order[order.id]
            if not lines:
                if self._is_proven_empty_native_pos_order(order, company, lines):
                    excluded['empty_zero_native_pos_orders'] += 1
                    continue
                self._deny_incomplete_source()
            sign = -1 if order.is_refund else 1
            gross_by_line = {line.id: self._decimal(line.price_subtotal_incl) for line in lines}
            net_by_line = {line.id: self._decimal(line.price_subtotal) for line in lines}
            source_tax = self._decimal(order.amount_tax)
            if (order.source == 'pos'
                    and company.tax_calculation_rounding_method == 'round_globally'
                    and not order.session_id.config_id.cash_rounding):
                net_by_line, gross_by_line, source_tax = native_amounts[order.id]
                excluded['native_pos_tax_rounding'] += 1
            gross = sum(gross_by_line.values(), Decimal('0'))
            net = sum(net_by_line.values(), Decimal('0'))
            if not self._pos_totals_consistent(
                    gross, net, source_tax, self._decimal(order.amount_total), sign,
                    len(lines), self._decimal(company.currency_id.rounding)):
                self._deny_incomplete_source()
            event_date = (order.baseer_summary_id.business_date if order.source == 'baseer_summary'
                          else fields.Datetime.to_datetime(order.date_order).replace(
                              tzinfo=UTC,
                          ).astimezone(zone).date())
            for line in lines:
                account = account_by_id[account_by_line[line.id]]
                section = account.account_type
                if section not in SECTION_KEYS:
                    excluded['non_pl_pos_lines'] += 1
                    continue
                gross_amount = sign * gross_by_line[line.id]
                amount = -gross_amount if section in EXPENSE_KEYS else gross_amount
                entries.append((section, account, amount, 'pos', {
                    'source_model': ('baseer.pos.summary' if order.source == 'baseer_summary'
                                     else 'pos.order'),
                    'source_id': order.baseer_summary_id.id if order.source == 'baseer_summary' else order.id,
                    'line_model': 'pos.order.line', 'line_id': line.id,
                    'date': fields.Date.to_string(event_date),
                }))
        self._record_many(sections, entries)
        return eligible

    @api.model
    def _direct_exclusions(self, company, start, end, journal_ids,
                           recognized_direct_ids=(), excluded=None, proven_orders=None):
        domain = [
            ('company_id', '=', company.id), ('parent_state', '=', 'posted'),
            ('move_id.move_type', '=', 'entry'),
            ('date', '>=', start), ('date', '<=', end),
            ('account_id.account_type', 'in', SECTION_KEYS),
        ]
        if journal_ids:
            domain.append(('journal_id', 'in', journal_ids))
        lines = self.env['account.move.line'].search(domain)
        sql = (
            'aml.company_id=%s AND aml.parent_state=%s AND m.move_type=%s '
            'AND aml.date >= %s AND aml.date <= %s AND a.account_type IN %s'
        )
        params = [company.id, 'posted', 'entry', start, end, SECTION_KEYS]
        if journal_ids:
            sql += ' AND aml.journal_id = ANY(%s)'
            params.append(journal_ids)
        self.env['account.move.line'].flush_model([
            'company_id', 'parent_state', 'date', 'journal_id', 'move_id', 'account_id',
        ])
        self.env['account.move'].flush_model(['move_type'])
        self.env['account.account'].flush_model(['account_type'])
        self.env.cr.execute(
            'SELECT aml.id FROM account_move_line aml '
            'JOIN account_move m ON m.id=aml.move_id '
            'JOIN account_account a ON a.id=aml.account_id WHERE ' + sql,
            params,
        )
        if set(row[0] for row in self.env.cr.fetchall()) != set(lines.ids):
            self._deny_incomplete_source()
        lines.check_access('read')
        recognized = set(recognized_direct_ids)
        if not recognized.issubset(set(lines.ids)):
            self._deny_incomplete_source()
        # Prove native tax/accounting groups and actual reconciliation links,
        # not display-line caches or reference/amount coincidences.
        secondary = self._proven_pos_secondary_lines(company, lines, proven_orders=proven_orders)
        # Native POS invoicing reverses the order's session recognition.
        # This is not a customer refund and must not become a second event.
        reversals = self._proven_pos_invoice_reversal_lines(company, lines)
        if excluded is not None:
            excluded['pos_session_income_not_readded'] += len(secondary)
            excluded['pos_invoice_reversal_not_readded'] += len(reversals)
        secondary |= reversals
        # Recognized direct bank expenses are not still called unproven AML.
        return len(lines) - len(recognized | secondary)

    @api.model
    def _proven_pos_invoice_reversal_lines(self, company, candidate_lines):
        moves = candidate_lines.move_id
        field = self.env['pos.order']._fields['reversed_move_ids']
        orders = self.env['pos.order'].search([
            ('company_id', '=', company.id), ('reversed_move_ids', 'in', moves.ids),
        ]) if moves else self.env['pos.order']
        if moves:
            self._assert_visible(
                'pos_order', 'id IN (SELECT %s FROM account_move WHERE id = ANY(%%s))' % (
                    field.inverse_name,
                ), [moves.ids], orders,
            )
        proven = set()
        for order in orders:
            invoice = order.account_move
            order.reversed_move_ids.check_access('read')
            invoice.check_access('read')
            if (order.company_id != company or order.state not in POS_STATES
                    or order.currency_id != company.currency_id
                    or not invoice or invoice.state != 'posted'
                    or invoice.company_id != company or order not in invoice.pos_order_ids
                    or invoice.move_type not in ('out_invoice', 'out_refund')):
                continue
            invoice_lines = invoice.line_ids
            self._assert_visible('account_move_line', 'move_id=%s', [invoice.id], invoice_lines)
            invoice_lines.account_id.check_access('read')
            invoice_lines.tax_line_id.check_access('read')
            original = Counter((l.account_id.id, l.tax_line_id.id,
                                -self._decimal(l.balance)) for l in invoice_lines
                               if l.account_id and l.account_id.account_type != 'asset_receivable')
            for move in order.reversed_move_ids & moves:
                move_lines = move.line_ids
                self._assert_visible('account_move_line', 'move_id=%s', [move.id], move_lines)
                move_lines.account_id.check_access('read')
                move_lines.tax_line_id.check_access('read')
                receivable = move_lines.filtered(
                    lambda l: l.account_id.account_type == 'asset_receivable')
                mirrored = Counter((l.account_id.id, l.tax_line_id.id,
                                    self._decimal(l.balance)) for l in move_lines
                                   if l.account_id and l.account_id.account_type != 'asset_receivable')
                if (move.company_id != company or move.state != 'posted'
                        or move.move_type != 'entry' or len(receivable) != 1
                        or move.currency_id != company.currency_id
                        or any(l.company_id != company for l in move_lines)
                        or sum((self._decimal(l.balance) for l in move_lines), Decimal('0'))
                        or not original or mirrored != original
                        or self._decimal(receivable.balance) != -self._decimal(invoice.amount_total_signed)):
                    continue
                proven.update((candidate_lines & move_lines).ids)
        return proven

    @api.model
    def _is_proven_representative_advance(self, company, liquidity, move_lines):
        model_name = 'baseer.procurement.representative.advance'
        account_field = 'baseer_procurement_representative_petty_cash_account_id'
        if account_field not in company._fields:
            return False
        configured = company[account_field]
        configured.check_access('read')
        move = liquidity.move_id
        move.check_access('read')
        self._assert_visible('account_move', 'reversed_entry_id=%s', [move.id], move.reversal_move_ids)
        other = move_lines - liquidity
        records = (self.env[model_name].search([('move_id', '=', move.id)])
                   if model_name in self.env else False)
        if records is not False:
            self._assert_visible(self.env[model_name]._table, 'move_id=%s', [move.id], records)
        if (not records and configured and len(move_lines) == 2 and len(other) == 1
                and move.company_id == company and move.state == 'posted'
                and move.move_type == 'entry' and not move.origin_payment_id
                and not move.statement_line_id and not move.reversed_entry_id
                and not move.reversal_move_ids and move.currency_id == company.currency_id
                and configured.account_type == 'asset_current'
                and other.account_id == configured
                and all(line.company_id == company and line.currency_id == company.currency_id
                        for line in move_lines)
                and self._decimal(liquidity.balance) < 0
                and self._decimal(other.balance) == -self._decimal(liquidity.balance)):
            return True
        if model_name not in self.env:
            return False
        if len(records) != 1 or len(move_lines) != 2:
            return False
        record = records
        other = move_lines - liquidity
        record.payment_journal_id.check_access('read')
        configured = company[account_field]
        configured.check_access('read')
        return bool(
            record.company_id == company and record.state == 'posted'
            and record.movement_type == 'funding'
            and record.currency_id == company.currency_id
            and record.movement_date == liquidity.date
            and record.payment_journal_id.company_id == company
            and record.payment_journal_id.type in ('bank', 'cash')
            and record.payment_journal_id.default_account_id == liquidity.account_id
            and configured and other.account_id == configured
            and configured.account_type == 'asset_current'
            and other.company_id == company
            and self._decimal(record.amount) > 0
            and self._decimal(record.amount) == -self._decimal(liquidity.balance)
            and self._decimal(other.balance) == self._decimal(record.amount)
        )

    @api.model
    def _direct_cash_expenses(self, company, start, end, journal_ids, sections, excluded):
        """Prove posted expenses funded by a single visible cash credit."""
        domain = [('company_id', '=', company.id), ('parent_state', '=', 'posted'),
                  ('date', '>=', start), ('date', '<=', end),
                  ('account_id.account_type', '=', 'asset_cash'), ('balance', '<', 0)]
        if journal_ids:
            domain.append(('journal_id', 'in', journal_ids))
        liquidity_lines = self.env['account.move.line'].search(domain)
        liquidity_lines.check_access('read')
        recognized = set()
        for liquidity in liquidity_lines:
            move = liquidity.move_id
            move.check_access('read')
            lines = move.line_ids
            self._assert_visible('account_move_line', 'move_id=%s', [move.id], lines)
            lines.mapped('account_id').check_access('read')
            self._assert_visible('account_move', 'reversed_entry_id=%s', [move.id], move.reversal_move_ids)
            other = lines - liquidity
            if (not other or move.company_id != company
                    or move.move_type != 'entry' or move.origin_payment_id
                    or move.statement_line_id or move.reversed_entry_id or move.reversal_move_ids
                    or move.currency_id != company.currency_id
                    or any(line.company_id != company or line.currency_id != company.currency_id
                           or line.journal_id != move.journal_id or line.date != move.date
                           for line in lines)
                    or any(line.account_id.account_type not in EXPENSE_KEYS
                           or self._decimal(line.balance) <= 0 for line in other)
                    or sum((self._decimal(line.balance) for line in other), Decimal(0))
                    != -self._decimal(liquidity.balance)):
                continue
            for line in other:
                self._record(sections, line.account_id.account_type, line.account_id,
                             self._decimal(line.balance), 'direct_cash_expense',
                             {'source_model': 'account.move', 'source_id': move.id,
                              'line_model': 'account.move.line', 'line_id': line.id,
                              'payment_move_id': move.id, 'payment_line_id': liquidity.id,
                              'date': fields.Date.to_string(move.date)})
                recognized.add(line.id)
        return recognized

    def _is_grouped_internal_cash_transfer(self, company, move, lines):
        """Recognize a complete manual entry made entirely of paired cash legs."""
        if (len(lines) <= 2 or move.move_type != 'entry' or move.state != 'posted'
                or move.company_id != company
                or move.origin_payment_id or move.statement_line_id or move.reversed_entry_id
                or move.currency_id != company.currency_id or len(lines.account_id) < 2
                or any(line.account_id.account_type != 'asset_cash' or line.company_id != company
                       or line.currency_id != company.currency_id or line.date != move.date
                       or line.journal_id != move.journal_id
                       for line in lines)):
            return False
        self._assert_visible('account_move', 'reversed_entry_id=%s', [move.id], move.reversal_move_ids)
        if move.reversal_move_ids:
            return False
        amounts = [self._decimal(line.balance) for line in lines]
        return (all(amounts) and Counter(amount for amount in amounts if amount > 0)
                == Counter(-amount for amount in amounts if amount < 0))

    def _is_noncash_advance_reclass(self, company, liquidity):
        """A loan opening reclass washes through a cash-typed clearing account."""
        move = liquidity.move_id
        lines = move.line_ids
        other = lines - liquidity
        amount = -self._decimal(liquidity.balance)
        loan = (company['baseer_loan_account_id']
                if 'baseer_loan_account_id' in company._fields else self.env['account.account'])
        if loan:
            loan.check_access('read')
        if (len(lines) != 2 or len(other) != 1 or amount <= 0
                or liquidity.company_id != company or move.company_id != company
                or liquidity.account_id.account_type != 'asset_cash'
                or self._decimal(other.balance) != amount):
            return False
        if loan:
            if other.account_id != loan:
                return False
        elif (other.account_id.account_type != 'asset_receivable'
              or not other.account_id.reconcile):
            return False
        offsets = self.env['account.move.line'].search([
            ('company_id', '=', company.id), ('parent_state', '=', 'posted'),
            ('date', '=', liquidity.date), ('account_id', '=', liquidity.account_id.id),
            ('id', '!=', liquidity.id), ('move_id', '!=', move.id),
        ])
        offsets.check_access('read')
        offsets.mapped('move_id').check_access('read')
        offsets.mapped('account_id').check_access('read')
        for offset in offsets:
            if self._decimal(offset.balance) != amount:
                continue
            offset_lines = offset.move_id.line_ids
            self._assert_visible('account_move_line', 'move_id=%s', [offset.move_id.id], offset_lines)
            offset_lines.mapped('account_id').check_access('read')
            counterpart = offset_lines - offset
            if (len(offset_lines) != 2 or len(counterpart) != 1
                    or offset.move_id.company_id != company
                    or counterpart.account_id != other.account_id
                    or self._decimal(counterpart.balance) != -amount):
                continue
            if (other.partner_id and counterpart.partner_id
                    and other.partner_id != counterpart.partner_id):
                continue
            return True
        return False

    @api.model
    def _liquidity_outflow_exclusions(self, company, start, end, journal_ids,
                                      events_by_liquidity):
        """Conservatively inventory cash decreases not backed by a report event."""
        domain = [
            ('company_id', '=', company.id), ('parent_state', '=', 'posted'),
            ('date', '>=', start), ('date', '<=', end),
            ('account_id.account_type', '=', 'asset_cash'),
            ('balance', '<', 0),
        ]
        sql = (
            'aml.company_id=%s AND aml.parent_state=%s '
            'AND aml.date >= %s AND aml.date <= %s '
            'AND a.account_type=%s AND aml.balance < 0'
        )
        params = [company.id, 'posted', start, end, 'asset_cash']
        if journal_ids:
            domain.append(('journal_id', 'in', journal_ids))
            sql += ' AND aml.journal_id = ANY(%s)'
            params.append(journal_ids)
        lines = self.env['account.move.line'].search(domain)
        self.env['account.move.line'].flush_model([
            'company_id', 'parent_state', 'date', 'journal_id',
            'account_id', 'balance', 'move_id',
        ])
        self.env['account.account'].flush_model(['account_type'])
        self.env.cr.execute(
            'SELECT aml.id FROM account_move_line aml '
            'JOIN account_account a ON a.id=aml.account_id '
            'WHERE ' + sql,
            params,
        )
        if {row[0] for row in self.env.cr.fetchall()} != set(lines.ids):
            self._deny_incomplete_source()
        lines.check_access('read')
        lines.mapped('move_id').check_access('read')
        lines.mapped('account_id').check_access('read')
        lines.mapped('journal_id').check_access('read')
        if not set(events_by_liquidity).issubset(set(lines.ids)):
            self._deny_incomplete_source()
        excluded = Counter()
        for line in lines:
            if line.id in events_by_liquidity:
                events = events_by_liquidity[line.id]
                sources = {(event['source_model'], event['source_id'])
                           for event in events}
                identities = {
                    (event['source_model'], event['source_id'],
                     event['line_model'], event['line_id'], event['date'])
                    for event in events
                }
                if (len(sources) != 1 or len(identities) != len(events)
                        or any(event['date'] != fields.Date.to_string(line.date)
                               for event in events)
                        or sum((event['amount'] for event in events),
                               Decimal('0')) != -self._decimal(line.balance)):
                    self._deny_incomplete_source()
                continue
            move_lines = line.move_id.line_ids
            self._assert_visible('account_move_line', 'move_id=%s',
                                 [line.move_id.id], move_lines)
            move_lines.mapped('account_id').check_access('read')
            # Cash-only entries with proved offsetting legs are internal transfers.
            other = move_lines - line
            if self._is_proven_representative_advance(company, line, move_lines):
                excluded['proven_representative_advance'] += 1
            elif ((len(move_lines) == 2 and len(other) == 1
                   and other.account_id.account_type == 'asset_cash'
                   and other.company_id == company
                   and self._decimal(other.balance) == -self._decimal(line.balance))
                  or self._is_grouped_internal_cash_transfer(company, line.move_id, move_lines)):
                excluded['proven_internal_transfer'] += 1
            elif self._is_noncash_advance_reclass(company, line):
                excluded['proven_noncash_advance_reclass'] += 1
            else:
                excluded['unproven_liquidity_outflow'] += 1
        return excluded

    @api.model
    def _allocate_purchase_event(self, gross_amounts, prior, amount, currency):
        """Allocate one cash event by the change in cumulative rounded targets."""
        total = sum(gross_amounts, Decimal('0'))
        after = prior + amount
        if (not gross_amounts or any(gross <= 0 for gross in gross_amounts)
                or prior < 0 or amount <= 0 or after > total):
            self._deny_incomplete_source()
        def targets(paid):
            remaining_paid = paid
            remaining_gross = total
            result = []
            for gross in gross_amounts[:-1]:
                target = self._decimal(currency.round(float(
                    remaining_paid * gross / remaining_gross,
                )))
                target = min(max(target, Decimal('0')), gross, remaining_paid)
                result.append(target)
                remaining_paid -= target
                remaining_gross -= gross
            result.append(remaining_paid)
            return result

        before_targets = targets(prior)
        after_targets = targets(after)
        allocated = [new - old for new, old in zip(
            after_targets, before_targets, strict=True,
        )]
        if (any(delta < 0 for delta in allocated)
                or any(target > gross for target, gross in zip(
                    after_targets, gross_amounts, strict=True,
                ))
                or sum(allocated, Decimal('0')) != amount):
            self._deny_incomplete_source()
        return allocated

    @api.model
    def _purchase_outflows(self, company, start, end, journal_ids, sections, excluded,
                           claimed_statement_ids=frozenset()):
        """Limited proof: one-line company-currency bill paid by a bank statement.

        Neither a posted bill nor a registered payment on an outstanding
        account is a cash event.  The statement is the unique dated source.
        Unsupported purchase patterns remain outside this incomplete report.
        """
        domain = [
            ('company_id', '=', company.id),
            ('date', '<=', end), ('amount', '<', 0),
        ]
        statements = self.env['account.bank.statement.line'].search(domain, order='id')
        self.env['account.bank.statement.line'].flush_model([
            'company_id', 'move_id', 'amount',
        ])
        # statement.date is related to move.date, not a physical statement
        # table column in Odoo 19.  Compare the unruled joined source IDs.
        self.env['account.move'].flush_model(['date'])
        self.env.cr.execute(
            'SELECT s.id FROM account_bank_statement_line s '
            'JOIN account_move m ON m.id=s.move_id '
            'WHERE s.company_id=%s AND m.date <= %s '
            'AND s.amount < 0',
            [company.id, end],
        )
        if {row[0] for row in self.env.cr.fetchall()} != set(statements.ids):
            self._deny_incomplete_source()
        statements.check_access('read')
        seen = set()
        recognized_direct = set()
        cumulative = {}
        for statement in statements.sorted(lambda item: (item.date, item.id)):
            # Only the owner collector supplies these invocation-local claims,
            # after proving the complete HR bank event. The source ID/ACL
            # census above still includes every statement, including claims.
            if statement.id in claimed_statement_ids:
                continue
            statement.check_access('read')
            journal = statement.journal_id
            journal.check_access('read')
            move = statement.move_id
            move.check_access('read')
            if (statement.id in seen or move.state != 'posted'
                    or move.company_id != company or journal.company_id != company
                    or move.journal_id != journal
                    or journal.type not in ('bank', 'cash')
                    or not journal.default_account_id
                    or journal.default_account_id.account_type != 'asset_cash'):
                self._deny_incomplete_source()
            seen.add(statement.id)
            if statement.currency_id != company.currency_id:
                excluded['foreign_currency_bank_outflow'] += 1
                continue
            lines = move.line_ids
            self.env['account.move.line'].flush_model(['move_id'])
            self._assert_visible(
                'account_move_line', 'move_id=%s', [move.id], lines,
            )
            bank = lines.filtered(
                lambda line: line.account_id == journal.default_account_id,
            )
            counterpart = lines - bank
            amount = -self._decimal(statement.amount)
            if (len(bank) != 1 or self._decimal(bank.balance) != -amount
                    or move.statement_line_id != statement):
                excluded['unproven_bank_outflow'] += 1
                continue
            lines.mapped('account_id').check_access('read')
            if len(counterpart) == 2:
                bases = counterpart.filtered(
                    lambda line: line.account_id.account_type in EXPENSE_KEYS
                    and not line.tax_line_id,
                )
                taxes = counterpart.filtered(lambda line: line.tax_line_id)
                if len(bases) != 1 or len(taxes) != 1:
                    excluded['unsupported_direct_bank_expense'] += 1
                    continue
                base, tax_line = bases, taxes
                tax = tax_line.tax_line_id
                repartition = tax_line.tax_repartition_line_id
                tax.check_access('read')
                repartition.check_access('read')
                if (move.move_type != 'entry' or move.origin_payment_id
                        or statement.payment_ids
                        or any(line.move_id != move or line.company_id != company
                               or line.journal_id != journal
                               or line.currency_id != company.currency_id
                               or line.matched_credit_ids or line.matched_debit_ids
                               for line in lines)
                        or bank.tax_ids or bank.tax_line_id
                        or base.account_id.reconcile or base.tax_ids != tax
                        or tax_line.tax_ids or tax.company_id != company
                        or tax.type_tax_use != 'purchase'
                        or not repartition or repartition.tax_id != tax
                        or repartition.repartition_type != 'tax'
                        or repartition not in tax.invoice_repartition_line_ids
                        or repartition.account_id != tax_line.account_id
                        or tax_line.account_id.account_type in SECTION_KEYS
                        or tax_line.account_id.account_type == 'asset_cash'
                        or self._decimal(base.balance) <= 0
                        or self._decimal(tax_line.balance) <= 0
                        or self._decimal(base.balance)
                           + self._decimal(tax_line.balance) != amount):
                    excluded['unsupported_direct_bank_expense'] += 1
                    continue
                if journal_ids and journal.id not in journal_ids:
                    continue
                if start <= statement.date <= end:
                    self._record(
                        sections, base.account_id.account_type,
                        base.account_id, amount,
                        'cash_statement_direct_taxed' if journal.type == 'cash'
                        else 'bank_statement_direct_taxed',
                        {'source_model': 'account.bank.statement.line',
                         'source_id': statement.id,
                         'line_model': 'account.move.line', 'line_id': base.id,
                         'payment_line_id': bank.id,
                         'date': fields.Date.to_string(statement.date)},
                    )
                    recognized_direct.add(base.id)
                continue
            if (len(counterpart) != 1
                    or self._decimal(counterpart.balance) != amount):
                excluded['unproven_bank_outflow'] += 1
                continue
            if counterpart.account_id.account_type in EXPENSE_KEYS:
                if (move.move_type != 'entry' or move.origin_payment_id
                        or statement.payment_ids
                        or any(line.company_id != company or line.tax_line_id
                               or line.tax_ids or line.tax_tag_ids for line in lines)
                        or counterpart.account_id.reconcile
                        or counterpart.matched_credit_ids
                        or counterpart.matched_debit_ids):
                    excluded['unsupported_direct_bank_expense'] += 1
                    continue
                if journal_ids and journal.id not in journal_ids:
                    continue
                if start <= statement.date <= end:
                    self._record(
                        sections, counterpart.account_id.account_type,
                        counterpart.account_id, amount,
                        'cash_statement_direct' if journal.type == 'cash'
                        else 'bank_statement_direct',
                        {'source_model': 'account.bank.statement.line',
                         'source_id': statement.id,
                         'line_model': 'account.move.line',
                         'line_id': counterpart.id,
                         'payment_line_id': bank.id,
                         'date': fields.Date.to_string(statement.date)},
                    )
                    recognized_direct.add(counterpart.id)
                continue
            if journal.type != 'bank':
                excluded['non_purchase_cash_outflow'] += 1
                continue
            if journal_ids:
                excluded['purchase_journal_filter_unproven'] += 1
                continue
            if (counterpart.account_id.account_type == 'asset_current'
                  and counterpart.account_id.reconcile):
                # The bank has cleared an outstanding payment.  That payment
                # must already be matched to exactly one bill for this slice.
                clearing = counterpart.matched_credit_ids
                self._assert_visible(
                    'account_partial_reconcile', 'debit_move_id=%s',
                    [counterpart.id], clearing,
                )
                if len(clearing) != 1 or self._decimal(clearing.amount) != amount:
                    excluded['unproven_outstanding_allocation'] += 1
                    continue
                payment_credit = clearing.credit_move_id
                payment_move = payment_credit.move_id
                payment_move.check_access('read')
                payment = payment_move.origin_payment_id
                if not payment:
                    excluded['unproven_outstanding_allocation'] += 1
                    continue
                payment.check_access('read')
                payment_lines = payment_move.line_ids
                self._assert_visible(
                    'account_move_line', 'move_id=%s',
                    [payment_move.id], payment_lines,
                )
                payables = payment_lines.filtered(
                    lambda line: line.account_id.account_type == 'liability_payable',
                )
                payables.mapped('account_id').check_access('read')
                if (len(payables) != 1 or payment_credit.account_id != counterpart.account_id
                        or self._decimal(payment_credit.balance) != -amount
                        or self._decimal(payables.balance) != amount
                        or payment.move_id != payment_move
                        or payment.company_id != company
                        or payment_move.company_id != company
                        or payment.payment_type != 'outbound'
                        or payment.partner_type != 'supplier'
                        or payment.state not in ('in_process', 'paid')
                        or payment.currency_id != company.currency_id
                        or payment.date > statement.date
                        or statement.partner_id != payment.partner_id
                        or payment.outstanding_account_id != counterpart.account_id):
                    excluded['unproven_outstanding_allocation'] += 1
                    continue
                payable_debit = payables
            else:
                # A direct payable bank debit could be an advance reconciled
                # later. Without contemporaneous payment provenance it is not
                # supported by this narrow source slice.
                excluded['non_purchase_bank_outflow'] += 1
                continue
            allocations = payable_debit.matched_credit_ids
            self._assert_visible(
                'account_partial_reconcile', 'debit_move_id=%s',
                [payable_debit.id], allocations,
            )
            if len(allocations) != 1 or self._decimal(allocations.amount) != amount:
                excluded['unproven_bill_allocation'] += 1
                continue
            bill_line = allocations.credit_move_id
            bill = bill_line.move_id
            bill.check_access('read')
            bill_line.account_id.check_access('read')
            bill_lines = bill.line_ids
            self._assert_visible(
                'account_move_line', 'move_id=%s', [bill.id], bill_lines,
            )
            if (bill.state != 'posted' or bill.move_type != 'in_invoice'
                    or bill.company_id != company or bill.currency_id != company.currency_id
                    or not bill.invoice_date or bill.invoice_date > statement.date
                    or bill_line.account_id != payable_debit.account_id
                    or payment.partner_id != bill.partner_id):
                excluded['unsupported_purchase_bill'] += 1
                continue
            bill_sections = {key: {} for key in SECTION_KEYS}
            bill_excluded = Counter()
            line_entries = []
            self._invoice_amounts(
                bill, company, bill_sections, bill_excluded, line_entries,
            )
            source_lines = bill.invoice_line_ids.filtered(
                lambda line: line.display_type == 'product',
            )
            if (not line_entries or len(line_entries) != len(source_lines)
                    or any(kind not in EXPENSE_KEYS or gross <= 0
                           for _line_id, kind, _account, gross in line_entries)
                    or bill_excluded.get('non_pl_invoice_lines')
                    or bill_excluded.get('unsupported_negative_tax_lines')
                    or bill_excluded.get('tax_only_invoice_lines')
                    or sum((item[3] for item in line_entries), Decimal('0'))
                    != self._decimal(bill.amount_total)):
                excluded['unsupported_purchase_bill'] += 1
                continue
            total = self._decimal(bill.amount_total)
            prior = cumulative.get(bill.id, Decimal('0'))
            after = prior + amount
            if after > total:
                self._deny_incomplete_source()
            cumulative[bill.id] = after
            line_entries.sort(key=lambda item: item[0])
            allocations = self._allocate_purchase_event(
                [item[3] for item in line_entries], prior, amount,
                company.currency_id,
            )
            if start <= statement.date <= end:
                for (invoice_line_id, section, account, _gross), allocated in zip(
                        line_entries, allocations, strict=True):
                    if allocated:
                        self._record(
                            sections, section, account, allocated,
                            'bank_statement',
                            {'source_model': 'account.bank.statement.line',
                             'source_id': statement.id,
                             'line_model': 'account.move.line',
                             'line_id': invoice_line_id,
                             'payment_line_id': bank.id,
                             'date': fields.Date.to_string(statement.date)},
                        )
        return recognized_direct

    @api.model
    def _batch_purchase_outflows(self, company, start, end, journal_ids,
                                 sections, excluded):
        """Count only an approved Baseer row that created its own cash payment."""
        domain = [
            ('company_id', '=', company.id),
            ('batch_id.state', '=', 'approved'),
            ('payment_id', '!=', False),
        ]
        self.env['baseer.purchase.batch.line'].flush_model([
            'company_id', 'batch_id', 'payment_id',
        ])
        self.env['baseer.purchase.batch'].flush_model(['state'])
        # Users without purchase-batch ACL may still read a report period
        # with no batch source. If a source exists, never silently omit it.
        self.env.cr.execute(
            'SELECT l.id FROM baseer_purchase_batch_line l '
            'JOIN baseer_purchase_batch b ON b.id=l.batch_id '
            'WHERE l.company_id=%s AND l.payment_id IS NOT NULL '
            'AND b.state=%s',
            [company.id, 'approved'],
        )
        source_ids = {row[0] for row in self.env.cr.fetchall()}
        if not source_ids:
            return
        self._require_read((
            'baseer.purchase.batch', 'baseer.purchase.batch.line',
            'account.payment.method.line',
        ))
        source = self.env['baseer.purchase.batch.line'].search(domain, order='id')
        if set(source.ids) != source_ids:
            self._deny_incomplete_source()
        source.check_access('read')
        seen_payments = set()
        seen_bills = set()
        for line in source:
            batch = line.batch_id
            batch.check_access('read')
            bill = line.move_id
            payment = line.payment_id
            bill.check_access('read')
            payment.check_access('read')
            line.partner_id.check_access('read')
            bill.partner_id.check_access('read')
            payment.partner_id.check_access('read')
            method = line.payment_method_line_id
            method.check_access('read')
            journal = method.journal_id
            journal.check_access('read')
            liquidity_account = journal.default_account_id
            liquidity_account.check_access('read')
            payment_move = payment.move_id
            payment_move.check_access('read')
            if bill.id in seen_bills or payment.id in seen_payments:
                self._deny_incomplete_source()
            seen_bills.add(bill.id)
            seen_payments.add(payment.id)
            if payment_move and payment_move.date != line.invoice_date:
                self._deny_incomplete_source()
            if bill and payment_move:
                self._assert_visible(
                    'account_move', 'reversed_entry_id=%s', [bill.id],
                    bill.reversal_move_ids,
                )
                self._assert_visible(
                    'account_move', 'reversed_entry_id=%s',
                    [payment_move.id], payment_move.reversal_move_ids,
                )
            if (batch.company_id != company
                    or line.company_id != company or batch.state != 'approved'
                    or line.batch_id != batch or line.is_credit
                    or not bill or not payment_move or not method
                    or bill.company_id != company or bill.state != 'posted'
                    or bill.move_type != 'in_invoice'
                    or bill.currency_id != company.currency_id
                    or not bill.invoice_date or bill.invoice_date != line.invoice_date
                    or bill.partner_id != line.partner_id
                    or payment.company_id != company
                    or payment.partner_id != line.partner_id
                    or payment.payment_type != 'outbound'
                    or payment.partner_type != 'supplier'
                    or payment.state != 'paid'
                    or payment.currency_id != company.currency_id
                    or payment.move_id != payment_move
                    or payment_move.state != 'posted'
                    or payment_move.company_id != company
                    or payment_move.origin_payment_id != payment
                    or payment_move.statement_line_id
                    or payment.journal_id != journal
                    or payment_move.journal_id != journal
                    or payment.payment_method_line_id != method
                    or method.company_id != company or method.code != 'manual'
                    or method.payment_type != 'outbound'
                    or journal.company_id != company
                    or journal.type not in ('bank', 'cash')
                    or (journal.currency_id
                        and journal.currency_id != company.currency_id)
                    or liquidity_account.account_type != 'asset_cash'
                    or method.payment_account_id != liquidity_account
                    or payment.outstanding_account_id != liquidity_account
                    or bill.reversed_entry_id or payment_move.reversed_entry_id
                    or bill.reversal_move_ids or payment_move.reversal_move_ids):
                excluded['unsupported_batch_cash_payment'] += 1
                continue
            bill_lines = bill.line_ids
            payment_lines = payment_move.line_ids
            self._assert_visible('account_move_line', 'move_id=%s',
                                 [bill.id], bill_lines)
            self._assert_visible('account_move_line', 'move_id=%s',
                                 [payment_move.id], payment_lines)
            bill_lines.mapped('account_id').check_access('read')
            payment_lines.mapped('account_id').check_access('read')
            if any(item.company_id != company or item.move_id != payment_move
                   or item.journal_id != journal
                   or item.currency_id != company.currency_id
                   for item in payment_lines):
                self._deny_incomplete_source()
            for tax_line in bill_lines.filtered('tax_line_id'):
                tax = tax_line.tax_line_id
                repartition = tax_line.tax_repartition_line_id
                tax.check_access('read')
                repartition.check_access('read')
                if (not repartition or repartition.tax_id != tax
                        or repartition not in tax.invoice_repartition_line_ids):
                    self._deny_incomplete_source()
            liquidity = payment_lines.filtered(
                lambda item: item.account_id == liquidity_account,
            )
            paid_payable = payment_lines.filtered(
                lambda item: item.account_id.account_type == 'liability_payable',
            )
            bill_payable = bill_lines.filtered(
                lambda item: item.account_id.account_type == 'liability_payable',
            )
            total = self._decimal(bill.amount_total)
            if (len(payment_lines) != 2 or len(liquidity) != 1
                    or len(paid_payable) != 1 or len(bill_payable) != 1
                    or self._decimal(liquidity.balance) != -total
                    or self._decimal(paid_payable.balance) != total
                    or self._decimal(bill_payable.balance) != -total
                    or paid_payable.account_id != bill_payable.account_id
                    or self._decimal(bill.amount_residual) != 0
                    or bill.payment_state != 'paid'):
                excluded['unsupported_batch_cash_payment'] += 1
                continue
            partials = paid_payable.matched_credit_ids
            self._assert_visible('account_partial_reconcile',
                                 'debit_move_id=%s', [paid_payable.id], partials)
            self._assert_visible('account_partial_reconcile',
                                 'credit_move_id=%s', [bill_payable.id],
                                 bill_payable.matched_debit_ids)
            if (len(partials) != 1 or partials != bill_payable.matched_debit_ids
                    or partials.credit_move_id != bill_payable
                    or self._decimal(partials.amount) != total):
                excluded['unsupported_batch_cash_payment'] += 1
                continue
            bill_sections = {key: {} for key in SECTION_KEYS}
            bill_excluded = Counter()
            line_entries = []
            self._invoice_amounts(
                bill, company, bill_sections, bill_excluded, line_entries,
            )
            if (len(line_entries) != 1 or line_entries[0][1] not in EXPENSE_KEYS
                    or line_entries[0][3] != total
                    or bill_excluded.get('non_pl_invoice_lines')
                    or bill_excluded.get('unsupported_negative_tax_lines')
                    or bill_excluded.get('tax_only_invoice_lines')):
                excluded['unsupported_batch_cash_payment'] += 1
                continue
            if journal_ids and journal.id not in journal_ids:
                continue
            if start <= payment_move.date <= end:
                invoice_line_id, section, account, amount = line_entries[0]
                self._record(
                    sections, section, account, amount,
                    'baseer_batch_direct_payment',
                    {'source_model': 'baseer.purchase.batch.line',
                     'source_id': line.id,
                     'line_model': 'account.move.line',
                     'line_id': invoice_line_id,
                     'payment_move_id': payment_move.id,
                     'payment_line_id': liquidity.id,
                     'date': fields.Date.to_string(payment_move.date)},
                )

    @api.model
    def _native_payment_outflows_original(self, company, start, end, journal_ids,
                                 sections, excluded, claimed_payment_ids=frozenset(),
                                 read_facts=None, prefetch_bills=True):
        """Count a fully assigned, direct-liquidity vendor payment once.

        An old reconciliation cannot prove that the bill was the payment's
        original purpose. Every event from this path is marked unconfirmed.
        """
        domain = [
            ('company_id', '=', company.id),
            ('payment_type', '=', 'outbound'),
            ('partner_type', '=', 'supplier'),
            ('move_id.state', '=', 'posted'),
            ('move_id.date', '>=', start),
            ('move_id.date', '<=', end),
        ]
        self.env['account.payment'].flush_model([
            'company_id', 'payment_type', 'partner_type', 'move_id',
        ])
        self.env['account.move'].flush_model(['state', 'date'])
        sql = (
            "SELECT p.id FROM account_payment p "
            "JOIN account_move m ON m.id=p.move_id "
            "WHERE p.company_id=%s AND p.payment_type='outbound' "
            "AND p.partner_type='supplier' AND m.state='posted' "
            'AND m.date >= %s AND m.date <= %s'
        )
        params = [company.id, start, end]
        self.env.cr.execute(sql, params)
        source_ids = {row[0] for row in self.env.cr.fetchall()}
        payments = self.env['account.payment'].search(domain, order='id')
        if set(payments.ids) != source_ids:
            self._deny_incomplete_source()
        self._owner_check_read(payments, read_facts)
        if not payments:
            return
        # A hidden Baseer batch relation must not make the same payment look
        # generic and count it a second time.
        self.env['baseer.purchase.batch.line'].flush_model([
            'company_id', 'payment_id',
        ])
        self.env.cr.execute(
            'SELECT id FROM baseer_purchase_batch_line '
            'WHERE company_id=%s AND payment_id = ANY(%s)',
            [company.id, payments.ids],
        )
        batch_ids = {row[0] for row in self.env.cr.fetchall()}
        if batch_ids:
            self._require_read(('baseer.purchase.batch.line',))
            batch_lines = self.env['baseer.purchase.batch.line'].search([
                ('company_id', '=', company.id),
                ('payment_id', 'in', payments.ids),
            ])
            if set(batch_lines.ids) != batch_ids:
                self._deny_incomplete_source()
            self._owner_check_read(batch_lines, read_facts)
            batch_payments = set(batch_lines.mapped('payment_id').ids)
        else:
            batch_payments = set()
        eligible_payment_ids = [payment.id for payment in payments
                                if payment.id not in batch_payments
                                and payment.id not in claimed_payment_ids]
        native_cache = self._native_payment_identity_census(
            self.env['account.payment'].browse(eligible_payment_ids))

        def prefetched_bill(bill):
            """Attach a lazy, census-bounded prefetch group to this bill only.

            The caller has already performed the original bill read proof.
            Odoo falls back to the current record if a stored-field group has
            a hidden peer, so this is never an eager access check or a source
            eligibility decision.
            """
            if not prefetch_bills:
                return bill
            for group in native_cache.get('bill_move_prefetch_groups', ()):
                if bill.id in group:
                    return bill.with_prefetch(group)
            return bill

        def visible(table, field, parent_id, records):
            if self._native_payment_cached_visible(
                    native_cache, table, field, parent_id, records, read_facts):
                return
            if read_facts is None:
                self._assert_visible(table, '%s=%%s' % field, [parent_id], records)
            else:
                self._assert_visible(
                    table, '%s=%%s' % field, [parent_id], records, read_facts=read_facts)

        for payment in payments:
            if payment.id in batch_payments or payment.id in claimed_payment_ids:
                continue
            move = payment.move_id
            self._owner_check_read(move, read_facts)
            journal = payment.journal_id
            self._owner_check_read(journal, read_facts)
            partner = payment.partner_id
            self._owner_check_read(partner, read_facts)
            method = payment.payment_method_line_id
            self._owner_check_read(method, read_facts)
            liquidity_account = journal.default_account_id
            self._owner_check_read(liquidity_account, read_facts)
            if (move.company_id != company or journal.company_id != company
                    or move.journal_id != journal):
                self._deny_incomplete_source()
            lines = move.line_ids
            visible('account_move_line', 'move_id', move.id, lines)
            self._owner_check_read(lines.mapped('account_id'), read_facts)
            if any(item.company_id != company or item.journal_id != journal
                   for item in lines):
                self._deny_incomplete_source()
            # An outstanding-account payment is not itself a cash movement.
            # Its later bank statement, if any, is proved by the statement
            # collector. Classify by the actual posted lines, not today's
            # payment-method configuration. The full liquidity census still
            # rejects every cash decrease without a proven allocation.
            if not lines.filtered(lambda item: item.account_id.account_type == 'asset_cash'):
                continue
            if journal_ids and journal.id not in journal_ids:
                continue
            visible('account_move', 'reversed_entry_id', move.id, move.reversal_move_ids)
            if (payment.company_id != company or move.company_id != company
                    or payment.move_id != move or move.origin_payment_id != payment
                    or payment.payment_type != 'outbound'
                    or payment.partner_type != 'supplier'
                    or payment.state not in ('in_process', 'paid')
                    or payment.currency_id != company.currency_id
                    or journal.company_id != company
                    or journal.type not in ('bank', 'cash')
                    or (journal.currency_id
                        and journal.currency_id != company.currency_id)
                    or move.journal_id != journal or move.state != 'posted'
                    or move.statement_line_id or move.reversed_entry_id
                    or move.reversal_move_ids or not partner
                    or not method or method.journal_id != journal
                    or method.payment_account_id != liquidity_account
                    or payment.outstanding_account_id != liquidity_account
                    or liquidity_account.account_type != 'asset_cash'):
                excluded['unsupported_native_payment'] += 1
                continue
            liquidity = lines.filtered(
                lambda item: item.account_id == liquidity_account,
            )
            payable = lines.filtered(
                lambda item: item.account_id.account_type == 'liability_payable',
            )
            self._owner_check_read(payable.mapped('partner_id'), read_facts)
            amount = self._decimal(payment.amount)
            if (len(lines) != 2 or len(liquidity) != 1 or len(payable) != 1
                    or amount <= 0
                    or self._decimal(liquidity.balance) != -amount
                    or self._decimal(payable.balance) != amount
                    or payable.partner_id != partner
                    or any(item.currency_id != company.currency_id
                           for item in lines)):
                excluded['unsupported_native_payment'] += 1
                continue
            partials = payable.matched_credit_ids
            visible('account_partial_reconcile', 'debit_move_id', payable.id, partials)
            if len(partials) != 1 or self._decimal(partials.amount) != amount:
                excluded['unassigned_native_payment'] += 1
                continue
            bill_payable = partials.credit_move_id
            self._owner_check_read(bill_payable, read_facts)
            self._owner_check_read(bill_payable.partner_id, read_facts)
            bill = bill_payable.move_id
            self._owner_check_read(bill, read_facts)
            bill = prefetched_bill(bill)
            origin_bills = payment.invoice_ids
            reconciled_bills = payment.reconciled_bill_ids
            self._owner_check_read(origin_bills, read_facts)
            self._owner_check_read(reconciled_bills, read_facts)
            visible('account_move', 'reversed_entry_id', bill.id, bill.reversal_move_ids)
            bill_lines = bill.line_ids
            visible('account_move_line', 'move_id', bill.id, bill_lines)
            self._owner_check_read(bill_lines.mapped('account_id'), read_facts)
            self._owner_check_read(bill.partner_id, read_facts)
            bill_partials = bill_payable.matched_debit_ids
            visible('account_partial_reconcile', 'credit_move_id', bill_payable.id, bill_partials)
            if (bill.move_type != 'in_invoice' or bill.state != 'posted'
                    or bill.company_id != company
                    or bill.currency_id != company.currency_id
                    or bill.partner_id != partner
                    or not bill.invoice_date or bill.invoice_date > move.date
                    or bill.reversed_entry_id or bill.reversal_move_ids
                    or bill_payable.account_id != payable.account_id
                    or bill_payable.account_id.account_type != 'liability_payable'
                    or bill_payable.partner_id != bill.partner_id
                    or reconciled_bills != bill
                    or (origin_bills and origin_bills != bill)
                    or len(bill_lines.filtered(
                        lambda item: item.account_id.account_type == 'liability_payable',
                    )) != 1
                    or partials.credit_move_id != bill_payable
                    or partials.debit_move_id != payable
                    or partials not in bill_partials):
                excluded['unsupported_native_bill'] += 1
                continue
            for tax_line in bill_lines.filtered('tax_line_id'):
                tax = tax_line.tax_line_id
                repartition = tax_line.tax_repartition_line_id
                self._owner_check_read(tax, read_facts)
                self._owner_check_read(repartition, read_facts)
                if (not repartition or repartition.tax_id != tax
                        or repartition not in tax.invoice_repartition_line_ids):
                    self._deny_incomplete_source()
            bill_sections = {key: {} for key in SECTION_KEYS}
            bill_excluded = Counter()
            line_entries = []
            self._invoice_amounts(
                bill, company, bill_sections, bill_excluded, line_entries,
                read_facts=read_facts,
            )
            if (len(line_entries) != 1 or line_entries[0][1] not in EXPENSE_KEYS
                    or line_entries[0][3] != self._decimal(bill.amount_total)
                    or any(bill_excluded.values())):
                excluded['unsupported_native_bill'] += 1
                continue
            invoice_line_id, section, account, _gross = line_entries[0]
            self._record(
                sections, section, account, amount,
                'native_vendor_payment_unconfirmed',
                {'source_model': 'account.payment', 'source_id': payment.id,
                 'line_model': 'account.move.line', 'line_id': invoice_line_id,
                 'payment_move_id': move.id,
                 'payment_line_id': liquidity.id,
                 'date': fields.Date.to_string(move.date),
                 'link_status': 'unconfirmed'}, read_facts=read_facts,
            )
            excluded['unconfirmed_payment_link'] += 1

    @api.model
    def _native_payment_outflows(self, company, start, end, journal_ids,
                                 sections, excluded, claimed_payment_ids=frozenset(),
                                 read_facts=None, prefetch_bills=True):
        # Preserve the original collector and every original rejection.  The
        # second pass can remove an exclusion only after proving that same
        # payment would have failed *exactly* one of the two narrow guards.
        self._native_payment_outflows_original(
            company, start, end, journal_ids, sections, excluded,
            claimed_payment_ids=claimed_payment_ids, read_facts=read_facts,
            prefetch_bills=prefetch_bills,
        )
        if not (excluded.get('unsupported_native_payment')
                or excluded.get('unassigned_native_payment')
                or excluded.get('unsupported_native_bill')):
            return
        domain = [
            ('company_id', '=', company.id), ('payment_type', '=', 'outbound'),
            ('partner_type', '=', 'supplier'), ('move_id.state', '=', 'posted'),
            ('move_id.date', '>=', start), ('move_id.date', '<=', end),
        ]
        # Never add an unbounded second scan to the existing report.  When
        # the period exceeds the proof budget, retain the original incomplete
        # result instead of accepting a partial census as complete.
        payments = self.env['account.payment'].search(
            domain, order='id', limit=NATIVE_PAYMENT_CENSUS_BATCH_SIZE + 1,
        )
        if len(payments) > NATIVE_PAYMENT_CENSUS_BATCH_SIZE:
            return
        self._owner_check_read(payments, read_facts)
        if not payments:
            return
        # The original collector has already proved the payment census. Prove
        # batch ownership again in one bounded identity query before reuse.
        self.env['baseer.purchase.batch.line'].flush_model(['company_id', 'payment_id'])
        self.env.cr.execute(
            'SELECT id FROM baseer_purchase_batch_line WHERE company_id=%s AND payment_id = ANY(%s)',
            [company.id, payments.ids],
        )
        batch_ids = {row[0] for row in self.env.cr.fetchall()}
        batch_payment_ids = set()
        if batch_ids:
            self._require_read(('baseer.purchase.batch.line',))
            batch = self.env['baseer.purchase.batch.line'].search([
                ('company_id', '=', company.id), ('payment_id', 'in', payments.ids),
            ])
            if set(batch.ids) != batch_ids:
                self._deny_incomplete_source()
            self._owner_check_read(batch, read_facts)
            batch_payment_ids = set(batch.mapped('payment_id').ids)
        used = set(claimed_payment_ids) | batch_payment_ids
        for section in sections.values():
            for entry in section.values():
                used.update(event['source_id'] for event in entry['events']
                            if event.get('source_model') == 'account.payment')
        candidates = payments.filtered(lambda payment: payment.id not in used)
        cache = self._native_payment_identity_census(candidates)

        def visible(table, field, parent_id, records):
            if not self._native_payment_cached_visible(
                    cache, table, field, parent_id, records, read_facts):
                self._assert_visible(table, '%s=%%s' % field, [parent_id],
                                     records, read_facts=read_facts)

        for payment in candidates:
            proved = self._dashboard_prove_direct_bills(
                payment, company, journal_ids, visible, read_facts,
            )
            if not proved:
                proved = self._dashboard_prove_split_payment(
                    payment, company, journal_ids, visible, read_facts,
                )
            if not proved:
                continue
            exclusion, events = proved
            if excluded.get(exclusion, 0) <= 0:
                # An accepted proof must correspond to an actual rejection
                # made by the unchanged original collector in this request.
                self._deny_incomplete_source()
            self._record_many(sections, events, read_facts=read_facts)
            excluded[exclusion] -= 1
            excluded['unconfirmed_payment_link'] += 1

    def _dashboard_prove_direct_bills(self, payment, company, journal_ids, visible, read_facts):
        """Recover direct payments only when every bill allocation is witnessed."""
        move, journal, currency = payment.move_id, payment.journal_id, company.currency_id
        partner, method, account = payment.partner_id, payment.payment_method_line_id, journal.default_account_id
        for records in (payment, move, journal, currency, partner, method, account):
            self._owner_check_read(records, read_facts)
        lines = move.line_ids
        visible('account_move_line', 'move_id', move.id, lines)
        visible('account_move', 'reversed_entry_id', move.id, move.reversal_move_ids)
        self._owner_check_read(lines.mapped('account_id'), read_facts)
        self._owner_check_read(lines.mapped('partner_id'), read_facts)
        if (payment.company_id != company or move.company_id != company
                or move.origin_payment_id != payment or payment.payment_type != 'outbound'
                or payment.partner_type != 'supplier' or payment.state not in ('in_process', 'paid')
                or payment.currency_id != currency or move.currency_id != currency
                or journal.company_id != company or journal.type not in ('bank', 'cash')
                or (journal.currency_id and journal.currency_id != currency)
                or (journal_ids and journal.id not in journal_ids) or move.journal_id != journal
                or move.state != 'posted' or move.statement_line_id or move.reversed_entry_id
                or move.reversal_move_ids or not partner or not method or method.journal_id != journal
                or method.payment_account_id != account or payment.outstanding_account_id != account
                or account.account_type != 'asset_cash'
                or any(line.company_id != company or line.journal_id != journal
                       or line.currency_id != currency for line in lines)):
            return None
        liquidity = lines.filtered(lambda line: line.account_id == account)
        payable = lines.filtered(lambda line: line.account_id.account_type == 'liability_payable')
        amount = self._decimal(payment.amount)
        if (len(liquidity) != 1 or len(payable) != 1 or amount <= 0
                or self._decimal(liquidity.balance) != -amount
                or payable.partner_id != partner):
            return None
        settled = self._decimal(payable.balance)
        adjustment = lines - liquidity - payable
        if adjustment:
            if (len(adjustment) != 1 or settled <= 0 or settled >= amount
                    or adjustment.account_id.account_type != 'expense'
                    or adjustment.partner_id != partner or adjustment.tax_line_id or adjustment.tax_ids
                    or self._decimal(adjustment.balance) != amount - settled):
                return None
        elif settled != amount:
            return None
        partials = payable.matched_credit_ids
        visible('account_partial_reconcile', 'debit_move_id', payable.id, partials)
        self._owner_check_read(partials.mapped('credit_move_id'), read_facts)
        if (not partials or sum((self._decimal(p.amount) for p in partials), Decimal(0)) != settled
                or any(p.debit_move_id != payable or p.company_id != company
                       or self._decimal(p.amount) <= 0 for p in partials)):
            return None
        bills = partials.mapped('credit_move_id.move_id')
        origin, reconciled = payment.invoice_ids, payment.reconciled_bill_ids
        self._owner_check_read(origin, read_facts)
        self._owner_check_read(reconciled, read_facts)
        if reconciled != bills or (origin and origin != bills) or len(bills) != len(partials):
            return None
        sources = []
        for partial in partials:
            bill_line, bill = partial.credit_move_id, partial.credit_move_id.move_id
            self._owner_check_read(bill, read_facts)
            self._owner_check_read(bill.partner_id, read_facts)
            self._owner_check_read(bill_line.partner_id, read_facts)
            bill_lines = bill.line_ids
            visible('account_move_line', 'move_id', bill.id, bill_lines)
            visible('account_move', 'reversed_entry_id', bill.id, bill.reversal_move_ids)
            visible('account_partial_reconcile', 'credit_move_id', bill_line.id, bill_line.matched_debit_ids)
            self._owner_check_read(bill_lines.mapped('account_id'), read_facts)
            if (bill.move_type != 'in_invoice' or bill.state != 'posted' or bill.company_id != company
                    or bill.currency_id != currency or bill.partner_id != partner or not bill.invoice_date
                    or bill.invoice_date > move.date or bill.reversed_entry_id or bill.reversal_move_ids
                    or bill_line.account_id != payable.account_id or bill_line.partner_id != partner
                    or bill_line.currency_id != currency or partial not in bill_line.matched_debit_ids
                    or any(line.company_id != company or line.currency_id != currency for line in bill_lines)
                    or len(bill_lines.filtered(lambda line: line.account_id.account_type == 'liability_payable')) != 1):
                return None
            for tax_line in bill_lines.filtered('tax_line_id'):
                tax, repartition = tax_line.tax_line_id, tax_line.tax_repartition_line_id
                self._owner_check_read(tax, read_facts)
                self._owner_check_read(repartition, read_facts)
                if not repartition or repartition.tax_id != tax or repartition not in tax.invoice_repartition_line_ids:
                    self._deny_incomplete_source()
            bill_sections, bill_excluded, entries = {key: {} for key in SECTION_KEYS}, Counter(), []
            self._invoice_amounts(bill, company, bill_sections, bill_excluded, entries, read_facts=read_facts)
            total, paid = self._decimal(bill.amount_total), self._decimal(partial.amount)
            if paid <= 0 or paid > total or (adjustment and paid != total):
                return None
            classifiable = (
                entries and not any(bill_excluded.values())
                and all(entry[1] in EXPENSE_KEYS for entry in entries)
                and sum((entry[3] for entry in entries), Decimal(0)) == total
            )
            if classifiable and (paid == total or len(entries) == 1):
                sources.extend((line_id, section, acc, gross if paid == total else paid)
                               for line_id, section, acc, gross in entries)
            elif paid == total or (classifiable and all(entry[3] > 0 for entry in entries)):
                # A settled bill may contain non-expense lines. For a partial
                # settlement of a multi-line expense bill, the payable proves
                # the amount paid but not its allocation to individual lines.
                sources.append((bill_line.id, 'expense', bill_line.account_id, paid))
            else:
                return None
        if adjustment:
            sources.append((adjustment.id, 'expense', adjustment.account_id, amount - settled))
            exclusion = 'unsupported_native_payment'
        else:
            exclusion = 'unassigned_native_payment' if len(partials) != 1 else 'unsupported_native_bill'
        # A fully settled bill can carry a credit on an expense line. Keep its
        # original sign and source so the net allocations still equal the cash
        # witness. Partial settlements only reach this point with a positive share.
        events = [(section, acc, value, 'native_vendor_payment_unconfirmed',
                   {'source_model': 'account.payment', 'source_id': payment.id,
                    'line_model': 'account.move.line', 'line_id': line_id,
                    'payment_move_id': move.id, 'payment_line_id': liquidity.id,
                    'date': fields.Date.to_string(move.date), 'link_status': 'unconfirmed',
                    **({'invoice_credit_adjustment': True} if value < 0 else {})})
                  for line_id, section, acc, value in sources]
        return exclusion, events

    def _dashboard_prove_split_payment(self, payment, company, journal_ids,
                                       visible, read_facts):
        """Return one narrow, entirely visible proof or leave it excluded."""
        move, journal = payment.move_id, payment.journal_id
        partner, method, currency = payment.partner_id, payment.payment_method_line_id, company.currency_id
        account = journal.default_account_id
        for records in (payment, move, journal, partner, method, account, currency):
            self._owner_check_read(records, read_facts)
        lines = move.line_ids
        visible('account_move_line', 'move_id', move.id, lines)
        visible('account_move', 'reversed_entry_id', move.id, move.reversal_move_ids)
        self._owner_check_read(lines.mapped('account_id'), read_facts)
        self._owner_check_read(lines.mapped('partner_id'), read_facts)
        if (payment.company_id != company or move.company_id != company
                or payment.move_id != move or move.origin_payment_id != payment
                or payment.payment_type != 'outbound' or payment.partner_type != 'supplier'
                or payment.state not in ('in_process', 'paid') or payment.currency_id != currency
                or journal.company_id != company or journal.type not in ('bank', 'cash')
                or (journal.currency_id and journal.currency_id != currency)
                or (journal_ids and journal.id not in journal_ids)
                or move.journal_id != journal or move.state != 'posted'
                or move.statement_line_id or move.reversed_entry_id or move.reversal_move_ids
                or not partner or not method or method.journal_id != journal
                or method.payment_account_id != account or payment.outstanding_account_id != account
                or account.account_type != 'asset_cash'
                or any(line.company_id != company or line.journal_id != journal
                       or line.currency_id != currency for line in lines)):
            return None
        liquidity = lines.filtered(lambda line: line.account_id == account)
        payable = lines.filtered(lambda line: line.account_id.account_type == 'liability_payable')
        amount = self._decimal(payment.amount)
        if (len(liquidity) != 1 or len(payable) != 1 or amount <= 0
                or self._decimal(liquidity.balance) != -amount
                or payable.partner_id != partner):
            return None
        others = lines - liquidity - payable
        payable_amount = self._decimal(payable.balance)
        if len(lines) == 3 and len(others) == 1:
            fee = others
            fee_amount = -self._decimal(fee.balance)
            if (fee.account_id.account_type != 'expense' or fee.partner_id != partner
                    or fee_amount <= 0
                    or payable_amount != amount + fee_amount
                    or sum((self._decimal(line.balance) for line in lines), Decimal(0)) != 0):
                return None
            exclusion = 'unsupported_native_payment'
        elif len(lines) == 2 and not others and payable_amount == amount:
            fee = self.env['account.move.line']
            exclusion = 'unassigned_native_payment'
        else:
            return None
        partials = payable.matched_credit_ids
        visible('account_partial_reconcile', 'debit_move_id', payable.id, partials)
        self._owner_check_read(partials.mapped('credit_move_id'), read_facts)
        if any(partial.debit_move_id != payable or partial.company_id != company
               for partial in partials):
            return None
        bill_partials = partials.filtered(lambda part: part.credit_move_id.move_id.move_type == 'in_invoice')
        adjustment_partials = partials - bill_partials
        if (len(bill_partials) != 1 or len(partials) != (1 if fee else 2)
                or len(adjustment_partials) != (0 if fee else 1)
                or sum((self._decimal(part.amount) for part in partials), Decimal(0)) != payable_amount):
            return None
        bill_partial = bill_partials
        bill_line = bill_partial.credit_move_id
        bill = bill_line.move_id
        self._owner_check_read(bill, read_facts)
        self._owner_check_read(bill.partner_id, read_facts)
        self._owner_check_read(bill_line.partner_id, read_facts)
        bill_lines = bill.line_ids
        visible('account_move_line', 'move_id', bill.id, bill_lines)
        visible('account_move', 'reversed_entry_id', bill.id, bill.reversal_move_ids)
        visible('account_partial_reconcile', 'credit_move_id', bill_line.id, bill_line.matched_debit_ids)
        self._owner_check_read(bill_lines.mapped('account_id'), read_facts)
        origin_bills, reconciled_bills = payment.invoice_ids, payment.reconciled_bill_ids
        self._owner_check_read(origin_bills, read_facts)
        self._owner_check_read(reconciled_bills, read_facts)
        if (bill.state != 'posted' or bill.company_id != company or bill.currency_id != currency
                or bill.partner_id != partner or not bill.invoice_date or bill.invoice_date > move.date
                or bill.reversed_entry_id or bill.reversal_move_ids
                or bill_line.company_id != company
                or bill_line.account_id != payable.account_id or bill_line.partner_id != partner
                or bill_line.currency_id != currency or bill_partial not in bill_line.matched_debit_ids
                or reconciled_bills != bill or (origin_bills and origin_bills != bill)
                or any(line.company_id != company or line.currency_id != currency for line in bill_lines)
                or len(bill_lines.filtered(lambda line: line.account_id.account_type == 'liability_payable')) != 1):
            return None
        for tax_line in bill_lines.filtered('tax_line_id'):
            tax, repartition = tax_line.tax_line_id, tax_line.tax_repartition_line_id
            self._owner_check_read(tax, read_facts)
            self._owner_check_read(repartition, read_facts)
            if not repartition or repartition.tax_id != tax or repartition not in tax.invoice_repartition_line_ids:
                self._deny_incomplete_source()
        bill_sections = {key: {} for key in SECTION_KEYS}
        bill_excluded, line_entries = Counter(), []
        self._invoice_amounts(bill, company, bill_sections, bill_excluded,
                              line_entries, read_facts=read_facts)
        if (len(line_entries) != 1 or line_entries[0][1] not in EXPENSE_KEYS
                or line_entries[0][3] != self._decimal(bill.amount_total)
                or any(bill_excluded.values())):
            return None
        invoice_id, section, bill_account, gross = line_entries[0]
        bill_paid = self._decimal(bill_partial.amount)
        if bill_paid <= 0 or bill_paid > gross or (fee and bill_paid != payable_amount):
            return None
        sources = [(invoice_id, section, bill_account, amount if fee else bill_paid)]
        adjustment = self.env['account.move']
        if not fee:
            partial = adjustment_partials
            counterpart = partial.credit_move_id
            adjustment = counterpart.move_id
            self._owner_check_read(adjustment, read_facts)
            self._owner_check_read(counterpart.partner_id, read_facts)
            adj_lines = adjustment.line_ids
            visible('account_move_line', 'move_id', adjustment.id, adj_lines)
            visible('account_move', 'reversed_entry_id', adjustment.id, adjustment.reversal_move_ids)
            visible('account_partial_reconcile', 'credit_move_id', counterpart.id,
                    counterpart.matched_debit_ids)
            self._owner_check_read(adj_lines.mapped('account_id'), read_facts)
            self._owner_check_read(adj_lines.mapped('partner_id'), read_facts)
            adj_expense = adj_lines.filtered(lambda line: line.account_id.account_type == 'expense')
            adj_payable = adj_lines.filtered(lambda line: line.account_id.account_type == 'liability_payable')
            delta = self._decimal(partial.amount)
            if (adjustment.move_type != 'entry' or adjustment.state != 'posted'
                    or adjustment.company_id != company or adjustment.date != move.date
                    or adjustment.journal_id.company_id != company
                    or adjustment.currency_id != currency or adjustment.reversed_entry_id
                    or adjustment.reversal_move_ids or adjustment.statement_line_id
                    or adjustment.origin_payment_id or len(adj_lines) != 2
                    or len(adj_expense) != 1 or len(adj_payable) != 1 or adj_payable != counterpart
                    or counterpart.account_id != payable.account_id or counterpart.partner_id != partner
                    or adj_expense.partner_id != partner
                    or len(counterpart.matched_debit_ids) != 1
                    or partial not in counterpart.matched_debit_ids or delta <= 0
                    or self._decimal(counterpart.balance) != -delta
                    or self._decimal(adj_expense.balance) != delta
                    or any(line.company_id != company or line.currency_id != currency
                           or line.journal_id != adjustment.journal_id for line in adj_lines)
                    or bill_paid + delta != amount):
                return None
            sources.append((adj_expense.id, 'expense', adj_expense.account_id, delta))
        proof = {
            'payment': payment.id, 'payment_move': move.id, 'journal': journal.id,
            'company': company.id, 'currency': currency.id, 'partner': partner.id,
            'amount': str(amount), 'payment_state': payment.state,
            'payment_type': payment.payment_type, 'partner_type': payment.partner_type,
            'method': method.id, 'method_account': method.payment_account_id.id,
            'outstanding_account': payment.outstanding_account_id.id,
            'bill': bill.id, 'bill_invoice_date': fields.Date.to_string(bill.invoice_date),
            'bill_total': str(self._decimal(bill.amount_total)),
            'origin_bills': sorted(origin_bills.ids),
            'reconciled_bills': sorted(reconciled_bills.ids),
            'adjustment': adjustment.id or 0,
            'moves': [(m.id, m.state, fields.Date.to_string(m.date), m.reversed_entry_id.id,
                       sorted(m.reversal_move_ids.ids)) for m in (move | bill | adjustment).sorted('id')],
            'lines': [(line.id, line.move_id.id, line.account_id.id, line.partner_id.id,
                       line.currency_id.id, str(self._decimal(line.balance)),
                       line.tax_line_id.id, sorted(line.tax_ids.ids))
                      for line in (lines | bill_lines | adjustment.line_ids).sorted('id')],
            'partials': [(part.id, part.debit_move_id.id, part.credit_move_id.id,
                          str(self._decimal(part.amount))) for part in partials.sorted('id')],
        }
        event_base = {
            'source_model': 'account.payment', 'source_id': payment.id,
            'line_model': 'account.move.line', 'payment_move_id': move.id,
            'payment_line_id': liquidity.id, 'date': fields.Date.to_string(move.date),
            'link_status': 'unconfirmed', 'dashboard_payment_proof': proof,
        }
        events = [(source_section, source_account, value, 'native_vendor_payment_unconfirmed',
                   {**event_base, 'line_id': line_id})
                  for line_id, source_section, source_account, value in sources]
        return exclusion, events


    @api.model
    def _event_fingerprint(self, company, start, end, journal_ids,
                           display_section, account_id, events):
        """Detect a changed source set; permissions are checked separately."""
        canonical_events = sorted((
            event['source_model'], event['source_id'], event['line_model'],
            event['line_id'], event['date'],
            format(event['amount'].normalize(), 'f'),
            event.get('payment_move_id') or 0,
            event.get('payment_line_id') or 0,
            event.get('liquidity_line_id') or 0,
            event.get('pos_session_id') or 0,
            event.get('link_status') or '',
        ) for event in events)
        payload = [company.id, fields.Date.to_string(start),
                   fields.Date.to_string(end), sorted(journal_ids),
                   display_section, account_id, canonical_events]
        return sha256(json.dumps(payload, separators=(',', ':'),
                                 ensure_ascii=True).encode('utf-8')).hexdigest()

    @api.model
    def _rows(self, sections, company, start, end, journal_ids):
        raw = {key: sum((entry['raw'] for entry in sections[key].values()), Decimal('0'))
               for key in SECTION_KEYS}
        result = {
            'income': raw['income'],
            'cost_of_sales': raw['expense_direct_cost'],
            'expense': raw['expense'] + raw['expense_depreciation'],
            'other_income': raw['income_other'],
            'other_expense': raw['expense_other'],
        }
        result['gross_profit'] = result['income'] - result['cost_of_sales']
        result['net_operating_income'] = result['gross_profit'] - result['expense']
        result['net_other_income'] = result['other_income'] - result['other_expense']
        result['net_income'] = result['net_operating_income'] + result['net_other_income']
        pl = self.env['baseer.profit.loss.report']
        rows = [{'key': key, 'amount': pl._format_money(result[key], company.currency_id),
                 'negative': result[key] < 0} for key in ROW_KEYS]
        leaf = {}
        for key, account_types in DISPLAY_SECTIONS.items():
            accounts = [entry for kind in account_types for entry in sections[kind].values()]
            accounts.sort(key=lambda entry: (entry['account'].code or '', entry['account'].id))
            leaf[key] = [
                {'account_id': entry['account'].id,
                 'account_code': entry['account'].code,
                 'account_name': entry['account'].name,
                  'amount': pl._format_money(entry['raw'], company.currency_id),
                  'negative': entry['raw'] < 0,
                  'source_count': entry['count'],
                  'channels': self._entry_channels(entry, company)
                      if key in ('income', 'other_income') else [],
                  'fingerprint': self._event_fingerprint(
                      company, start, end, journal_ids, key,
                      entry['account'].id, entry['events'],
                  )}
                for entry in accounts
            ]
        return rows, leaf

    def _entry_channels(self, entry, company):
        pl = self.env['baseer.profit.loss.report']
        # Facts live only in this invocation. On a union ACL failure restart
        # with the original per-event reader, preserving partial visibility.
        try:
            facts = self._entry_channel_facts(entry['events'], company)
        except AccessError:
            facts = None
        channels = {}
        for event in entry['events']:
            amount = self._decimal(event['amount'])
            allocation = {UNALLOCATED: ('', amount)}
            if facts is not None:
                tenders = facts.get(event['line_id']) if event['line_model'] == 'pos.order.line' else None
                if tenders:
                    allocation = allocate_channels(amount, tenders, self._decimal(company.currency_id.rounding))
            elif event['line_model'] == 'pos.order.line':
                try:
                    line = self.env['pos.order.line'].browse(event['line_id']).exists()
                    line.check_access('read')
                    if line and line.order_id.company_id == company:
                        allocation = pl._order_channels(line.order_id, amount, company)
                except AccessError:
                    pass
            for key, (name, value) in allocation.items():
                prior = channels.get(key, (name, Decimal('0')))
                channels[key] = (name, prior[1] + value)
        return [{'key': key, 'name': name or pl._unallocated_channel_label(),
                 'amount': pl._format_money(value, company.currency_id),
                 'negative': value < 0} for key, (name, value) in sorted(channels.items())]

    def _entry_channel_facts(self, events, company):
        """Batch the same payment witnesses; never aggregate/round sale amounts."""
        lines = self.env['pos.order.line'].browse(sorted({
            event['line_id'] for event in events if event['line_model'] == 'pos.order.line'
        })).exists()
        lines.check_access('read')
        orders = lines.order_id
        orders.check_access('read')
        payments = orders.payment_ids
        payments.check_access('read')
        payments.payment_method_id.check_access('read')
        self.env['pos.payment'].flush_model(['pos_order_id'])
        self.env.cr.execute('SELECT pos_order_id, id FROM pos_payment WHERE pos_order_id=ANY(%s)', [orders.ids])
        raw = {order.id: set() for order in orders}
        for parent, payment in self.env.cr.fetchall():
            raw[parent].add(payment)
        tenders_by_order = {}
        rounding = self._decimal(company.currency_id.rounding)
        for order in orders:
            if order.company_id != company or order.currency_id != company.currency_id:
                continue
            visible = order.payment_ids
            if (raw[order.id] != set(visible.ids)
                    or any(method.company_id != company for method in visible.payment_method_id)):
                continue
            tenders = [
                ('payment_%s' % payment.payment_method_id.id,
                 payment.payment_method_id.name, self._decimal(payment.amount))
                for payment in visible.sorted('id')
            ]
            total = self._decimal(order.amount_total)
            total = -abs(total) if order.is_refund else total
            if tender_matches_order(tenders, total, rounding):
                tenders_by_order[order.id] = tenders
        return {line.id: tenders_by_order.get(line.order_id.id) for line in lines}

    @api.model
    def _sales_census(self, company, start, end, journal_ids, moves, orders,
                      sections, excluded):
        """Fail closed when a posted sale or eligible POS source is not counted.

        This is evidence for the limited source, not permission to publish it.
        SQL supplies only IDs; ORM/record rules and posted lines supply amounts.
        """
        sales_types = ('out_invoice', 'out_refund', 'out_receipt')
        sql = ("company_id=%s AND state='posted' AND move_type IN %s "
               "AND invoice_date >= %s AND invoice_date <= %s")
        params = [company.id, sales_types, start, end]
        if journal_ids:
            sql += ' AND journal_id = ANY(%s)'
            params.append(journal_ids)
        self.env['account.move'].flush_model([
            'company_id', 'state', 'move_type', 'invoice_date', 'journal_id',
        ])
        self._assert_visible('account_move', sql, params, moves)

        events = [event for section in sections.values()
                  for entry in section.values() for event in entry['events']]
        invoice_events = {}
        pos_events = {}
        for event in events:
            if event['source_model'] == 'account.move':
                invoice_events.setdefault(event['source_id'], []).append(event)
            if event['line_model'] == 'pos.order.line':
                pos_events.setdefault(event['line_id'], []).append(event)

        current_lines = self._pos_lines_batch(orders)
        zone = self._company_timezone(company) if orders else None

        def assert_pos_events(order, event_map, day):
            lines = current_lines[order.id] if order.id in current_lines else self._pos_lines(order)
            counted = [event for line in lines
                       for event in event_map.get(line.id, [])]
            expected_model = ('baseer.pos.summary' if order.source == 'baseer_summary'
                              else 'pos.order')
            expected_id = (order.baseer_summary_id.id if order.source == 'baseer_summary'
                           else order.id)
            if (len(counted) != len(lines)
                    or {event['line_id'] for event in counted} != set(lines.ids)
                    or sum((event['amount'] for event in counted), Decimal('0'))
                    != self._decimal(order.amount_total)
                    or any(event['source_model'] != expected_model
                           or event['source_id'] != expected_id
                           or event['date'] != fields.Date.to_string(day)
                           for event in counted)):
                self._deny_incomplete_source()
            return set(lines.ids)

        current_order_ids = set(orders.ids)
        for move in moves:
            move.check_access('read')
            if move.currency_id != company.currency_id:
                excluded['unproven_foreign_sales_document'] += 1
                continue
            self.env['pos.order'].flush_model(['account_move'])
            self.env.cr.execute(
                'SELECT id FROM pos_order WHERE account_move = %s', [move.id],
            )
            linked_ids = {row[0] for row in self.env.cr.fetchall()}
            if linked_ids:
                if invoice_events.get(move.id):
                    self._deny_incomplete_source()
                linked = self.env['pos.order'].browse(sorted(linked_ids))
                linked.check_access('read')
                linked_gross = sum(
                    (self._decimal(order.amount_total) for order in linked),
                    Decimal('0'),
                )
                linked_sign = -1 if move.move_type == 'out_refund' else 1
                if company.currency_id.compare_amounts(
                        float(linked_gross),
                        float(self._decimal(move.amount_total) * linked_sign)):
                    self._deny_incomplete_source()
                for order in linked:
                    if order.company_id != company or order.account_move != move:
                        self._deny_incomplete_source()
                    if order.source == 'baseer_summary':
                        summary = order.baseer_summary_id
                        if not summary:
                            self._deny_incomplete_source()
                        summary.check_access('read')
                        day = summary.business_date
                    elif order.source == 'pos':
                        day = fields.Datetime.to_datetime(order.date_order).replace(
                            tzinfo=UTC,
                        ).astimezone(self._company_timezone(company)).date()
                    else:
                        self._deny_incomplete_source()
                    eligible = self._pos_records(company, day, day, [])
                    if order.id not in eligible.ids:
                        self._deny_incomplete_source()
                    if start <= day <= end and order.id in current_order_ids:
                        continue
                    # A receipt may be issued after the original POS day.
                    # Verify that day's source would actually count before
                    # suppressing the later invoice as a duplicate sale.
                    proven = {key: {} for key in SECTION_KEYS}
                    proof_excluded = Counter()
                    self._pos_amounts(order, company, proven, proof_excluded)
                    if proof_excluded.get('foreign_pos_orders') or proof_excluded.get('non_pl_pos_lines'):
                        self._deny_incomplete_source()
                    proof_events = {}
                    for section in proven.values():
                        for entry in section.values():
                            for event in entry['events']:
                                if event['line_model'] == 'pos.order.line':
                                    proof_events.setdefault(event['line_id'], []).append(event)
                    if set(proof_events) != assert_pos_events(order, proof_events, day):
                        self._deny_incomplete_source()
                    if start <= day <= end and journal_ids:
                        self._deny_incomplete_source()
                continue

            lines = self._invoice_lines(move)
            if not lines or any(line.account_id.account_type not in SECTION_KEYS
                                for line in lines):
                excluded['unproven_sales_document_lines'] += 1
                continue
            move.line_ids.check_access('read')
            taxes = move.line_ids.filtered('tax_line_id')
            taxes.mapped('account_id').check_access('read')
            sign = -1 if move.move_type == 'out_refund' else 1
            gross = self._decimal(move.amount_total) * sign
            net = -sum((self._decimal(line.balance) for line in lines), Decimal('0'))
            posted_tax = sum((self._decimal(line.credit) - self._decimal(line.debit)
                              for line in taxes), Decimal('0'))
            if company.currency_id.compare_amounts(float(net + posted_tax), float(gross)):
                self._deny_incomplete_source()
            counted = invoice_events.get(move.id, [])
            if (len(counted) != len(lines)
                    or {event['line_id'] for event in counted} != set(lines.ids)
                    or sum((event['amount'] for event in counted), Decimal('0')) != gross):
                self._deny_incomplete_source()

        order_line_ids = set()
        for order in orders:
            if order.source == 'baseer_summary':
                day = order.baseer_summary_id.business_date
            else:
                day = fields.Datetime.to_datetime(order.date_order).replace(
                    tzinfo=UTC,
                ).astimezone(zone).date()
            order_line_ids.update(assert_pos_events(order, pos_events, day))
        if set(pos_events) != order_line_ids:
            self._deny_incomplete_source()
        excluded['census_sales_documents'] += len(moves)
        excluded['census_pos_orders'] += len(orders)

    @api.model
    def _period_sources(self, company, start, end, journal_ids):
        """One calculation path for totals and non-public event evidence."""
        sections = {key: {} for key in SECTION_KEYS}
        excluded = Counter()
        moves = self._invoice_records(company, start, end, journal_ids)
        for move in moves:
            self._invoice_amounts(move, company, sections, excluded)
        orders = self._pos_records(company, start, end, journal_ids)
        proven_orders = self._pos_amounts(orders, company, sections, excluded)
        self._sales_census(company, start, end, journal_ids, moves, orders,
                           sections, excluded)
        recognized_direct = self._purchase_outflows(
            company, start, end, journal_ids, sections, excluded,
        )
        recognized_direct |= self._direct_cash_expenses(
            company, start, end, journal_ids, sections, excluded,
        )
        recognized_direct |= self._native_pos_variance_inflows(
            company, start, end, journal_ids, sections, excluded,
        )
        self._batch_purchase_outflows(
            company, start, end, journal_ids, sections, excluded,
        )
        self._native_payment_outflows(
            company, start, end, journal_ids, sections, excluded,
        )
        excluded['direct_aml_unproven'] = self._direct_exclusions(
            company, start, end, journal_ids, recognized_direct, excluded,
            proven_orders=proven_orders,
        )
        for section in sections.values():
            for entry in section.values():
                if (entry['count'] != len(entry['events'])
                        or entry['raw'] != sum(
                            (event['amount'] for event in entry['events']),
                            Decimal('0'),
                        )):
                    self._deny_incomplete_source()
        events_by_liquidity = {}
        for section in sections.values():
            for entry in section.values():
                for event in entry['events']:
                    if event.get('payment_line_id'):
                        events_by_liquidity.setdefault(
                            event['payment_line_id'], [],
                        ).append(event)
        excluded.update(self._liquidity_outflow_exclusions(
            company, start, end, journal_ids, events_by_liquidity,
        ))
        return sections, excluded

    @api.model
    def _build_source_snapshot(self, filters):
        """Internal financial evidence, including rows for isolated tests."""
        company, journal_ids, periods, period_control, comparison_control = self._scope(filters)
        payload_periods = []
        for period in periods:
            start = fields.Date.to_date(period['date_from'])
            end = fields.Date.to_date(period['date_to'])
            sections, excluded = self._period_sources(
                company, start, end, journal_ids,
            )
            rows, accounts = self._rows(
                sections, company, start, end, journal_ids,
            )
            payload_periods.append({
                'key': period['key'], 'date_from': period['date_from'],
                'date_to': period['date_to'], 'label': period['label'],
                'display_label': period['display_label'],
                'rows': rows, 'accounts': accounts,
                'excluded': dict(excluded),
                'coverage_complete': self._coverage_complete(excluded),
                'unclassified_count': sum(self._blocking_exclusions(excluded).values()),
                'blocking_exclusions': self._blocking_exclusions(excluded),
                'unconfirmed_count': excluded.get('unconfirmed_payment_link', 0),
            })
        return {
            'complete': False,
            'coverage_complete': all(period['coverage_complete']
                                     for period in payload_periods),
            'scope': 'limited_proven_sales_and_cash_outflows',
            'not_accounting_profit': True,
            'company_id': company.id,
            'currency_code': company.currency_id.name,
            'period_controls': period_control,
            'comparison_controls': comparison_control,
            'periods': payload_periods,
        }

    @api.model
    def get_source_snapshot(self, filters):
        """Expose figures only when every requested period has proven coverage."""
        snapshot = self._build_source_snapshot(filters)
        snapshot['complete'] = snapshot['coverage_complete']
        snapshot['unclassified_count'] = sum(p['unclassified_count'] for p in snapshot['periods'])
        return snapshot

    @api.model
    def action_print(self, filters):
        """Print only the same complete snapshot available to the screen."""
        snapshot = self.get_source_snapshot(filters)
        report_id = ('action_operations_pdf_landscape'
                     if len(snapshot['periods']) > 1
                     else 'action_operations_pdf_portrait')
        return self.env.ref(f'baseer_operations_report.{report_id}').report_action(
            [], data={'filters': filters}, config=False,
        )

    @api.model
    def get_account_events(self, filters, display_section, account_id,
                           period_key, expected_fingerprint, page=1):
        """Deny detail access if even one requested period is unproven."""
        return self._build_account_events(
            filters, display_section, account_id,
            period_key, expected_fingerprint, page,
        )

    @api.model
    def _build_account_events(self, filters, display_section, account_id,
                              period_key, expected_fingerprint, page=1):
        """Read one account's current events only if the shown snapshot is fresh."""
        if (display_section not in DISPLAY_SECTIONS
                or not isinstance(account_id, int) or account_id <= 0
                or not isinstance(page, int) or page < 1 or page > 10000
                or not isinstance(expected_fingerprint, str)
                or len(expected_fingerprint) != 64):
            raise ValidationError(_('Invalid operations detail request.'))
        company, journal_ids, periods, _period_control, _comparison = self._scope(filters)
        period = next((item for item in periods if item['key'] == period_key), None)
        if not period:
            raise ValidationError(_('The selected report period is unavailable.'))
        start = fields.Date.to_date(period['date_from'])
        end = fields.Date.to_date(period['date_to'])
        sections, _excluded = self._period_sources(company, start, end, journal_ids)
        matches = [sections[kind][account_id]
                   for kind in DISPLAY_SECTIONS[display_section]
                   if account_id in sections[kind]]
        if len(matches) != 1:
            raise ValidationError(_('The selected account is unavailable in this report row.'))
        entry = matches[0]
        if entry['account'].account_type not in DISPLAY_SECTIONS[display_section]:
            self._deny_incomplete_source()
        actual_fingerprint = self._event_fingerprint(
            company, start, end, journal_ids, display_section,
            account_id, entry['events'],
        )
        if actual_fingerprint != expected_fingerprint:
            raise ValidationError(_('The report changed. Refresh it before opening details.'))
        events = sorted(
            entry['events'],
            key=lambda item: (item['date'], item['source_model'],
                              item['source_id'], item['line_model'], item['line_id']),
            reverse=True,
        )
        page_size = 50
        selected = events[(page - 1) * page_size:page * page_size]
        pl = self.env['baseer.profit.loss.report']
        return {
            'company_id': company.id,
            'period_key': period_key,
            'date_from': fields.Date.to_string(start),
            'date_to': fields.Date.to_string(end),
            'account_id': account_id,
            'display_section': display_section,
            'amount': pl._format_money(entry['raw'], company.currency_id),
            'fingerprint': actual_fingerprint,
            'page': page,
            'page_size': page_size,
            'total_count': len(events),
            'events': [
                {'date': event['date'],
                 'amount': pl._format_money(event['amount'], company.currency_id),
                 'source_model': event['source_model'],
                 'source_id': event['source_id'],
                 'line_model': event['line_model'],
                 'line_id': event['line_id'],
                 'link_status': event.get('link_status') or 'documented'}
                for event in selected
            ],
        }
