"""Read-only, posted P&L in the company's currency."""

from collections import Counter
from calendar import monthrange
from datetime import date, timedelta
from decimal import Decimal, ROUND_HALF_UP, localcontext
import re

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.fields import Domain
from .revenue_channels import (
    UNALLOCATED, allocate_channels, tender_matches_order, reconcile_order_amounts,
    noorix_gross_channels, estimate_noorix_net,
)


SECTION_KEYS = (
    'income', 'income_other', 'expense_direct_cost',
    'expense', 'expense_other', 'expense_depreciation',
)
EXPENSE_KEYS = frozenset((
    'expense_direct_cost', 'expense', 'expense_other', 'expense_depreciation',
))
PERIOD_KINDS = frozenset(('month', 'quarter', 'fiscal_year', 'custom'))
COMPARISON_KINDS = frozenset((
    'none', 'previous_period', 'previous_periods', 'same_period_last_year', 'custom',
))
SECTION_GROUPS = {
    # Odoo presents depreciation together with operating expenses.  The
    # individual account type remains addressable for the legacy detail API.
    'expense': ('expense', 'expense_depreciation'),
}
RECOGNITION_BASES = frozenset(('payment', 'accrual'))
RECOGNITION_BASIS_PARAM = 'baseer_profit_loss_report.recognition_basis'
PARTNER_SETTLEMENT_TYPES = frozenset(('asset_receivable', 'liability_payable'))
UNPAID_VENDOR_KEY = 'unpaid_vendor_bills'
UNPAID_CUSTOMER_KEY = 'unpaid_customer_invoices'


class NoorixSourceConflict(ValidationError):
    """Conflicting identities must never become an unallocated fallback."""


class BaseerProfitLossReport(models.AbstractModel):
    _name = 'baseer.profit.loss.report'
    _description = 'Baseer Posted Profit and Loss'

    PAGE_SIZE = 100
    SECURITY_BATCH = 1000

    @staticmethod
    def _decimal(value):
        return Decimal(str(value or 0))

    @classmethod
    def _round_currency(cls, value, currency):
        increment = cls._decimal(currency.rounding)
        if increment <= 0:
            raise ValidationError(_('The company currency has an invalid rounding increment.'))
        with localcontext() as context:
            context.prec = max(28, len(value.as_tuple().digits)
                               + len(increment.as_tuple().digits) + 4)
            rounded = ((value / increment).quantize(Decimal('1'), rounding=ROUND_HALF_UP)
                       * increment)
        if not rounded:
            rounded = abs(rounded)
        return rounded

    @classmethod
    def _format_money(cls, value, currency):
        rounded = cls._round_currency(value, currency)
        return f'{rounded:,.{int(currency.decimal_places)}f}'

    @classmethod
    def _scale_amount(cls, amount, numerator, denominator, currency):
        """Scale a Decimal amount by a payment ratio, rounding once at currency precision."""
        if not amount or not numerator:
            return Decimal('0')
        if numerator == denominator:
            return amount
        with localcontext() as context:
            context.prec = max(
                28,
                len(amount.as_tuple().digits)
                + len(numerator.as_tuple().digits)
                + len(denominator.as_tuple().digits)
                + 8,
            )
            scaled = amount * numerator / denominator
        return cls._round_currency(scaled, currency)

    @api.model
    def _check_accounting_access(self):
        if not any(self.env.user.has_group(group) for group in (
            'account.group_account_readonly',
            'account.group_account_user',
            'account.group_account_manager',
        )):
            raise AccessError(_('Accounting access is required.'))
        for name in ('res.company', 'account.journal', 'account.account',
                     'account.move', 'account.move.line'):
            self.env[name].browse().check_access('read')

    @api.model
    def _company(self, company_id):
        if type(company_id) is not int or company_id not in self.env.companies.ids:
            raise AccessError(_('The selected company is not allowed.'))
        company = self.env['res.company'].browse(company_id).exists()
        if not company:
            raise AccessError(_('The selected company is not allowed.'))
        company.check_access('read')
        return company

    @api.model
    def _tax_inclusive(self, filters):
        if not isinstance(filters, dict) or type(filters.get('tax_inclusive', True)) is not bool:
            raise ValidationError(_('Select a valid tax display option.'))
        return filters.get('tax_inclusive', True)

    @api.model
    def _tax_inclusive_display(self, filters):
        """The user-facing report (page, dashboard, exports, drill-down) is ALWAYS
        VAT-inclusive; a legacy tax_inclusive flag is validated but never honoured.
        The explicit flag stays honoured only by the source-evidence helpers
        (get_accounts / get_lines) used by the operations/dashboard2 reports."""
        self._tax_inclusive(filters)
        return True

    @api.model
    def _default_recognition_basis(self):
        value = self.env['ir.config_parameter'].sudo().get_param(RECOGNITION_BASIS_PARAM)
        return value if value in RECOGNITION_BASES else 'payment'

    @api.model
    def _recognition_basis(self, filters):
        if not isinstance(filters, dict):
            raise ValidationError(_('Select a company and a period.'))
        if 'recognition_basis' not in filters:
            return self._default_recognition_basis()
        basis = filters['recognition_basis']
        if type(basis) is not str or basis not in RECOGNITION_BASES:
            raise ValidationError(_('Select valid report filters.'))
        return basis

    @api.model
    def get_context(self, company_id=None):
        self._check_accounting_access()
        company = self._company(company_id if company_id is not None else self.env.company.id)
        companies = self.env['res.company'].search([
            ('id', 'in', self.env.companies.ids),
        ], order='name, id')
        companies.check_access('read')
        journals = self.env['account.journal'].with_context(active_test=False).search([
            ('company_id', '=', company.id),
        ], order='code, id')
        journals.check_access('read')
        today = fields.Date.context_today(self)
        first = date(today.year, today.month, 1)
        last = date(today.year, today.month, monthrange(today.year, today.month)[1])
        currency = company.currency_id
        return {
            'companies': [{'id': item.id, 'name': item.display_name} for item in companies],
            'default_company_id': company.id,
            'default_date_from': fields.Date.to_string(first),
            'default_date_to': fields.Date.to_string(last),
            'default_filters': {
                'company_id': company.id,
                'recognition_basis': self._default_recognition_basis(),
                'period': {
                    'kind': 'month',
                    'anchor_date': fields.Date.to_string(today),
                    'direction': 0,
                },
                'comparison': {'kind': 'none', 'order': 'descending'},
                'journal_ids': [],
            },
            'journals': [{'id': item.id, 'code': item.code, 'name': item.name}
                         for item in journals],
            'currency_code': currency.name,
            'currency_symbol': currency.symbol or currency.name,
            'currency_digits': int(currency.decimal_places),
        }

    @api.model
    def _base_filters(self, filters):
        self._check_accounting_access()
        if not isinstance(filters, dict):
            raise ValidationError(_('Select a company and a period.'))
        company = self._company(filters.get('company_id'))
        journal_ids = filters.get('journal_ids', [])
        if (not isinstance(journal_ids, list)
                or any(type(item) is not int or item <= 0 for item in journal_ids)
                or len(journal_ids) != len(set(journal_ids))):
            raise ValidationError(_('Select valid journals.'))
        journals = self.env['account.journal'].with_context(active_test=False).browse(journal_ids)
        if len(journals.exists()) != len(journal_ids):
            raise AccessError(_('The selected journals are not available.'))
        journals.check_access('read')
        if any(journal.company_id != company for journal in journals):
            raise AccessError(_('The selected journals must belong to the report company.'))
        return company, journal_ids

    @api.model
    def _period_input(self, filters):
        """Accept the new nested contract and the prior flat date contract.

        Date arithmetic is deliberately kept here, on the server.  The web
        client only sends an anchor and a navigation direction.
        """
        period = filters.get('period')
        if period is not None and not isinstance(period, dict):
            raise ValidationError(_('Select a valid report period.'))
        period = period or {}
        kind = period.get('kind', filters.get('period_mode'))
        if kind is None:
            # Existing integrations only supplied two dates; preserve them as a
            # custom period instead of silently changing their meaning.
            kind = 'custom'
        if kind not in PERIOD_KINDS:
            raise ValidationError(_('Select a valid report period.'))
        anchor = period.get('anchor_date', filters.get('anchor_date'))
        direction = period.get('direction', filters.get('period_direction', 0))
        if type(direction) is not int or direction not in (-1, 0, 1):
            raise ValidationError(_('Select a valid period direction.'))
        date_from = period.get('date_from', filters.get('date_from'))
        date_to = period.get('date_to', filters.get('date_to'))
        return kind, anchor, direction, date_from, date_to

    @api.model
    def _as_date(self, value, message):
        try:
            result = fields.Date.to_date(value)
        except (TypeError, ValueError):
            result = None
        if not result:
            raise ValidationError(message)
        return result

    @api.model
    def _month_bounds(self, anchor):
        return date(anchor.year, anchor.month, 1), date(
            anchor.year, anchor.month, monthrange(anchor.year, anchor.month)[1],
        )

    @api.model
    def _quarter_bounds(self, anchor):
        first_month = ((anchor.month - 1) // 3) * 3 + 1
        start = date(anchor.year, first_month, 1)
        last_month = first_month + 2
        return start, date(anchor.year, last_month, monthrange(anchor.year, last_month)[1])

    @api.model
    def _shift_month(self, anchor, months):
        ordinal = anchor.year * 12 + anchor.month - 1 + months
        year, month0 = divmod(ordinal, 12)
        month = month0 + 1
        return date(year, month, min(anchor.day, monthrange(year, month)[1]))

    @api.model
    def _shift_year(self, value, years):
        year = value.year + years
        return date(year, value.month, min(value.day, monthrange(year, value.month)[1]))

    @api.model
    def _shift_anchor(self, company, kind, anchor, direction):
        if not direction:
            return anchor
        if kind == 'month':
            return self._shift_month(anchor, direction)
        if kind == 'quarter':
            return self._shift_month(anchor, direction * 3)
        if kind == 'fiscal_year':
            fiscal = company.compute_fiscalyear_dates(anchor)
            boundary = fiscal['date_to'] + timedelta(days=1) if direction > 0 else fiscal['date_from'] - timedelta(days=1)
            return boundary
        raise ValidationError(_('Custom dates cannot be navigated.'))

    @api.model
    def _current_period(self, company, filters):
        kind, anchor_value, direction, date_from, date_to = self._period_input(filters)
        if kind == 'custom':
            if direction:
                raise ValidationError(_('Custom dates cannot be navigated.'))
            start = self._as_date(date_from, _('Select valid start and end dates.'))
            end = self._as_date(date_to, _('Select valid start and end dates.'))
            if start > end or (end - start).days >= 366:
                raise ValidationError(_('Select a period of no more than 366 days.'))
            return kind, start, end, start
        anchor = self._as_date(anchor_value or date_from or fields.Date.context_today(self),
                               _('Select a valid report period.'))
        anchor = self._shift_anchor(company, kind, anchor, direction)
        if kind == 'month':
            start, end = self._month_bounds(anchor)
        elif kind == 'quarter':
            start, end = self._quarter_bounds(anchor)
        else:
            fiscal = company.compute_fiscalyear_dates(anchor)
            start, end = fiscal['date_from'], fiscal['date_to']
        return kind, start, end, anchor

    @api.model
    def _comparison_input(self, filters):
        comparison = filters.get('comparison')
        if comparison is not None and not isinstance(comparison, dict):
            raise ValidationError(_('Select a valid comparison.'))
        comparison = comparison or {}
        kind = comparison.get('kind', filters.get('comparison_mode', 'none'))
        if kind not in COMPARISON_KINDS:
            raise ValidationError(_('Select a valid comparison.'))
        count = comparison.get('count', filters.get('comparison_count', 1))
        order = comparison.get('order', filters.get('comparison_order', 'descending'))
        if order not in ('ascending', 'descending'):
            raise ValidationError(_('Select a valid comparison order.'))
        if kind == 'previous_period':
            # The client contract uses the plural name; accept the first draft
            # singular name as a compatibility alias at this boundary only.
            kind = 'previous_periods'
        if kind == 'previous_periods':
            if type(count) is not int or count not in (1, 2, 3):
                raise ValidationError(_('Select one to three previous periods.'))
        elif count != 1:
            raise ValidationError(_('Select a valid comparison count.'))
        return kind, count, order, comparison

    @api.model
    def _previous_period(self, company, kind, start, end, ordinal):
        if kind == 'month':
            anchor = self._shift_month(start, -ordinal)
            return self._month_bounds(anchor)
        if kind == 'quarter':
            anchor = self._shift_month(start, -3 * ordinal)
            return self._quarter_bounds(anchor)
        if kind == 'fiscal_year':
            anchor = start - timedelta(days=1)
            for _unused in range(ordinal - 1):
                anchor = company.compute_fiscalyear_dates(anchor)['date_from'] - timedelta(days=1)
            fiscal = company.compute_fiscalyear_dates(anchor)
            return fiscal['date_from'], fiscal['date_to']
        # Both boundaries are inclusive.  Use the number of calendar days,
        # rather than the date delta, so a one-day period still advances for
        # every comparison and adjacent periods never share a date.
        span = (end - start).days + 1
        previous_end = start - timedelta(days=1 + span * (ordinal - 1))
        return previous_end - timedelta(days=span - 1), previous_end

    @api.model
    def _period_label(self, start, end):
        # A locale-neutral fallback.  The OWL view may render a richer localized
        # label, but it never has to infer accounting dates itself.
        return fields.Date.to_string(start) if start == end else '%s — %s' % (
            fields.Date.to_string(start), fields.Date.to_string(end),
        )

    @api.model
    def _period_display_label(self, kind, start, end):
        """Return a compact, server-derived caption for an already resolved period."""
        if kind == 'month':
            month_names = (
                'January', 'February', 'March', 'April', 'May', 'June',
                'July', 'August', 'September', 'October', 'November', 'December',
            )
            arabic_month_names = (
                'يناير', 'فبراير', 'مارس', 'أبريل', 'مايو', 'يونيو',
                'يوليو', 'أغسطس', 'سبتمبر', 'أكتوبر', 'نوفمبر', 'ديسمبر',
            )
            names = arabic_month_names if (self.env.lang or '').startswith('ar') else month_names
            return '%s %s' % (names[start.month - 1], start.year)
        if kind == 'quarter':
            quarter = ((start.month - 1) // 3) + 1
            return (_('ربع %s %s') % (quarter, start.year)
                    if (self.env.lang or '').startswith('ar')
                    else 'Q%s %s' % (quarter, start.year))
        if kind == 'fiscal_year':
            return str(end.year)
        return self._period_label(start, end)

    @api.model
    def _period_payload(self, key, role, kind, start, end):
        return {
            'key': key, 'role': role,
            'label': self._period_label(start, end),
            'display_label': self._period_display_label(kind, start, end),
            'date_from': fields.Date.to_string(start),
            'date_to': fields.Date.to_string(end),
        }

    @api.model
    def _period_options(self, company, anchor):
        """Expose only pre-resolved labels; the browser never derives report dates."""
        month_start, month_end = self._month_bounds(anchor)
        quarter_start, quarter_end = self._quarter_bounds(anchor)
        fiscal = company.compute_fiscalyear_dates(anchor)
        return [
            {'kind': 'month', 'display_label': self._period_display_label('month', month_start, month_end)},
            {'kind': 'quarter', 'display_label': self._period_display_label('quarter', quarter_start, quarter_end)},
            {'kind': 'fiscal_year', 'display_label': self._period_display_label('fiscal_year', fiscal['date_from'], fiscal['date_to'])},
            {'kind': 'custom', 'display_label': _('Custom Dates')},
        ]

    @api.model
    def _resolve_periods(self, company, filters):
        kind, start, end, anchor = self._current_period(company, filters)
        comparison_kind, count, order, comparison = self._comparison_input(filters)
        periods = [self._period_payload('current', 'primary', kind, start, end)]
        comparisons = []
        if comparison_kind == 'previous_periods':
            for ordinal in range(1, count + 1):
                previous_start, previous_end = self._previous_period(
                    company, kind, start, end, ordinal,
                )
                comparisons.append(self._period_payload(
                    f'previous_{ordinal}', 'comparison', kind, previous_start, previous_end,
                ))
        elif comparison_kind == 'same_period_last_year':
            previous_start, previous_end = self._shift_year(start, -1), self._shift_year(end, -1)
            comparisons.append(self._period_payload(
                'last_year', 'comparison', kind, previous_start, previous_end,
            ))
        elif comparison_kind == 'custom':
            previous_start = self._as_date(
                comparison.get('date_from', filters.get('comparison_date_from')),
                _('Select valid comparison dates.'),
            )
            previous_end = self._as_date(
                comparison.get('date_to', filters.get('comparison_date_to')),
                _('Select valid comparison dates.'),
            )
            if previous_start > previous_end or (previous_end - previous_start).days >= 366:
                raise ValidationError(_('Select comparison dates of no more than 366 days.'))
            comparisons.append(self._period_payload(
                'custom', 'comparison', 'custom', previous_start, previous_end,
            ))
        if order == 'ascending':
            comparisons.reverse()
        periods.extend(comparisons)
        return periods, {
            'kind': kind, 'anchor_date': fields.Date.to_string(anchor), 'direction': 0,
            'options': self._period_options(company, anchor),
        }, {
            'kind': comparison_kind, 'count': count, 'order': order,
        }

    @api.model
    def _domain(self, company, start, end, journal_ids):
        domain = (Domain('company_id', '=', company.id)
                  & Domain('parent_state', '=', 'posted')
                  & Domain('date', '>=', start)
                  & Domain('date', '<=', end)
                  & Domain('account_id.account_type', 'in', list(SECTION_KEYS)))
        if journal_ids:
            domain &= Domain('journal_id', 'in', journal_ids)
        return domain

    @api.model
    def _scope(self, filters):
        company, journal_ids = self._base_filters(filters)
        basis = self._recognition_basis(filters)
        periods, period_control, comparison_control = self._resolve_periods(company, filters)
        for period in periods:
            start = fields.Date.to_date(period['date_from'])
            end = fields.Date.to_date(period['date_to'])
            period['domain'] = self._domain(company, start, end, journal_ids)
            period['_company'] = company
            period['_start'] = start
            period['_end'] = end
            period['_journal_ids'] = journal_ids
            period['_basis'] = basis
        return company, journal_ids, periods, period_control, comparison_control

    @staticmethod
    def _payment_scope(period, extra_domain=None):
        if period.get('_basis') != 'payment':
            return None
        scope = {
            'company': period['_company'],
            'start': period['_start'],
            'end': period['_end'],
            'journal_ids': period['_journal_ids'],
        }
        if extra_domain is not None:
            scope['extra_domain'] = extra_domain
        return scope

    @api.model
    def _custody_account_ids(self, company):
        ids = set()
        for field_name in (
            'baseer_procurement_representative_petty_cash_account_id',
            'baseer_procurement_custody_account_id',
        ):
            if field_name in company._fields:
                account = company[field_name]
                if account:
                    account.check_access('read')
                    ids.add(account.id)
        return frozenset(ids)

    @staticmethod
    def _is_tax_line(line):
        return bool(
            line.display_type == 'tax'
            or line.tax_line_id
            or line.tax_repartition_line_id
            or (line.tax_tag_ids and line.account_id.internal_group == 'liability')
        )

    def _payroll_journal_id(self, company):
        """Return the company payroll distribution journal, if configured.

        Payroll journal entries (BPAY) are recognized on their accounting date
        even under payment basis. The field lives on res.company when
        baseer_payroll is installed; this module does not depend on it.
        """
        if 'baseer_payroll_journal_id' not in company._fields:
            return False
        journal = company.baseer_payroll_journal_id
        return journal.id if journal else False

    def _is_payroll_distribution_move(self, move, payroll_journal_id):
        return bool(payroll_journal_id and move.journal_id.id == payroll_journal_id)

    @classmethod
    def _classify_move_lines(cls, move_lines, custody_ids):
        """Classify a move with P&L lines into Type B (partner AR/AP), A (liquidity), or D (non-cash)."""
        non_pnl = [
            line for line in move_lines
            if line.account_id
            and line.display_type not in ('line_section', 'line_note')
            and line.account_id.account_type not in SECTION_KEYS
            and not cls._is_tax_line(line)
        ]
        settlement_lines = [
            line for line in non_pnl
            if line.account_id.account_type in PARTNER_SETTLEMENT_TYPES
            and line.account_id.id not in custody_ids
        ]
        if settlement_lines:
            return 'B', settlement_lines
        if any(
            line.account_id.account_type == 'asset_cash' or line.account_id.id in custody_ids
            for line in non_pnl
        ):
            return 'A', []
        return 'D', []

    @staticmethod
    def _partial_recognition_date(partial, counterpart):
        dates = [
            partial.max_date,
            partial.debit_move_id.date,
            partial.credit_move_id.date,
            counterpart.move_id.date,
        ]
        payment = (
            (counterpart.payment_id if 'payment_id' in counterpart._fields else False)
            or (counterpart.move_id.origin_payment_id
                if 'origin_payment_id' in counterpart.move_id._fields else False)
        )
        if payment and payment.date:
            dates.append(payment.date)
        valid = [value for value in dates if value]
        return max(valid) if valid else None

    @api.model
    def _batch_partials_for_lines(self, company, line_ids):
        by_line = {}
        unique_ids = sorted(set(line_ids))
        if not unique_ids:
            return by_line
        Partial = self.env['account.partial.reconcile']
        Partial.browse().check_access('read')
        seen_partials = Partial.browse()
        for offset in range(0, len(unique_ids), self.SECURITY_BATCH):
            chunk = unique_ids[offset:offset + self.SECURITY_BATCH]
            seen_partials |= Partial.search([
                ('company_id', '=', company.id),
                '|', ('debit_move_id', 'in', chunk),
                ('credit_move_id', 'in', chunk),
            ])
        if not seen_partials:
            return by_line
        seen_partials.check_access('read')
        amls = seen_partials.mapped('debit_move_id') | seen_partials.mapped('credit_move_id')
        amls.check_access('read')
        moves = amls.mapped('move_id')
        moves.check_access('read')
        payments = self.env['account.payment']
        if 'origin_payment_id' in moves._fields:
            payments |= moves.mapped('origin_payment_id')
        if 'payment_id' in amls._fields:
            payments |= amls.mapped('payment_id')
        if payments:
            payments.check_access('read')
        line_id_set = set(unique_ids)
        for partial in seen_partials:
            debit_line = partial.debit_move_id
            credit_line = partial.credit_move_id
            if debit_line.id in line_id_set:
                by_line.setdefault(debit_line.id, []).append((partial, credit_line))
            if credit_line.id in line_id_set:
                by_line.setdefault(credit_line.id, []).append((partial, debit_line))
        return by_line

    @api.model
    def _type_b_paid_ratio(self, move, settlement_lines, partials_by_line, start, end):
        ar_ap_total = sum(
            (abs(self._decimal(line.balance)) for line in settlement_lines),
            Decimal('0'),
        )
        if ar_ap_total <= 0:
            return Decimal('0'), Decimal('1')
        paid = Decimal('0')
        seen_ids = set()
        for sl in settlement_lines:
            for partial, counterpart in partials_by_line.get(sl.id, ()):
                if partial.id in seen_ids:
                    continue
                if counterpart.move_id == move or counterpart.move_id.state != 'posted':
                    continue
                rec_date = self._partial_recognition_date(partial, counterpart)
                if rec_date and start <= rec_date <= end:
                    seen_ids.add(partial.id)
                    paid += self._decimal(partial.amount)
        if paid <= 0:
            return Decimal('0'), Decimal('1')
        return paid, ar_ap_total

    @api.model
    def _candidate_settled_move_ids(self, company, start, end):
        """Identity-only census of moves with AR/AP reconciliations near [start, end]."""
        self.env['account.partial.reconcile'].flush_model([
            'company_id', 'max_date', 'debit_move_id', 'credit_move_id',
        ])
        self.env['account.move.line'].flush_model(['date', 'move_id', 'account_id'])
        move_flush = ['date', 'state', 'company_id']
        origin_stored = (
            'origin_payment_id' in self.env['account.move']._fields
            and self.env['account.move']._fields['origin_payment_id'].store
        )
        payment_date_stored = (
            'date' in self.env['account.payment']._fields
            and self.env['account.payment']._fields['date'].store
        )
        if origin_stored:
            move_flush.append('origin_payment_id')
        self.env['account.move'].flush_model(move_flush)
        if origin_stored and payment_date_stored:
            self.env['account.payment'].flush_model(['date', 'move_id', 'company_id'])
            self.env.cr.execute('''
                WITH matched AS (
                    SELECT d.move_id AS dm_id, c.move_id AS cm_id
                    FROM account_partial_reconcile p
                    JOIN account_move_line d ON d.id = p.debit_move_id
                    JOIN account_move_line c ON c.id = p.credit_move_id
                    JOIN account_account a ON a.id = d.account_id
                    JOIN account_move dm ON dm.id = d.move_id
                    JOIN account_move cm ON cm.id = c.move_id
                    LEFT JOIN account_payment dp ON dp.id = dm.origin_payment_id
                    LEFT JOIN account_payment cp ON cp.id = cm.origin_payment_id
                    WHERE p.company_id = %s
                      AND a.account_type IN ('asset_receivable', 'liability_payable')
                      AND (
                          (p.max_date >= %s AND p.max_date <= %s)
                          OR (d.date >= %s AND d.date <= %s)
                          OR (c.date >= %s AND c.date <= %s)
                          OR (dm.date >= %s AND dm.date <= %s)
                          OR (cm.date >= %s AND cm.date <= %s)
                          OR (dp.date >= %s AND dp.date <= %s)
                          OR (cp.date >= %s AND cp.date <= %s)
                      )
                )
                SELECT dm_id FROM matched
                UNION
                SELECT cm_id FROM matched
            ''', [
                company.id,
                start, end, start, end, start, end,
                start, end, start, end, start, end, start, end,
            ])
        else:
            self.env.cr.execute('''
                WITH matched AS (
                    SELECT d.move_id AS dm_id, c.move_id AS cm_id
                    FROM account_partial_reconcile p
                    JOIN account_move_line d ON d.id = p.debit_move_id
                    JOIN account_move_line c ON c.id = p.credit_move_id
                    JOIN account_account a ON a.id = d.account_id
                    JOIN account_move dm ON dm.id = d.move_id
                    JOIN account_move cm ON cm.id = c.move_id
                    WHERE p.company_id = %s
                      AND a.account_type IN ('asset_receivable', 'liability_payable')
                      AND (
                          (p.max_date >= %s AND p.max_date <= %s)
                          OR (d.date >= %s AND d.date <= %s)
                          OR (c.date >= %s AND c.date <= %s)
                          OR (dm.date >= %s AND dm.date <= %s)
                          OR (cm.date >= %s AND cm.date <= %s)
                      )
                )
                SELECT dm_id FROM matched
                UNION
                SELECT cm_id FROM matched
            ''', [
                company.id,
                start, end, start, end, start, end, start, end, start, end,
            ])
        return {row[0] for row in self.env.cr.fetchall() if row[0]}

    @api.model
    def _candidate_later_settled_line_ids(self, company, as_of_date, account_type):
        """Identity-only census of AR/AP lines reconciled after as_of_date."""
        self.env['account.partial.reconcile'].flush_model([
            'company_id', 'max_date', 'debit_move_id', 'credit_move_id',
        ])
        self.env['account.move.line'].flush_model(['date', 'move_id', 'account_id'])
        move_flush = ['date', 'state', 'company_id']
        origin_stored = (
            'origin_payment_id' in self.env['account.move']._fields
            and self.env['account.move']._fields['origin_payment_id'].store
        )
        payment_date_stored = (
            'date' in self.env['account.payment']._fields
            and self.env['account.payment']._fields['date'].store
        )
        if origin_stored:
            move_flush.append('origin_payment_id')
        self.env['account.move'].flush_model(move_flush)
        if origin_stored and payment_date_stored:
            self.env['account.payment'].flush_model(['date', 'move_id', 'company_id'])
            self.env.cr.execute('''
                WITH matched AS (
                    SELECT p.debit_move_id AS d_id, p.credit_move_id AS c_id
                    FROM account_partial_reconcile p
                    JOIN account_move_line d ON d.id = p.debit_move_id
                    JOIN account_move_line c ON c.id = p.credit_move_id
                    JOIN account_account a ON a.id = d.account_id
                    JOIN account_move dm ON dm.id = d.move_id
                    JOIN account_move cm ON cm.id = c.move_id
                    LEFT JOIN account_payment dp ON dp.id = dm.origin_payment_id
                    LEFT JOIN account_payment cp ON cp.id = cm.origin_payment_id
                    WHERE p.company_id = %s
                      AND a.account_type = %s
                      AND (
                          p.max_date > %s
                          OR d.date > %s
                          OR c.date > %s
                          OR dm.date > %s
                          OR cm.date > %s
                          OR dp.date > %s
                          OR cp.date > %s
                      )
                )
                SELECT d_id FROM matched
                UNION
                SELECT c_id FROM matched
            ''', [
                company.id, account_type,
                as_of_date, as_of_date, as_of_date,
                as_of_date, as_of_date, as_of_date, as_of_date,
            ])
        else:
            self.env.cr.execute('''
                WITH matched AS (
                    SELECT p.debit_move_id AS d_id, p.credit_move_id AS c_id
                    FROM account_partial_reconcile p
                    JOIN account_move_line d ON d.id = p.debit_move_id
                    JOIN account_move_line c ON c.id = p.credit_move_id
                    JOIN account_account a ON a.id = d.account_id
                    JOIN account_move dm ON dm.id = d.move_id
                    JOIN account_move cm ON cm.id = c.move_id
                    WHERE p.company_id = %s
                      AND a.account_type = %s
                      AND (
                          p.max_date > %s
                          OR d.date > %s
                          OR c.date > %s
                          OR dm.date > %s
                          OR cm.date > %s
                      )
                )
                SELECT d_id FROM matched
                UNION
                SELECT c_id FROM matched
            ''', [
                company.id, account_type,
                as_of_date, as_of_date, as_of_date, as_of_date, as_of_date,
            ])
        return {row[0] for row in self.env.cr.fetchall() if row[0]}

    def _derive_payment_allocations(self, full, extra_domain):
        """Restrict one unfiltered allocation result to ``extra_domain``."""
        AML = self.env['account.move.line'].with_context(active_test=False)
        candidates = full['candidate_lines'].filtered_domain(extra_domain)
        keep = set(candidates.ids)
        move_ids = set(candidates.mapped('move_id').ids)
        line_ratios = [(line, ratio) for line, ratio in full['line_ratios'] if line.id in keep]
        return {
            'lines': AML.browse([line.id for line, _ratio in line_ratios]),
            'line_ratios': line_ratios,
            'ratio_by_line_id': {line.id: ratio for line, ratio in line_ratios},
            'ratio_by_move_id': {
                move_id: ratio for move_id, ratio in full['ratio_by_move_id'].items()
                if move_id in move_ids
            },
            'candidate_lines': candidates,
        }

    def _shared_payment_adjustments(self, company, start, end, journal_ids, alloc):
        """Scaled VAT additions for ``alloc['lines']`` from one pass shared by the request.

        Tax proof is per entry and per account, and report subsets are whole
        accounts, so proving every contributing line once and slicing it gives
        the same additions as proving each slice separately.
        """
        cache = self.env.context.get('_baseer_pl_payment_alloc')
        key = ('inclusive_adjustments', company.id, start, end, tuple(journal_ids or ()))
        scaled_all = cache.get(key) if cache is not None else None
        if scaled_all is None and self.env.context.get('_baseer_pl_alloc_direct'):
            if not alloc['lines']:
                return {}
            raw = self._inclusive_adjustments(Domain('id', 'in', alloc['lines'].ids))
            currency = company.currency_id
            ratio_by_line = alloc['ratio_by_line_id']
            result = {}
            for line, delta in raw.items():
                num, den = ratio_by_line.get(line.id, (Decimal('1'), Decimal('1')))
                scaled = self._scale_amount(delta, num, den, currency)
                if scaled:
                    result[line] = scaled
            return result
        if scaled_all is None:
            full = self._collect_payment_allocations(company, start, end, journal_ids)
            scaled_all = {}
            if full['lines']:
                raw = self._inclusive_adjustments(Domain('id', 'in', full['lines'].ids))
                currency = company.currency_id
                for line, delta in raw.items():
                    num, den = full['ratio_by_line_id'].get(line.id, (Decimal('1'), Decimal('1')))
                    scaled = self._scale_amount(delta, num, den, currency)
                    if scaled:
                        scaled_all[line] = scaled
            if cache is not None:
                cache[key] = scaled_all
        keep = set(alloc['lines'].ids)
        return {line: delta for line, delta in scaled_all.items() if line.id in keep}

    def _with_payment_alloc_cache(self):
        """Reuse payment allocations only within this request, not across the cursor."""
        if self.env.context.get('_baseer_pl_payment_alloc') is None:
            return self.with_context(_baseer_pl_payment_alloc={})
        return self

    @api.model
    def _collect_payment_allocations(self, company, start, end, journal_ids, extra_domain=None,
                                     derive=False):
        """Return verified P&L lines and pro-rata (numerator, denominator) ratios for payment basis.

        ``derive=True`` (report screens only) answers an ``extra_domain`` from one
        unfiltered pass shared by the whole request. Move recognition is decided
        from all lines of the move, so filtering the contributing lines of that
        pass gives exactly the same lines and ratios as a filtered search, without
        repeating the settlement and classification work for every section.
        """
        cache = self.env.context.get('_baseer_pl_payment_alloc')
        journal_key = tuple(journal_ids or ())
        cache_key = (
            company.id, start, end, journal_key,
            repr(extra_domain) if extra_domain is not None else None,
        )
        if derive and extra_domain is not None and cache is not None:
            if cache_key in cache:
                return cache[cache_key]
            unfiltered_key = (company.id, start, end, journal_key, None)
            if not (self.env.context.get('_baseer_pl_alloc_direct') and unfiltered_key not in cache):
                full = self._collect_payment_allocations(company, start, end, journal_ids)
                return self._derive_payment_allocations(full, extra_domain)
        if cache is not None and cache_key in cache:
            return cache[cache_key]
        AML = self.env['account.move.line'].with_context(active_test=False)
        base_pnl = (
            Domain('company_id', '=', company.id)
            & Domain('parent_state', '=', 'posted')
            & Domain('account_id.account_type', 'in', list(SECTION_KEYS))
            & Domain('display_type', 'not in', ['line_section', 'line_note'])
        )
        if journal_ids:
            base_pnl &= Domain('journal_id', 'in', journal_ids)
        if extra_domain is not None:
            base_pnl &= extra_domain

        def search_verified(dom):
            found = AML.browse()
            cursor = 0
            while True:
                batch = AML.search(dom & Domain('id', '>', cursor),
                                   order='id', limit=self.SECURITY_BATCH)
                if not batch:
                    break
                self._verify_links(batch)
                found |= batch
                cursor = batch[-1].id
                if len(batch) < self.SECURITY_BATCH:
                    break
            return found

        in_period = search_verified(base_pnl & Domain('date', '>=', start) & Domain('date', '<=', end))
        settled_move_ids = self._candidate_settled_move_ids(company, start, end)
        extra_move_ids = sorted(settled_move_ids - set(in_period.mapped('move_id').ids))
        settled = AML.browse()
        for offset in range(0, len(extra_move_ids), self.SECURITY_BATCH):
            chunk = extra_move_ids[offset:offset + self.SECURITY_BATCH]
            settled |= search_verified(base_pnl & Domain('move_id', 'in', chunk))
        candidate_lines = in_period | settled
        if not candidate_lines:
            result = {
                'lines': AML.browse(),
                'line_ratios': [],
                'ratio_by_line_id': {},
                'ratio_by_move_id': {},
                'candidate_lines': AML.browse(),
            }
            if cache is not None:
                cache[cache_key] = result
            return result

        candidate_moves = candidate_lines.mapped('move_id')
        all_move_lines = AML.browse()
        move_id_list = sorted(candidate_moves.ids)
        for offset in range(0, len(move_id_list), self.SECURITY_BATCH):
            chunk = move_id_list[offset:offset + self.SECURITY_BATCH]
            batch = AML.search([('move_id', 'in', chunk)])
            batch.check_access('read')
            batch.mapped('account_id').check_access('read')
            all_move_lines |= batch
        lines_by_move = {}
        for line in all_move_lines:
            lines_by_move.setdefault(line.move_id.id, []).append(line)

        custody_ids = self._custody_account_ids(company)
        payroll_journal_id = self._payroll_journal_id(company)
        move_types = {}
        settlement_by_move = {}
        all_settlement_ids = []
        for move in candidate_moves:
            kind, settlement_lines = self._classify_move_lines(
                lines_by_move.get(move.id, ()), custody_ids,
            )
            if self._is_payroll_distribution_move(move, payroll_journal_id):
                # Recognize payroll (and deductions on the same entry) on the
                # distribution date. Later payable payments are not Type P, so
                # the salary is not counted again.
                kind = 'P'
            move_types[move.id] = kind
            if kind == 'B':
                settlement_by_move[move.id] = settlement_lines
                all_settlement_ids.extend(sl.id for sl in settlement_lines)

        partials_by_line = self._batch_partials_for_lines(company, all_settlement_ids)
        ratio_by_move_id = {}
        for move in candidate_moves:
            kind = move_types[move.id]
            if kind == 'B':
                num, den = self._type_b_paid_ratio(
                    move, settlement_by_move[move.id], partials_by_line, start, end,
                )
                if num > 0:
                    ratio_by_move_id[move.id] = (num, den)
            else:
                ratio_by_move_id[move.id] = (Decimal('1'), Decimal('1'))

        contributing_ids = []
        line_ratios = []
        ratio_by_line_id = {}
        for line in candidate_lines.sorted('id'):
            if line.display_type in ('line_section', 'line_note'):
                continue
            move_id = line.move_id.id
            kind = move_types.get(move_id)
            if kind != 'B':
                if not line.date or not (start <= line.date <= end):
                    continue
            ratio = ratio_by_move_id.get(move_id)
            if not ratio:
                continue
            contributing_ids.append(line.id)
            line_ratios.append((line, ratio))
            ratio_by_line_id[line.id] = ratio

        contributing_lines = AML.browse(contributing_ids)
        result = {
            'lines': contributing_lines,
            'line_ratios': line_ratios,
            'ratio_by_line_id': ratio_by_line_id,
            'ratio_by_move_id': ratio_by_move_id,
            'candidate_lines': candidate_lines,
        }
        if cache is not None:
            cache[cache_key] = result
        return result

    @api.model
    def _unpaid_documents_as_of(self, company, as_of_date, kind):
        """Return (total_residual, documents) for unpaid posted bills/invoices as of as_of_date.

        Company-wide (journal filter never applies). Refunds are signed so the
        total represents the net amount still owed to vendors / by customers.
        """
        if kind == UNPAID_VENDOR_KEY:
            move_types = ('in_invoice', 'in_refund')
            account_type = 'liability_payable'
            sign = Decimal('-1')
        elif kind == UNPAID_CUSTOMER_KEY:
            move_types = ('out_invoice', 'out_refund')
            account_type = 'asset_receivable'
            sign = Decimal('1')
        else:
            raise ValidationError(_('Select a valid report detail.'))

        AML = self.env['account.move.line'].with_context(active_test=False)
        custody_ids = self._custody_account_ids(company)
        later_ids = self._candidate_later_settled_line_ids(company, as_of_date, account_type)
        open_or_later = Domain('reconciled', '=', False) | Domain('amount_residual', '!=', 0)
        if later_ids:
            open_or_later |= Domain('id', 'in', sorted(later_ids))
        domain = (
            Domain('company_id', '=', company.id)
            & Domain('parent_state', '=', 'posted')
            & Domain('move_id.move_type', 'in', list(move_types))
            & Domain('date', '<=', as_of_date)
            & Domain('account_id.account_type', '=', account_type)
            & open_or_later
        )
        if custody_ids:
            domain &= Domain('account_id', 'not in', sorted(custody_ids))

        lines = AML.browse()
        cursor = 0
        while True:
            batch = AML.search(domain & Domain('id', '>', cursor),
                               order='id', limit=self.SECURITY_BATCH)
            if not batch:
                break
            self._verify_links(batch)
            lines |= batch
            cursor = batch[-1].id
            if len(batch) < self.SECURITY_BATCH:
                break
        if not lines:
            return Decimal('0'), []

        partials_by_line = self._batch_partials_for_lines(company, lines.ids)
        owed_by_move = {}
        moves_by_id = {}
        for sl in lines:
            bal = self._decimal(sl.balance)
            if not bal:
                continue
            move = sl.move_id
            reconciled = Decimal('0')
            seen_ids = set()
            for partial, counterpart in partials_by_line.get(sl.id, ()):
                if partial.id in seen_ids:
                    continue
                if counterpart.move_id == move or counterpart.move_id.state != 'posted':
                    continue
                if bal < 0 and partial.credit_move_id != sl:
                    continue
                if bal > 0 and partial.debit_move_id != sl:
                    continue
                rec_date = self._partial_recognition_date(partial, counterpart)
                if rec_date and rec_date <= as_of_date:
                    seen_ids.add(partial.id)
                    reconciled += self._decimal(partial.amount)
            residual_bal = bal + reconciled if bal < 0 else bal - reconciled
            owed = sign * residual_bal
            if owed:
                moves_by_id[move.id] = move
                owed_by_move[move.id] = owed_by_move.get(move.id, Decimal('0')) + owed

        unpaid_moves = self.env['account.move'].browse([
            move_id for move_id, amount in owed_by_move.items() if amount
        ])
        # Contact names are optional detail on already authorized documents.
        readable_partners = unpaid_moves.mapped('partner_id')._filtered_access('read')
        partner_names = {partner.id: partner.display_name for partner in readable_partners}

        docs = []
        total = Decimal('0')
        for move_id, amount in owed_by_move.items():
            if not amount:
                continue
            move = moves_by_id[move_id]
            doc_date = move.invoice_date or move.date
            docs.append({
                'move_id': move.id,
                'date': doc_date,
                'move_name': move.name or '',
                'partner_name': partner_names.get(move.partner_id.id, ''),
                'amount': amount,
            })
            total += amount
        docs.sort(key=lambda item: (item['date'] or date.min, item['move_id']))
        return total, docs

    @api.model
    def _reference_rows(self, company, periods, totals, currency):
        """Build payment-basis unpaid reference rows placed directly under net_income."""
        ar = (self.env.lang or '').startswith('ar')
        vendor_amounts = {}
        vendor_shares = {}
        customer_raw = {}
        for period in periods:
            pk = period['key']
            as_of = fields.Date.to_date(period['date_to'])
            vendor_total, _vendor_docs = self._unpaid_documents_as_of(
                company, as_of, UNPAID_VENDOR_KEY,
            )
            customer_total, _customer_docs = self._unpaid_documents_as_of(
                company, as_of, UNPAID_CUSTOMER_KEY,
            )
            income_total = totals[pk]['income']
            vendor_amounts[pk] = self._period_amount(vendor_total, currency)
            vendor_shares[pk] = self._dashboard_percentage(vendor_total, income_total)
            customer_raw[pk] = customer_total

        rows = [{
            'key': UNPAID_VENDOR_KEY,
            'kind': 'reference',
            'level': 0,
            'label': (
                'فواتير موردين غير مسددة (للعلم — غير داخل في الحساب)' if ar
                else 'Unpaid vendor bills (for reference — not included in the result)'
            ),
            'expandable': False,
            'drill_kind': UNPAID_VENDOR_KEY,
            'amounts': vendor_amounts,
            'shares': vendor_shares,
        }]
        if any(value != Decimal('0') for value in customer_raw.values()):
            rows.append({
                'key': UNPAID_CUSTOMER_KEY,
                'kind': 'reference',
                'level': 0,
                'label': (
                    'فواتير عملاء غير محصّلة (للعلم — غير داخل في الحساب)' if ar
                    else 'Unpaid customer invoices (for reference — not included in the result)'
                ),
                'expandable': False,
                'drill_kind': UNPAID_CUSTOMER_KEY,
                'amounts': {
                    period['key']: self._period_amount(customer_raw[period['key']], currency)
                    for period in periods
                },
                'shares': {
                    period['key']: self._dashboard_percentage(
                        customer_raw[period['key']], totals[period['key']]['income'],
                    )
                    for period in periods
                },
            })
        return rows

    @api.model
    def _filters(self, filters, period_key='current'):
        """Backward compatible one-period scope for lazy detail methods."""
        company, journal_ids, periods, _period_control, _comparison_control = self._scope(filters)
        if not isinstance(period_key, str):
            raise ValidationError(_('Select a valid report period.'))
        selected = next((period for period in periods if period['key'] == period_key), None)
        if not selected:
            raise AccessError(_('The selected report period is not available.'))
        return (company, fields.Date.to_date(selected['date_from']),
                fields.Date.to_date(selected['date_to']), journal_ids, selected['domain'])

    @api.model
    def _verified_groups(self, domain, *, adjustments_out=None, tax_evidence_out=None,
                         payment_scope=None):
        """Aggregate only AML IDs whose linked records have all passed read rules.

        AML record rules are applied by search. A linked move, account or journal
        can have an independent rule; checking each batch before aggregation avoids
        publishing a total whose source the caller cannot read. No sudo or cap.
        """
        if payment_scope is not None:
            company = payment_scope['company']
            currency = company.currency_id
            alloc = payment_scope.get('allocation') or self._collect_payment_allocations(
                company, payment_scope['start'], payment_scope['end'],
                payment_scope['journal_ids'], extra_domain=payment_scope.get('extra_domain'),
                derive=True,
            )
            totals = {}
            for line, (num, den) in alloc['line_ratios']:
                account = line.account_id
                current = totals.setdefault(account.id, {
                    'account': account, 'debit': Decimal('0'),
                    'credit': Decimal('0'), 'count': 0,
                })
                current['debit'] += self._scale_amount(self._decimal(line.debit), num, den, currency)
                current['credit'] += self._scale_amount(self._decimal(line.credit), num, den, currency)
                current['count'] += 1
            if self.env.context.get('_baseer_pl_inclusive'):
                if alloc['lines']:
                    effective_domain = Domain('id', 'in', alloc['lines'].ids)
                    if tax_evidence_out is None:
                        raw_adjustments = self._inclusive_adjustments(effective_domain)
                    else:
                        raw_adjustments = self._inclusive_adjustments(
                            effective_domain, evidence_out=tax_evidence_out,
                        )
                    ratio_by_line = alloc['ratio_by_line_id']
                    adjustments = {}
                    for line, delta in raw_adjustments.items():
                        num, den = ratio_by_line.get(line.id, (Decimal('1'), Decimal('1')))
                        scaled = self._scale_amount(delta, num, den, currency)
                        if scaled:
                            adjustments[line] = scaled
                    if tax_evidence_out is not None:
                        tax_evidence_out['line_ids'] = frozenset(alloc['lines'].ids)
                        tax_evidence_out['adjustments'] = adjustments
                else:
                    adjustments = {}
                    if tax_evidence_out is not None:
                        tax_evidence_out['line_ids'] = frozenset()
                        tax_evidence_out['noorix_sources'] = {}
                        tax_evidence_out['adjustments'] = {}
                if adjustments_out is not None:
                    adjustments_out.update(adjustments)
                for line, delta in adjustments.items():
                    entry = totals.get(line.account_id.id)
                    if entry is not None:
                        if line.account_id.account_type in EXPENSE_KEYS:
                            entry['debit'] += delta
                        else:
                            entry['credit'] += delta
            return totals
        AML = self.env['account.move.line'].with_context(active_test=False)
        totals = {}
        cursor = 0
        while True:
            lines = AML.search(domain & Domain('id', '>', cursor),
                               order='id', limit=self.SECURITY_BATCH)
            if not lines:
                break
            self._verify_links(lines)
            # Group the verified set, not the broader domain: concurrent additions
            # cannot enter the result after the linked-record checks.
            grouped = AML._read_group(
                domain & Domain('id', 'in', lines.ids), ['account_id'],
                ['debit:sum', 'credit:sum', '__count'],
            )
            verified_counts = Counter(line.account_id.id for line in lines)
            grouped_counts = {}
            for account, debit, credit, count in grouped:
                if account.id not in verified_counts:
                    raise AccessError(_('The report source changed while reading. Retry.'))
                current = totals.setdefault(account.id, {
                    'account': account, 'debit': Decimal('0'),
                    'credit': Decimal('0'), 'count': 0,
                })
                # ORM sums are converted once at the trusted batch boundary;
                # all section and profit arithmetic stays Decimal thereafter.
                current['debit'] += self._decimal(debit)
                current['credit'] += self._decimal(credit)
                current['count'] += count
                grouped_counts[account.id] = count
            if grouped_counts != verified_counts:
                raise AccessError(_('The report source changed while reading. Retry.'))
            cursor = lines[-1].id
            if len(lines) < self.SECURITY_BATCH:
                break
        if self.env.context.get('_baseer_pl_inclusive'):
            if tax_evidence_out is None:
                adjustments = self._inclusive_adjustments(domain)
            else:
                adjustments = self._inclusive_adjustments(domain, evidence_out=tax_evidence_out)
            if adjustments_out is not None:
                adjustments_out.update(adjustments)
            for line, delta in adjustments.items():
                entry = totals.get(line.account_id.id)
                if entry is not None:
                    if line.account_id.account_type in EXPENSE_KEYS:
                        entry['debit'] += delta
                    else:
                        entry['credit'] += delta
        return totals

    def _inclusive_adjustments(self, domain, *, noorix_sources=None, evidence_out=None):
        """Return proved tax additions on visible P&L lines, or refuse ambiguity."""
        AML = self.env['account.move.line'].with_context(active_test=False)
        visible = AML.search(domain)
        self._verify_links(visible)
        cache = self.env.context.get('_baseer_pl_payment_alloc')
        memo_key = None
        if cache is not None and noorix_sources is None and evidence_out is None:
            memo_key = ('inclusive_adjustments_raw', tuple(sorted(visible.ids)))
            if memo_key in cache:
                return dict(cache[memo_key])
        if evidence_out is not None:
            evidence_out['line_ids'] = frozenset(visible.ids)
            evidence_out['noorix_sources'] = {}
        moves = visible.mapped('move_id')
        if not moves:
            return {}
        # Tax and other P&L lines on each entry must all be readable before
        # amounts can be attributed to a single account.
        seen = AML._search([('move_id', 'in', moves.ids)])
        hidden = Domain('id', 'in', moves.ids) & Domain('line_ids', 'any!', Domain('id', 'not in', seen))
        if self.env['account.move'].search_count(hidden, limit=1):
            raise AccessError(_('Some tax source lines are not available. Select the tax-exclusive report.'))
        all_lines = moves.mapped('line_ids')
        self._verify_links(all_lines)
        all_lines.tax_line_id.check_access('read')
        all_lines.tax_repartition_line_id.check_access('read')
        all_lines.tax_tag_ids.check_access('read')
        all_lines.tax_ids.check_access('read')
        dates = [line.date for line in visible if line.date]
        noorix = {}
        if dates:
            companies = moves.mapped('company_id')
            if len(companies) != 1:
                raise AccessError(_('Tax-inclusive entries must belong to one company.'))
            noorix, _incomplete = self._verified_noorix_gross_channels(
                companies[0], min(dates), max(dates), domain)
            if noorix_sources is not None:
                noorix_sources.update(noorix)
            if evidence_out is not None:
                evidence_out['noorix_sources'].update(noorix)
        result = {}
        visible_ids = set(visible.ids)
        for move in moves:
            entries = move.line_ids.filtered(lambda item: item.account_id.account_type in SECTION_KEYS)
            taxes = move.line_ids.filtered(lambda item: item.tax_line_id or item.tax_repartition_line_id
                                           or (item.tax_tag_ids and item.account_id.internal_group == 'liability'))
            if not taxes:
                continue
            if any(line.account_id.account_type in SECTION_KEYS for line in taxes):
                raise ValidationError(_('A tax line is already included in a profit and loss account. Select the tax-exclusive report.'))
            accounts = entries.account_id
            if not entries:
                continue
            account = accounts[0] if len(accounts) == 1 else None
            noorix_source = noorix.get((move.id, account.id)) if account else None
            if noorix_source is not None:
                noorix_channels, _funding_accounts = noorix_source
                sign = Decimal('1') if account.account_type in EXPENSE_KEYS else Decimal('-1')
                amount = sum((sign * self._decimal(line.balance) for line in taxes), Decimal('0'))
                net = -sum((self._decimal(line.balance) for line in entries), Decimal('0'))
                if sum(noorix_channels.values(), Decimal('0')) != net + amount:
                    raise ValidationError(_('The Noorix tax-inclusive amount no longer reconciles. Select the tax-exclusive report.'))
                target = next((line for line in entries if line.id in visible_ids), None)
                if target:
                    result[target] = amount
            else:
                tax_ids = set(taxes.mapped('tax_line_id').ids)
                base_ids = set(entries.mapped('tax_ids').ids)
                if not tax_ids or not tax_ids.issubset(base_ids) or any(not line.tax_line_id for line in taxes):
                    raise ValidationError(_('The tax-inclusive allocation cannot be proved for a source entry. Select the tax-exclusive report.'))
                if tax_ids != base_ids or any(len(entries.filtered(lambda line: tax in line.tax_ids).account_id) != 1
                       for tax in taxes.mapped('tax_line_id')):
                    allocated = self._native_invoice_tax_adjustments(move, entries, taxes)
                    for line, amount in allocated.items():
                        if line.id in visible_ids:
                            result[line] = result.get(line, Decimal('0')) + amount
                    continue
                for tax_line in taxes:
                    owners = entries.filtered(lambda line: tax_line.tax_line_id in line.tax_ids).account_id
                    if len(owners) != 1:
                        raise ValidationError(_('The posted tax cannot be assigned to one profit and loss account. Select the tax-exclusive report.'))
                    owner = owners[0]
                    target = next((line for line in entries if line.account_id == owner and line.id in visible_ids), None)
                    if target:
                        sign = Decimal('1') if owner.account_type in EXPENSE_KEYS else Decimal('-1')
                        result[target] = result.get(target, Decimal('0')) + sign * self._decimal(tax_line.balance)
        if evidence_out is not None:
            evidence_out['adjustments'] = result
        if memo_key is not None:
            cache[memo_key] = dict(result)
        return result

    def _check_read_once(self, record):
        cache = self.env.context.get('_baseer_pl_payment_alloc')
        if cache is None or len(record) != 1:
            record.check_access('read')
            return
        checked = cache.setdefault('access_checked_read', set())
        key = (record._name, record.id)
        if key in checked:
            return
        record.check_access('read')
        checked.add(key)

    def _native_invoice_tax_adjustments(self, move, entries, taxes):
        """Reconcile Odoo's rounded invoice tax details to every posted tax line."""
        error = _('The posted tax cannot be assigned to one profit and loss account. Select the tax-exclusive report.')
        if not move.is_invoice(include_receipts=True):
            raise ValidationError(error)
        currency = move.company_id.currency_id
        if move.currency_id != currency:
            raise ValidationError(error)
        rounding = self._decimal(currency.rounding)
        if rounding <= 0:
            raise ValidationError(_('The company currency has an invalid rounding increment.'))
        line_tolerance = rounding * Decimal('2')
        move_tolerance = rounding * Decimal('5')
        bases, _tax_lines = move._get_rounded_base_and_tax_lines()
        self.env['account.tax']._add_accounting_data_in_base_lines_tax_details(bases, move.company_id)
        source_lines = move.line_ids.filtered(lambda line: line.display_type == 'product')
        rounding_entries = entries.filtered(
            lambda line: line.display_type == 'rounding' and not line.tax_ids,
        )
        product_entries = entries - rounding_entries
        by_id = {base['record'].id: base for base in bases
                 if base['record']._name == 'account.move.line' and base['record'].move_id == move
                 and base['record'].display_type == 'product'}
        if (len(by_id) != len(bases)
                or set(by_id) != set(source_lines.ids)
                or set(product_entries.ids) != set(source_lines.ids)):
            raise ValidationError(error)

        def money(value):
            return self._decimal(currency.round(float(value or 0)))

        expected, actual, allocated, observed_taxes = {}, {}, {}, set()
        valid_tax_keys, key_lines = set(), {}
        base_diff_total = Decimal('0')
        for line in source_lines:
            details = by_id[line.id].get('tax_details') or {}
            if 'total_excluded' not in details or 'taxes_data' not in details:
                raise ValidationError(error)
            base_diff = abs(abs(money(details['total_excluded'])) - abs(money(line.balance)))
            if base_diff > line_tolerance:
                raise ValidationError(error)
            base_diff_total += base_diff
            if base_diff_total > move_tolerance:
                raise ValidationError(error)
            for item in details['taxes_data']:
                tax = item.get('tax')
                if not tax or tax.amount < 0:
                    raise ValidationError(error)
                self._check_read_once(tax)
                observed_taxes.add(tax.id)
                amount = money(item.get('tax_amount'))
                if amount and not line.balance:
                    raise ValidationError(error)
                reps = item.get('tax_reps_data') or []
                if sum((money(rep.get('tax_amount')) for rep in reps), Decimal('0')) != amount:
                    raise ValidationError(error)
                for rep in reps:
                    repartition, account = rep.get('tax_rep'), rep.get('account')
                    rep_amount = money(rep.get('tax_amount'))
                    if tax.amount > 0 and repartition and account:
                        self._check_read_once(repartition)
                        self._check_read_once(account)
                        valid_tax_keys.add((tax.id, repartition.id, account.id))
                    if not rep_amount:
                        continue
                    if not repartition or not account or tax.amount == 0:
                        raise ValidationError(error)
                    self._check_read_once(repartition)
                    self._check_read_once(account)
                    value = abs(rep_amount).copy_sign(self._decimal(line.balance))
                    key = (tax.id, repartition.id, account.id)
                    expected[key] = expected.get(key, Decimal('0')) + value
                    sign = Decimal('1') if line.account_id.account_type in EXPENSE_KEYS else Decimal('-1')
                    allocated[line] = allocated.get(line, Decimal('0')) + sign * value
                    key_lines.setdefault(key, set()).add(line)
        for line in taxes:
            key = (line.tax_line_id.id, line.tax_repartition_line_id.id, line.account_id.id)
            actual[key] = actual.get(key, Decimal('0')) + money(line.balance)
        if observed_taxes != set(entries.mapped('tax_ids').ids):
            raise ValidationError(error)
        expected_nz = {k: v for k, v in expected.items() if v}
        actual_nz = {k: v for k, v in actual.items() if v}
        if expected_nz != actual_nz:
            all_keys = sorted(set(expected_nz) | set(actual_nz))
            if any(key not in valid_tax_keys for key in all_keys):
                raise ValidationError(error)
            key_diffs = {}
            tax_diff_total = Decimal('0')
            for key in all_keys:
                diff = actual_nz.get(key, Decimal('0')) - expected_nz.get(key, Decimal('0'))
                if diff:
                    tax_diff_total += abs(diff)
                    if tax_diff_total > move_tolerance:
                        raise ValidationError(error)
                    key_diffs[key] = diff

            def pick_largest(candidates):
                return max(candidates, key=lambda item: (abs(money(item.balance)), -item.id))

            allocated_lines = [line for line in source_lines if allocated.get(line)]
            for key, diff in key_diffs.items():
                contributors = [
                    line for line in source_lines
                    if line in key_lines.get(key, ()) and allocated.get(line)
                ]
                candidates = contributors or allocated_lines or list(entries)
                if not candidates:
                    raise ValidationError(error)
                target = pick_largest(candidates)
                sign = Decimal('1') if target.account_id.account_type in EXPENSE_KEYS else Decimal('-1')
                allocated[target] = allocated.get(target, Decimal('0')) + sign * diff
        return {line: amount for line, amount in allocated.items() if amount}

    @api.model
    def _verify_links(self, lines):
        lines.check_access('read')
        lines.mapped('move_id').check_access('read')
        lines.mapped('journal_id').check_access('read')
        lines.mapped('account_id').check_access('read')

    @api.model
    def _section_rows(self, domain, *, adjustments_out=None, tax_evidence_out=None,
                      payment_scope=None):
        rows = {key: [] for key in SECTION_KEYS}
        kwargs = {
            'adjustments_out': adjustments_out,
            'tax_evidence_out': tax_evidence_out,
        }
        if payment_scope is not None:
            kwargs['payment_scope'] = payment_scope
        verified = self._verified_groups(domain, **kwargs)
        for entry in verified.values():
            account = entry['account']
            section = account.account_type
            if section not in rows:
                raise AccessError(_('The report source changed while reading. Retry.'))
            raw = (entry['debit'] - entry['credit'] if section in EXPENSE_KEYS
                   else entry['credit'] - entry['debit'])
            rows[section].append({**entry, 'raw': raw})
        return rows

    @api.model
    def _period_amount(self, value, currency):
        return {
            'amount': self._format_money(value, currency),
            'negative': value < 0,
        }

    @api.model
    def _report_rows(self, grouped_by_period, periods, currency):
        """Build Odoo-style summary rows without moving financial arithmetic to JS."""
        totals = {}
        for period in periods:
            key = period['key']
            grouped = grouped_by_period[key]
            raw = {section: sum((row['raw'] for row in grouped[section]), Decimal('0'))
                   for section in SECTION_KEYS}
            operating_expense = raw['expense'] + raw['expense_depreciation']
            gross = raw['income'] - raw['expense_direct_cost']
            operating = gross - operating_expense
            other_net = raw['income_other'] - raw['expense_other']
            totals[key] = {
                'income': raw['income'],
                'cost_of_sales': raw['expense_direct_cost'],
                'gross_profit': gross,
                'expense': operating_expense,
                'net_operating_income': operating,
                'other_income': raw['income_other'],
                'other_expense': raw['expense_other'],
                'net_other_income': other_net,
                'net_income': operating + other_net,
            }

        natural_amount_keys = frozenset((
            'cost_of_sales', 'expense', 'other_expense',
        ))

        def amounts(total_key):
            # Debit-nature sections already have their natural positive sign in
            # totals. Formula rows retain their signed financial result.
            natural = total_key in natural_amount_keys
            return {
                period['key']: self._period_amount(
                    totals[period['key']][total_key] if natural
                    else totals[period['key']][total_key],
                    currency,
                )
                for period in periods
            }

        def shares(total_key):
            return {
                period['key']: self._dashboard_percentage(
                    totals[period['key']][total_key],
                    totals[period['key']]['income'],
                )
                for period in periods
            }

        return [
            {'key': 'income', 'kind': 'section', 'level': 0, 'label': _('Income'),
             'section': 'income', 'expandable': True, 'amounts': amounts('income'),
             'shares': shares('income')},
            {'key': 'cost_of_sales', 'kind': 'section', 'level': 0, 'label': _('Cost of Sales'),
             'section': 'expense_direct_cost', 'expandable': True,
             'amounts': amounts('cost_of_sales'), 'shares': shares('cost_of_sales')},
            {'key': 'gross_profit', 'kind': 'result', 'level': 0, 'label': _('Gross Profit'),
             'amounts': amounts('gross_profit'), 'shares': shares('gross_profit')},
            {'key': 'expense', 'kind': 'section', 'level': 0, 'label': _('Expense'),
             'section': 'expense', 'expandable': True, 'amounts': amounts('expense'),
             'shares': shares('expense')},
            {'key': 'net_operating_income', 'kind': 'result', 'level': 0,
             'label': _('Net Operating Income'), 'amounts': amounts('net_operating_income'),
             'shares': shares('net_operating_income')},
            {'key': 'other_income', 'kind': 'detail', 'level': 0, 'label': _('Other Income'),
             'section': 'income_other', 'expandable': True, 'amounts': amounts('other_income'),
             'shares': shares('other_income')},
            {'key': 'other_expense', 'kind': 'detail', 'level': 0, 'label': _('Other Expense'),
             'section': 'expense_other', 'expandable': True,
             'amounts': amounts('other_expense'), 'shares': shares('other_expense')},
            {'key': 'net_other_income', 'kind': 'result', 'level': 0,
             'label': _('Net Other Income'), 'amounts': amounts('net_other_income'),
             'shares': shares('net_other_income')},
            {'key': 'net_income', 'kind': 'result', 'level': 0, 'label': _('Net Income'),
             'amounts': amounts('net_income'), 'shares': shares('net_income')},
        ], totals

    @api.model
    def _dashboard_percentage(self, numerator, denominator):
        """Return a display-only percentage calculated beside the ledger totals.

        The browser receives a ready-to-display value and never parses or
        aggregates money.  A zero denominator is deliberately unavailable,
        rather than being presented as an invented 0% result.
        """
        # A margin/share has no interpretable denominator when net revenue is
        # zero or negative (for example a full sales reversal).  Do not turn a
        # return period into an artificial signed percentage.
        if denominator <= 0:
            return {'available': False, 'display': '', 'negative': False, 'ratio': ''}
        with localcontext() as context:
            context.prec = max(28, len(numerator.as_tuple().digits)
                               + len(denominator.as_tuple().digits) + 6)
            ratio = (numerator / abs(denominator)).quantize(
                Decimal('0.0001'), rounding=ROUND_HALF_UP,
            )
            value = (numerator * Decimal('100') / abs(denominator)).quantize(
                Decimal('0.01'), rounding=ROUND_HALF_UP,
            )
        if not ratio:
            ratio = abs(ratio)
        if not value:
            value = abs(value)
        return {
            'available': True,
            'display': f'{value:,.2f}%',
            'negative': value < 0,
            'ratio': f'{ratio:.4f}',
        }

    @api.model
    def _dashboard_change(self, current, comparison, higher_is_favorable=True):
        if comparison is None or not comparison:
            return {'available': False, 'display': '', 'direction': 'flat', 'tone': 'neutral'}
        with localcontext() as context:
            context.prec = max(28, len(current.as_tuple().digits)
                               + len(comparison.as_tuple().digits) + 6)
            value = ((current - comparison) * Decimal('100') / abs(comparison)).quantize(
                Decimal('0.01'), rounding=ROUND_HALF_UP,
            )
        direction = 'up' if value > 0 else ('down' if value < 0 else 'flat')
        favorable = value > 0 if higher_is_favorable else value < 0
        return {
            'available': True,
            'display': f'{value:,.2f}%',
            'direction': direction,
            'tone': 'positive' if favorable else ('negative' if value else 'neutral'),
        }

    @api.model
    def _dashboard_margin_change(self, current, comparison):
        if (comparison is None or current['income'] <= 0
                or comparison['income'] <= 0):
            return {'available': False, 'display': '', 'direction': 'flat', 'tone': 'neutral'}
        with localcontext() as context:
            context.prec = max(28, *(len(value.as_tuple().digits) for value in (
                current['gross_profit'], current['income'], comparison['gross_profit'],
                comparison['income'],
            )))
            current_margin = current['gross_profit'] * Decimal('100') / abs(current['income'])
            comparison_margin = comparison['gross_profit'] * Decimal('100') / abs(comparison['income'])
            difference = (current_margin - comparison_margin).quantize(
                Decimal('0.01'), rounding=ROUND_HALF_UP,
            )
        return {
            'available': True,
            'display': f'{difference:,.2f} pp',
            'direction': 'up' if difference > 0 else ('down' if difference < 0 else 'flat'),
            'tone': 'positive' if difference > 0 else ('negative' if difference < 0 else 'neutral'),
        }

    @staticmethod
    def _parse_analytic_key(raw_key):
        ids = []
        for part in str(raw_key).split(','):
            token = part.strip()
            if token.isdigit():
                value = int(token)
                if value > 0:
                    ids.append(value)
        return ids

    def _no_analytic_label(self):
        return ('بدون حساب تحليلي' if (self.env.lang or '').startswith('ar')
                else 'No analytic account')

    @api.model
    def _period_revenue_totals(self, periods):
        """Aggregate only the income section per period as the share denominator."""
        income_domain = Domain('account_id.account_type', '=', 'income')
        totals = {}
        for period in periods:
            payment_scope = self._payment_scope(period, extra_domain=income_domain)
            kwargs = {'payment_scope': payment_scope} if payment_scope is not None else {}
            verified = self._verified_groups(period['domain'] & income_domain, **kwargs)
            totals[period['key']] = sum(
                (entry['credit'] - entry['debit'] for entry in verified.values()),
                Decimal('0'),
            )
        return totals

    @api.model
    def _expense_analytic_breakdown(self, company, periods, grouped_by_period,
                                    revenue_totals, adjustments_by_period=None, strict=True,
                                    provenance_out=None, account_types=None):
        """Break a P&L section down dynamically by analytic plan and account.

        Used for operating expenses and for cost of sales (تكلفة المواد).
        Reads AMLs in bounded id-ordered batches with ``_verify_links``,
        prefetches analytic accounts and plan hierarchy in bulk, and allocates
        every line with Decimal arithmetic so the sum of categories matches the
        section total exactly.
        """
        currency = company.currency_id
        expense_types = list(account_types or SECTION_GROUPS['expense'])
        expense_type_domain = Domain('account_id.account_type', 'in', expense_types)
        AML = self.env['account.move.line'].with_context(active_test=False)
        period_keys = [period['key'] for period in periods]
        lines_by_period = {}
        referenced_analytic_ids = set()

        for period in periods:
            period_key = period['key']
            expense_domain = period['domain'] & expense_type_domain
            payment_scope = self._payment_scope(period, extra_domain=expense_type_domain)
            if payment_scope is not None:
                alloc = self._collect_payment_allocations(
                    company, payment_scope['start'], payment_scope['end'],
                    payment_scope['journal_ids'], extra_domain=expense_type_domain,
                    derive=True,
                )
                if adjustments_by_period is not None:
                    adj_source = adjustments_by_period.get(period_key) or {}
                elif self.env.context.get('_baseer_pl_inclusive') and alloc['lines']:
                    adj_source = self._shared_payment_adjustments(
                        company, payment_scope['start'], payment_scope['end'],
                        payment_scope['journal_ids'], alloc,
                    )
                else:
                    adj_source = {}
                adj_by_id = {line.id: delta for line, delta in adj_source.items()}
                period_lines = []
                for line, (num, den) in alloc['line_ratios']:
                    account = line.account_id
                    scaled_debit = self._scale_amount(self._decimal(line.debit), num, den, currency)
                    scaled_credit = self._scale_amount(self._decimal(line.credit), num, den, currency)
                    amount = scaled_debit - scaled_credit + adj_by_id.get(line.id, Decimal('0'))
                    dist = line.analytic_distribution if isinstance(line.analytic_distribution, dict) else None
                    if dist:
                        for raw_key in dist:
                            referenced_analytic_ids.update(self._parse_analytic_key(raw_key))
                    period_lines.append((
                        account.id, account.code or '', account.name or '', amount, dist,
                        line.id if provenance_out is not None else None,
                        line.date if provenance_out is not None else None,
                        (line.move_id.name or '') if provenance_out is not None else '',
                    ))
                lines_by_period[period_key] = period_lines
                continue
            if adjustments_by_period is not None:
                adj_source = adjustments_by_period.get(period_key) or {}
            elif self.env.context.get('_baseer_pl_inclusive'):
                adj_source = self._inclusive_adjustments(expense_domain)
            else:
                adj_source = {}
            adj_by_id = {line.id: delta for line, delta in adj_source.items()}
            period_lines = []
            last_id = 0
            while True:
                lines = AML.search(
                    expense_domain & Domain('id', '>', last_id),
                    order='id', limit=self.SECURITY_BATCH,
                )
                if not lines:
                    break
                self._verify_links(lines)
                for line in lines:
                    account = line.account_id
                    amount = (self._decimal(line.debit) - self._decimal(line.credit)
                              + adj_by_id.get(line.id, Decimal('0')))
                    dist = line.analytic_distribution if isinstance(line.analytic_distribution, dict) else None
                    if dist:
                        for raw_key in dist:
                            referenced_analytic_ids.update(self._parse_analytic_key(raw_key))
                    period_lines.append((
                        account.id, account.code or '', account.name or '', amount, dist,
                        line.id if provenance_out is not None else None,
                        line.date if provenance_out is not None else None,
                        (line.move_id.name or '') if provenance_out is not None else '',
                    ))
                last_id = lines[-1].id
                if len(lines) < self.SECURITY_BATCH:
                    break
            lines_by_period[period_key] = period_lines

        analytic_by_id = {}
        plan_by_id = {}
        plan_depth = {}
        if referenced_analytic_ids:
            # Ids come only from already verified, readable expense AMLs.
            # A P&L reader (account.group_account_readonly) may lack Analytic
            # Accounting rights, so plan/account names are resolved with sudo.
            AnalyticAccount = self.env['account.analytic.account'].sudo().with_context(active_test=False)
            analytics = AnalyticAccount.browse(sorted(referenced_analytic_ids)).exists()
            if analytics:
                analytic_by_id = {record.id: record for record in analytics}
                seen_plans = analytics.mapped('plan_id')
                frontier = seen_plans
                while frontier:
                    parents = frontier.mapped('parent_id') - seen_plans
                    seen_plans |= parents
                    frontier = parents
                plan_by_id = {plan.id: plan for plan in seen_plans}
                plan_parent = {plan.id: plan.parent_id.id for plan in seen_plans}
                for plan_id in plan_parent:
                    depth = 0
                    curr = plan_parent[plan_id]
                    visited = {plan_id}
                    while curr and curr not in visited:
                        visited.add(curr)
                        depth += 1
                        curr = plan_parent.get(curr)
                    plan_depth[plan_id] = depth

        no_analytic_label = self._no_analytic_label()
        cat_data = {}
        period_cat_totals = {}

        def add_allocation(period_key, cat_key, cat_name, line_key, line_code, line_name, amount):
            cat = cat_data.get(cat_key)
            if cat is None:
                cat = {
                    'name': cat_name,
                    'raw': {pk: Decimal('0') for pk in period_keys},
                    'lines': {},
                }
                cat_data[cat_key] = cat
            cat['raw'][period_key] += amount
            detail = cat['lines'].get(line_key)
            if detail is None:
                detail = {
                    'code': line_code,
                    'name': line_name,
                    'raw': {pk: Decimal('0') for pk in period_keys},
                }
                cat['lines'][line_key] = detail
            detail['raw'][period_key] += amount

        for period in periods:
            period_key = period['key']
            allocated_total = Decimal('0')
            for gl_id, gl_code, gl_name, line_amount, dist, line_id, line_date, move_name in lines_by_period[period_key]:
                none_target = ('none', no_analytic_label, f'account:{gl_id}', gl_code, gl_name)
                if not dist:
                    allocations = [(none_target, Decimal('100'))]
                    denom = Decimal('100')
                else:
                    merged = {}
                    for raw_key in sorted(dist, key=str):
                        pct = self._decimal(dist[raw_key])
                        if pct <= 0:
                            continue
                        candidates = [
                            analytic_by_id[aid]
                            for aid in self._parse_analytic_key(raw_key)
                            if aid in analytic_by_id and analytic_by_id[aid].plan_id
                        ]
                        if candidates:
                            winner = min(
                                candidates,
                                key=lambda item: (
                                    -plan_depth.get(item.plan_id.id, 0),
                                    item.plan_id.id,
                                    item.id,
                                ),
                            )
                            plan = plan_by_id[winner.plan_id.id]
                            target = (
                                f'plan:{plan.id}', plan.name or '',
                                f'analytic:{winner.id}', '', winner.name or '',
                            )
                        else:
                            target = none_target
                        merged[target] = merged.get(target, Decimal('0')) + pct
                    total_pct = sum(merged.values(), Decimal('0'))
                    if total_pct <= 0:
                        allocations = [(none_target, Decimal('100'))]
                        denom = Decimal('100')
                    else:
                        if total_pct < Decimal('100'):
                            remainder_pct = Decimal('100') - total_pct
                            merged[none_target] = merged.get(none_target, Decimal('0')) + remainder_pct
                            denom = Decimal('100')
                        else:
                            denom = total_pct
                        allocations = sorted(
                            merged.items(),
                            key=lambda item: (item[0][0] == 'none', item[0][0], item[0][2]),
                        )
                line_so_far = Decimal('0')
                last_index = len(allocations) - 1
                for index, (target, pct) in enumerate(allocations):
                    if index == last_index:
                        part = line_amount - line_so_far
                    else:
                        part = self._round_currency(line_amount * pct / denom, currency)
                        line_so_far += part
                    add_allocation(period_key, *target, part)
                    if provenance_out is not None and part:
                        provenance_out.append({
                            'period_key': period_key,
                            'category_key': target[0],
                            'line_key': target[2],
                            'line_id': line_id,
                            'date': line_date,
                            'move_name': move_name,
                            'amount': part,
                        })
                    allocated_total += part
            expected_expense = sum(
                (row['raw'] for key in expense_types
                 for row in grouped_by_period[period_key][key]),
                Decimal('0'),
            )
            if strict and allocated_total != expected_expense:
                raise AccessError(_('The report source changed while reading. Retry.'))
            period_cat_totals[period_key] = allocated_total

        categories = []
        for cat_key, cat in sorted(
            cat_data.items(),
            key=lambda item: (
                item[0] == 'none',
                -abs(item[1]['raw'].get('current', Decimal('0'))),
                item[1]['name'],
                item[0],
            ),
        ):
            if all(cat['raw'][pk] == Decimal('0') for pk in period_keys):
                continue
            detail_lines = []
            for line_key, detail in sorted(
                cat['lines'].items(),
                key=lambda item: (
                    -abs(item[1]['raw'].get('current', Decimal('0'))),
                    item[1]['code'],
                    item[1]['name'],
                    item[0],
                ),
            ):
                if all(detail['raw'][pk] == Decimal('0') for pk in period_keys):
                    continue
                detail_lines.append({
                    'key': line_key,
                    'code': detail['code'],
                    'name': detail['name'],
                    'amounts': {pk: self._period_amount(detail['raw'][pk], currency)
                                for pk in period_keys},
                    'shares': {pk: self._dashboard_percentage(detail['raw'][pk], revenue_totals[pk])
                               for pk in period_keys},
                })
            categories.append({
                'key': cat_key,
                'name': cat['name'],
                'amounts': {pk: self._period_amount(cat['raw'][pk], currency)
                            for pk in period_keys},
                'shares': {pk: self._dashboard_percentage(cat['raw'][pk], revenue_totals[pk])
                           for pk in period_keys},
                'line_count': len(detail_lines),
                'lines': detail_lines,
            })

        current_cats = [
            (cat_key, cat['name'], cat['raw'].get('current', Decimal('0')))
            for cat_key, cat in cat_data.items()
            if cat['raw'].get('current', Decimal('0')) != Decimal('0')
        ]
        current_cats.sort(key=lambda item: (item[0] == 'none', -item[2], item[1], item[0]))
        max_cat = max((abs(item[2]) for item in current_cats), default=Decimal('0')) or Decimal('1')
        current_revenue = revenue_totals.get('current', Decimal('0'))
        current_breakdown = [
            {
                'key': cat_key,
                'name': cat_name,
                'amount': self._period_amount(raw, currency),
                'share': self._dashboard_percentage(raw, current_revenue),
                'visual_width': int((abs(raw) * Decimal('100') / max_cat).quantize(
                    Decimal('1'), rounding=ROUND_HALF_UP,
                )),
            }
            for cat_key, cat_name, raw in current_cats
        ]
        return categories, current_breakdown, period_cat_totals

    @api.model
    def _expense_breakdown_contributions(self, company, period_key, domain, category_key,
                                         line_key=None, period=None, account_types=None):
        """Return (found, meta, contributions) for one expense category or detail line.

        Reuses ``_section_rows`` and ``_expense_analytic_breakdown`` (strict=True)
        so allocated line contributions match the page totals identically.
        """
        adjustments = {}
        expense_types = list(account_types or SECTION_GROUPS['expense'])
        expense_type_domain = Domain('account_id.account_type', 'in', expense_types)
        payment_scope = (
            self._payment_scope(period, extra_domain=expense_type_domain)
            if period is not None else None
        )
        section_kwargs = {'adjustments_out': adjustments}
        if payment_scope is not None:
            section_kwargs['payment_scope'] = payment_scope
        grouped = self._section_rows(domain, **section_kwargs)
        provenance = []
        period_entry = (
            {**period, 'key': period_key, 'domain': domain}
            if period is not None else {'key': period_key, 'domain': domain}
        )
        categories, _breakdown, _totals = self._expense_analytic_breakdown(
            company,
            [period_entry],
            {period_key: grouped},
            {period_key: Decimal('0')},
            adjustments_by_period={period_key: adjustments},
            strict=True,
            provenance_out=provenance,
            account_types=account_types,
        )
        cat = next((item for item in categories if item['key'] == category_key), None)
        if line_key is not None:
            detail = next((item for item in cat['lines'] if item['key'] == line_key), None) if cat else None
            found = detail is not None
            meta = (cat['name'], detail['code'], detail['name']) if found else None
        else:
            found = cat is not None
            meta = (cat['name'], '', '') if found else None
        by_line = {}
        for item in provenance:
            if item['category_key'] != category_key:
                continue
            if line_key is not None and item['line_key'] != line_key:
                continue
            existing = by_line.get(item['line_id'])
            if existing is None:
                by_line[item['line_id']] = {
                    'line_id': item['line_id'],
                    'date': item['date'],
                    'move_name': item['move_name'],
                    'amount': item['amount'],
                }
            else:
                existing['amount'] += item['amount']
        contributions = [item for item in by_line.values() if item['amount']]
        contributions.sort(key=lambda item: (item['date'] or date.min, item['line_id']))
        return found, meta, contributions

    @api.model
    def _reconciliation_payload(self, company, journal_ids, periods, grouped_by_period,
                                totals, adjustments_by_period, expense_cat_totals,
                                cost_of_sales_cat_totals=None):
        """Independently reconcile report totals against posted P&L lines on the active basis.

        On payment basis, ledger_net sums the allocated posted P&L lines (Type A/D
        in-period + Type B reconciled in-period pro-rata) and ledger_line_count
        counts contributing allocated P&L lines, excluding unpaid reference rows.
        """
        currency = company.currency_id
        Account = self.env['account.account'].with_context(active_test=False)
        pnl_accounts = Account.search([
            ('company_ids', 'in', company.id),
            ('account_type', 'in', list(SECTION_KEYS)),
        ])
        AML = self.env['account.move.line'].with_context(active_test=False)
        recon_periods = []
        for period in periods:
            period_key = period['key']
            start = fields.Date.to_date(period['date_from'])
            end = fields.Date.to_date(period['date_to'])
            if pnl_accounts:
                if period.get('_basis') == 'payment':
                    alloc = self._collect_payment_allocations(
                        company, start, end, journal_ids,
                        extra_domain=Domain('account_id', 'in', pnl_accounts.ids),
                        derive=True,
                    )
                    ledger_debit = Decimal('0')
                    ledger_credit = Decimal('0')
                    for line, (num, den) in alloc['line_ratios']:
                        ledger_debit += self._scale_amount(
                            self._decimal(line.debit), num, den, currency,
                        )
                        ledger_credit += self._scale_amount(
                            self._decimal(line.credit), num, den, currency,
                        )
                    ledger_net = ledger_credit - ledger_debit
                    ledger_line_count = len(alloc['line_ratios'])
                else:
                    recon_domain = (
                        Domain('company_id', '=', company.id)
                        & Domain('parent_state', '=', 'posted')
                        & Domain('date', '>=', start)
                        & Domain('date', '<=', end)
                        & Domain('account_id', 'in', pnl_accounts.ids)
                    )
                    if journal_ids:
                        recon_domain &= Domain('journal_id', 'in', journal_ids)
                    agg = AML._read_group(recon_domain, [], ['debit:sum', 'credit:sum'])
                    ledger_debit = self._decimal(agg[0][0]) if agg else Decimal('0')
                    ledger_credit = self._decimal(agg[0][1]) if agg else Decimal('0')
                    ledger_net = ledger_credit - ledger_debit
                    ledger_line_count = AML.search_count(recon_domain)
                # Informational only: draft lines are outside the posted-only
                # dashboard filter, so surface them instead of leaving them silent.
                unposted_domain = (
                    Domain('company_id', '=', company.id)
                    & Domain('parent_state', '=', 'draft')
                    & Domain('date', '>=', start)
                    & Domain('date', '<=', end)
                    & Domain('account_id', 'in', pnl_accounts.ids)
                )
                if journal_ids:
                    unposted_domain &= Domain('journal_id', 'in', journal_ids)
                unposted_line_count = AML.search_count(unposted_domain)
            else:
                ledger_net = Decimal('0')
                ledger_line_count = 0
                unposted_line_count = 0
            adjustments = (adjustments_by_period or {}).get(period_key) or {}
            tax_adjustment_net = sum(
                (-delta if line.account_id.account_type in EXPENSE_KEYS else delta
                 for line, delta in adjustments.items()),
                Decimal('0'),
            )
            report_net = totals[period_key]['net_income']
            difference = report_net - (ledger_net + tax_adjustment_net)
            report_line_count = sum(
                row.get('count', 0)
                for section in SECTION_KEYS
                for row in grouped_by_period[period_key][section]
            )
            expense_breakdown_ok = (
                expense_cat_totals.get(period_key, Decimal('0')) == totals[period_key]['expense']
            )
            cost_totals = cost_of_sales_cat_totals or {}
            cost_of_sales_breakdown_ok = (
                period_key not in cost_totals
                or cost_totals[period_key] == totals[period_key]['cost_of_sales']
            )
            period_ok = (
                difference == Decimal('0')
                and ledger_line_count == report_line_count
                and expense_breakdown_ok
                and cost_of_sales_breakdown_ok
            )
            recon_periods.append({
                'key': period_key,
                'label': period.get('display_label') or period.get('label') or period_key,
                'ledger_net': self._format_money(ledger_net, currency),
                'tax_adjustment_net': self._format_money(tax_adjustment_net, currency),
                'report_net': self._format_money(report_net, currency),
                'difference': self._format_money(difference, currency),
                'ledger_line_count': ledger_line_count,
                'report_line_count': report_line_count,
                'unposted_line_count': unposted_line_count,
                'expense_breakdown_ok': expense_breakdown_ok,
                'cost_of_sales_breakdown_ok': cost_of_sales_breakdown_ok,
                'ok': period_ok,
            })
        return {
            'ok': all(item['ok'] for item in recon_periods),
            'periods': recon_periods,
        }

    @api.model
    def _dashboard_payload(self, grouped_by_period, totals, periods, currency, journal_ids,
                           expense_breakdown=None, cost_of_sales_breakdown=None):
        """Build a visual P&L projection from the already verified ledger groups.

        This is intentionally a projection of ``_report_rows`` inputs, never a
        second accounting query.  It keeps the dashboard, table and exported
        report reconciled to exactly the same posted move lines.
        """
        current = totals['current']
        comparison_period = next((period for period in periods
                                  if period['key'] != 'current'), None)
        comparison = totals.get(comparison_period['key']) if comparison_period else None

        card_keys = (
            'income', 'cost_of_sales', 'gross_profit', 'expense', 'net_income',
        )
        share_card_keys = frozenset(('cost_of_sales', 'expense', 'gross_profit', 'net_income'))
        cards = []
        for key in card_keys:
            card = {
                'key': key,
                'value': self._period_amount(current[key], currency),
                'change': self._dashboard_change(
                    current[key], comparison[key] if comparison else None,
                    higher_is_favorable=key not in ('cost_of_sales', 'expense'),
                ),
            }
            if key in share_card_keys:
                card['share'] = self._dashboard_percentage(current[key], current['income'])
            cards.append(card)
        cards.insert(3, {
            'key': 'gross_margin',
            'value': self._dashboard_percentage(current['gross_profit'], current['income']),
            'change': self._dashboard_margin_change(current, comparison),
        })

        waterfall_values = (
            ('income', current['income']),
            ('cost_of_sales', -current['cost_of_sales']),
            ('expense', -current['expense']),
            ('net_other_income', current['net_other_income']),
            ('net_income', current['net_income']),
        )
        maximum = max((abs(value) for _key, value in waterfall_values), default=Decimal('0'))
        maximum = maximum or Decimal('1')
        waterfall = []
        for key, value in waterfall_values:
            width = int((abs(value) * Decimal('100') / maximum).quantize(
                Decimal('1'), rounding=ROUND_HALF_UP,
            ))
            waterfall.append({
                'key': key,
                'amount': self._period_amount(value, currency),
                'share': self._dashboard_percentage(value, current['income']),
                'visual_width': width,
                'tone': 'positive' if value > 0 else ('negative' if value < 0 else 'neutral'),
            })

        revenue_rows = grouped_by_period['current']['income'] + grouped_by_period['current']['income_other']
        revenue_total = current['income'] + current['other_income']
        revenue_accounts = []
        for entry in sorted(revenue_rows, key=lambda item: (
                -item['raw'], item['account'].code or '', item['account'].id,
        ))[:5]:
            account = entry['account']
            revenue_accounts.append({
                'id': account.id,
                'code': account.code or '',
                'name': account.name or '',
                'amount': self._period_amount(entry['raw'], currency),
                'share': self._dashboard_percentage(entry['raw'], revenue_total),
            })

        notes = ['posted_only']
        if journal_ids:
            notes.append('partial_journals')
        notes.append('comparison_available' if comparison else 'comparison_unavailable')
        if current['income'] <= 0:
            notes.append('gross_margin_unavailable')
        if revenue_total <= 0:
            notes.append('revenue_share_unavailable')
        return {
            'cards': cards,
            'waterfall': waterfall,
            'expense_breakdown': list(expense_breakdown or []),
            'cost_of_sales_breakdown': list(cost_of_sales_breakdown or []),
            'revenue_accounts': revenue_accounts,
            'notes': notes,
        }

    @api.model
    def _build_report_payload(self, company, journal_ids, periods, period_control, comparison_control):
        """Build the shared VAT-inclusive P&L payload for both report and dashboard."""
        basis = periods[0].get('_basis', 'accrual') if periods else 'accrual'
        grouped_by_period = {}
        adjustments_by_period = {}
        for period in periods:
            adjustments = {}
            payment_scope = self._payment_scope(period)
            kwargs = {'adjustments_out': adjustments}
            if payment_scope is not None:
                kwargs['payment_scope'] = payment_scope
            grouped_by_period[period['key']] = self._section_rows(
                period['domain'], **kwargs,
            )
            adjustments_by_period[period['key']] = adjustments
        currency = company.currency_id
        rows, totals = self._report_rows(grouped_by_period, periods, currency)
        revenue_totals = {period['key']: totals[period['key']]['income'] for period in periods}
        _categories, expense_breakdown, expense_cat_totals = self._expense_analytic_breakdown(
            company, periods, grouped_by_period, revenue_totals,
            adjustments_by_period=adjustments_by_period, strict=False,
        )
        _cos_categories, cost_of_sales_breakdown, cost_of_sales_cat_totals = (
            self._expense_analytic_breakdown(
                company, periods, grouped_by_period, revenue_totals,
                adjustments_by_period=adjustments_by_period, strict=False,
                account_types=('expense_direct_cost',),
            )
        )
        reconciliation = self._reconciliation_payload(
            company, journal_ids, periods, grouped_by_period, totals,
            adjustments_by_period, expense_cat_totals,
            cost_of_sales_cat_totals=cost_of_sales_cat_totals,
        )
        if basis == 'payment':
            rows = rows + self._reference_rows(company, periods, totals, currency)
        # Preserve the old current-column envelope for callers that have not
        # yet moved to rows/periods.  New work must consume the keyed rows.
        grouped = grouped_by_period['current']
        current_period = next(period for period in periods if period['key'] == 'current')
        raw_totals = {key: sum((row['raw'] for row in grouped[key]), Decimal('0'))
                      for key in SECTION_KEYS}
        gross = totals['current']['gross_profit']
        net = totals['current']['net_income']
        sections = []
        for key in SECTION_KEYS:
            display = -raw_totals[key] if key in EXPENSE_KEYS else raw_totals[key]
            sections.append({
                'key': key,
                'amount': self._format_money(display, currency),
                'negative': display < 0,
                'account_count': len(grouped[key]),
            })
        return {
            'company': {
                'id': company.id, 'name': company.display_name,
                'currency_code': currency.name,
                'currency_symbol': currency.symbol or currency.name,
                'currency_digits': int(currency.decimal_places),
            },
            'recognition_basis': basis,
            'period': {'date_from': current_period['date_from'],
                       'date_to': current_period['date_to']},
            'period_controls': period_control,
            'comparison_controls': comparison_control,
            'periods': [{key: value for key, value in period.items()
                         if key != 'domain' and not key.startswith('_')}
                        for period in periods],
            'rows': rows,
            'is_partial_journals': bool(journal_ids),
            'sections': sections,
            'gross_profit': {'amount': self._format_money(gross, currency),
                             'negative': gross < 0},
            'net_profit': {'amount': self._format_money(net, currency),
                           'negative': net < 0},
            'reconciliation': reconciliation,
            'dashboard': self._dashboard_payload(
                grouped_by_period, totals, periods, currency, journal_ids,
                expense_breakdown=expense_breakdown,
                cost_of_sales_breakdown=cost_of_sales_breakdown,
            ),
        }

    @api.model
    def get_report(self, filters):
        self = self.with_context(_baseer_pl_inclusive=self._tax_inclusive_display(filters))
        self = self._with_payment_alloc_cache()
        company, journal_ids, periods, period_control, comparison_control = self._scope(filters)
        return self._build_report_payload(
            company, journal_ids, periods, period_control, comparison_control,
        )

    @api.model
    def action_print(self, filters):
        """Choose A4 orientation without doing a second financial aggregation."""
        if not isinstance(filters, dict) or filters.get('company_id') != self.env.company.id:
            raise AccessError(_('Print the report for the active company only.'))
        _company, _journals, periods, _period_control, _comparison_control = self._scope(filters)
        report_id = ('action_profit_loss_pdf_landscape' if len(periods) > 1
                     else 'action_profit_loss_pdf_portrait')
        return self.env.ref(f'baseer_profit_loss_report.{report_id}').report_action(
            [], data={'filters': filters}, config=False,
        )

    @api.model
    def get_accounts(self, filters, section, page=1):
        self = self.with_context(_baseer_pl_inclusive=self._tax_inclusive(filters))
        self = self._with_payment_alloc_cache()
        if section not in SECTION_KEYS:
            raise ValidationError(_('Select a profit and loss section.'))
        if type(page) is not int or page < 1:
            raise ValidationError(_('Select a valid page.'))
        company, _journal_ids, periods, _period_control, _comparison_control = self._scope(filters)
        # A detail request only needs this section, including its displayed
        # child types. Tax allocation still inspects the complete source move.
        section_domain = Domain('account_id.account_type', 'in',
                                list(SECTION_GROUPS.get(section, (section,))))
        tax_evidence = ({} if self.env.context.get('_baseer_pl_inclusive')
                        and section in ('income', 'income_other') else None)
        adjustments_by_period = {} if section in ('expense', 'expense_direct_cost') else None
        grouped_by_period = {}
        for period in periods:
            domain = period['domain'] & section_domain
            payment_scope = self._payment_scope(period, extra_domain=section_domain)
            extra = {'payment_scope': payment_scope} if payment_scope is not None else {}
            if tax_evidence is not None:
                evidence = tax_evidence.setdefault(period['key'], {})
                grouped_by_period[period['key']] = self._section_rows(
                    domain, tax_evidence_out=evidence, **extra,
                )
            elif adjustments_by_period is not None:
                adjustments = {}
                grouped_by_period[period['key']] = self._section_rows(
                    domain, adjustments_out=adjustments, **extra,
                )
                adjustments_by_period[period['key']] = adjustments
            else:
                grouped_by_period[period['key']] = self._section_rows(domain, **extra)
        if section == 'income':
            revenue_totals = {
                period['key']: sum(
                    (row['raw'] for row in grouped_by_period[period['key']]['income']),
                    Decimal('0'),
                )
                for period in periods
            }
        else:
            revenue_totals = self._period_revenue_totals(periods)
        return self._account_section(
            company, periods, grouped_by_period, section,
            page=page, tax_evidence=tax_evidence,
            revenue_totals=revenue_totals,
            adjustments_by_period=adjustments_by_period,
        )

    def _account_section(self, company, periods, grouped_by_period, section, page=None,
                         channel_periods=None, tax_evidence=None, revenue_totals=None,
                         adjustments_by_period=None, expense_categories=None):
        """Project already verified request-local groups; None selects the full section."""
        if revenue_totals is None:
            revenue_totals = {
                period['key']: sum(
                    (row['raw'] for row in grouped_by_period[period['key']]['income']),
                    Decimal('0'),
                )
                for period in periods
            }
        section_keys = SECTION_GROUPS.get(section, (section,))
        by_account = {}
        for period in periods:
            for section_key in section_keys:
                for row in grouped_by_period[period['key']][section_key]:
                    current = by_account.setdefault(row['account'].id, {
                        'account': row['account'], 'rows': {},
                    })
                    current['rows'][period['key']] = row
        ordered = sorted(by_account.values(), key=lambda row: (
            row['account'].code or '', row['account'].id,
        ))
        start = (page - 1) * self.PAGE_SIZE if page is not None else 0
        selected = ordered[start:start + self.PAGE_SIZE] if page is not None else ordered
        currency = company.currency_id
        accounts = []
        if channel_periods is None:
            selected_ids = [item['account'].id for item in selected]
            account_filter = Domain('account_id', 'in', selected_ids)
            channel_periods = {}
            if section in ('income', 'income_other'):
                for period in periods:
                    payment_scope = self._payment_scope(period, extra_domain=account_filter)
                    ch_kwargs = {}
                    if tax_evidence is not None:
                        ch_kwargs['_tax_evidence'] = tax_evidence[period['key']]
                    if payment_scope is not None:
                        ch_kwargs['payment_scope'] = payment_scope
                    channel_periods[period['key']] = self._revenue_channels(
                        company, period['domain'] & account_filter, **ch_kwargs,
                    )
        for row in selected:
            account = row['account']
            amounts = {}
            shares = {}
            counts = {}
            for period in periods:
                source = row['rows'].get(period['key'])
                raw = source['raw'] if source else Decimal('0')
                amounts[period['key']] = self._period_amount(raw, currency)
                shares[period['key']] = self._dashboard_percentage(raw, revenue_totals[period['key']])
                counts[period['key']] = source['count'] if source else 0
            current_raw = row['rows'].get('current', {}).get('raw', Decimal('0'))
            accounts.append({
                'id': account.id, 'code': account.code or '',
                'name': account.name or '',
                'amount': self._format_money(current_raw, currency),
                'negative': current_raw < 0,
                'move_line_count': counts['current'],
                'amounts': amounts, 'shares': shares, 'move_line_counts': counts,
                'channels': self._channel_period_payload(
                    account.id, periods, channel_periods, currency,
                    revenue_totals=revenue_totals),
            })
        total_amounts = {}
        total_shares = {}
        for period in periods:
            raw = sum((row['raw'] for key in section_keys
                       for row in grouped_by_period[period['key']][key]), Decimal('0'))
            total_amounts[period['key']] = self._period_amount(raw, currency)
            total_shares[period['key']] = self._dashboard_percentage(raw, revenue_totals[period['key']])
        payload = {
            'section': section, 'page': page, 'page_size': self.PAGE_SIZE,
            'total_count': len(ordered),
            'total_amount': total_amounts['current']['amount'],
            'total_amounts': total_amounts,
            'total_shares': total_shares,
            'accounts': accounts,
        }
        if section in ('expense', 'expense_direct_cost'):
            if expense_categories is None:
                types = (list(SECTION_GROUPS['expense']) if section == 'expense'
                         else ['expense_direct_cost'])
                expense_categories, _breakdown, _cat_totals = self._expense_analytic_breakdown(
                    company, periods, grouped_by_period, revenue_totals,
                    adjustments_by_period=adjustments_by_period, strict=True,
                    account_types=types,
                )
            payload['categories'] = expense_categories
        return payload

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

    def _channel_period_payload(self, account_id, periods, channel_periods, currency,
                                revenue_totals=None):
        keys = {}
        for period in periods:
            keys.update(channel_periods.get(period['key'], {}).get(account_id, {}))
        result = []
        for key, (name, _value) in sorted(keys.items()):
            amounts = {}
            shares = {}
            for period in periods:
                raw = channel_periods.get(period['key'], {}).get(account_id, {}).get(
                    key, ('', Decimal('0')))[1]
                amounts[period['key']] = self._period_amount(raw, currency)
                denom = revenue_totals.get(period['key'], Decimal('0')) if revenue_totals is not None else Decimal('0')
                shares[period['key']] = self._dashboard_percentage(raw, denom)
            result.append({
                'key': key,
                'name': name or self._unallocated_channel_label(),
                'amounts': amounts,
                'shares': shares,
            })
        return result

    def _unallocated_channel_label(self):
        return ('غير موزع حسب طريقة الدفع' if (self.env.lang or '').startswith('ar')
                else _('Unallocated by payment method'))

    @api.model
    def get_lines(self, filters, account_id, page=1, period_key='current'):
        """Return a guarded page of source AMLs; every linked move remains readable."""
        self = self.with_context(_baseer_pl_inclusive=self._tax_inclusive(filters))
        self = self._with_payment_alloc_cache()
        if type(account_id) is not int or account_id <= 0:
            raise ValidationError(_('Select a profit and loss account.'))
        if type(page) is not int or page < 1:
            raise ValidationError(_('Select a valid page.'))
        basis = self._recognition_basis(filters)
        company, start, end, journal_ids, domain = self._filters(filters, period_key)
        account = self.env['account.account'].with_context(active_test=False).browse(account_id)
        if not account.exists():
            raise AccessError(_('The selected account is not available.'))
        account.check_access('read')
        if company not in account.company_ids or account.account_type not in SECTION_KEYS:
            raise AccessError(_('The selected account is not available for this company.'))
        account_filter = Domain('account_id', '=', account.id)
        domain &= account_filter
        income = account.account_type not in EXPENSE_KEYS
        currency = company.currency_id
        if basis == 'payment':
            alloc = self._collect_payment_allocations(
                company, start, end, journal_ids, extra_domain=account_filter,
            )
            payment_scope = {
                'company': company, 'start': start, 'end': end,
                'journal_ids': journal_ids, 'extra_domain': account_filter,
                'allocation': alloc,
            }
            adjustments = {}
            grouped = self._verified_groups(
                domain, adjustments_out=adjustments, payment_scope=payment_scope,
            ).get(account.id)
            debit = grouped['debit'] if grouped else Decimal('0')
            credit = grouped['credit'] if grouped else Decimal('0')
            count = grouped['count'] if grouped else 0
            total = credit - debit if income else debit - credit
            ordered_lines = sorted(
                alloc['lines'], key=lambda item: (item.date or date.min, item.id),
            )
            offset = (page - 1) * self.PAGE_SIZE
            selected = ordered_lines[offset:offset + self.PAGE_SIZE]
            rows = []
            for line in selected:
                num, den = alloc['ratio_by_line_id'][line.id]
                line_debit = self._scale_amount(self._decimal(line.debit), num, den, currency)
                line_credit = self._scale_amount(self._decimal(line.credit), num, den, currency)
                raw = line_credit - line_debit if income else line_debit - line_credit
                display = raw + adjustments.get(line, Decimal('0'))
                rows.append({
                    'id': line.id,
                    'date': fields.Date.to_string(line.date),
                    'move_id': line.move_id.id,
                    'move_name': line.move_id.name or '',
                    'label': line.name or '',
                    'debit': self._format_money(line_debit, currency),
                    'credit': self._format_money(line_credit, currency),
                    'amount': self._format_money(display, currency),
                    'negative': display < 0,
                })
            return {
                'account_id': account.id, 'period_key': period_key, 'page': page,
                'page_size': self.PAGE_SIZE,
                'total_count': count,
                'total_amount': self._format_money(total, currency),
                'lines': rows,
            }
        AML = self.env['account.move.line'].with_context(active_test=False)
        grouped = self._verified_groups(domain).get(account.id)
        debit = grouped['debit'] if grouped else Decimal('0')
        credit = grouped['credit'] if grouped else Decimal('0')
        count = grouped['count'] if grouped else 0
        total = credit - debit if income else debit - credit
        selected = AML.search(domain, order='date asc, id asc',
                              offset=(page - 1) * self.PAGE_SIZE,
                              limit=self.PAGE_SIZE)
        self._verify_links(selected)
        rows = []
        adjustments = self._inclusive_adjustments(domain) if self.env.context.get('_baseer_pl_inclusive') else {}
        for line in selected:
            debit, credit = self._decimal(line.debit), self._decimal(line.credit)
            raw = credit - debit if income else debit - credit
            display = raw + adjustments.get(line, Decimal('0'))
            rows.append({
                'id': line.id,
                'date': fields.Date.to_string(line.date),
                'move_id': line.move_id.id,
                'move_name': line.move_id.name or '',
                'label': line.name or '',
                'debit': self._format_money(debit, currency),
                'credit': self._format_money(credit, currency),
                'amount': self._format_money(display, currency),
                'negative': display < 0,
            })
        display_total = total
        return {
            'account_id': account.id, 'period_key': period_key, 'page': page,
            'page_size': self.PAGE_SIZE,
            'total_count': count,
            'total_amount': self._format_money(display_total, currency),
            'lines': rows,
        }

    @api.model
    def get_account_action(self, filters, account_id, period_key='current'):
        """Return the native Journal Items action for one verified report account.

        The report stays a compact summary.  Odoo's list view owns searching,
        paging and large result sets instead of inserting them below the report.
        """
        if type(account_id) is not int or account_id <= 0:
            raise ValidationError(_('Select a profit and loss account.'))
        basis = self._recognition_basis(filters)
        company, start, end, journal_ids, domain = self._filters(filters, period_key)
        account = self.env['account.account'].with_context(active_test=False).browse(account_id)
        if not account.exists():
            raise AccessError(_('The selected account is not available.'))
        account.check_access('read')
        if company not in account.company_ids or account.account_type not in SECTION_KEYS:
            raise AccessError(_('The selected account is not available for this company.'))
        account_filter = Domain('account_id', '=', account.id)
        if basis == 'payment':
            alloc = self._collect_payment_allocations(
                company, start, end, journal_ids, extra_domain=account_filter,
            )
            payment_scope = {
                'company': company, 'start': start, 'end': end,
                'journal_ids': journal_ids, 'extra_domain': account_filter,
                'allocation': alloc,
            }
            if account.id not in self._verified_groups(domain & account_filter, payment_scope=payment_scope):
                raise AccessError(_('The selected account is not available for this period.'))
            action_domain = [('id', 'in', alloc['lines'].ids)]
        else:
            if account.id not in self._verified_groups(domain & account_filter):
                raise AccessError(_('The selected account is not available for this period.'))
            action_domain = [
                ('company_id', '=', company.id),
                ('parent_state', '=', 'posted'),
                ('date', '>=', fields.Date.to_string(start)),
                ('date', '<=', fields.Date.to_string(end)),
                ('account_id', '=', account.id),
            ]
            if journal_ids:
                action_domain.append(('journal_id', 'in', journal_ids))
        return {
            'type': 'ir.actions.act_window',
            'name': _('Journal Items'),
            'res_model': 'account.move.line',
            'views': [[False, 'list'], [False, 'form']],
            'target': 'current',
            'domain': action_domain,
        }

    @api.model
    def get_source_line(self, filters, line_id, period_key='current'):
        """Recheck one source immediately before opening its AML form."""
        if type(line_id) is not int or line_id <= 0:
            raise ValidationError(_('Select a source entry.'))
        basis = self._recognition_basis(filters)
        company, start, end, journal_ids, domain = self._filters(filters, period_key)
        if basis == 'payment':
            alloc = self._collect_payment_allocations(
                company, start, end, journal_ids, extra_domain=Domain('id', '=', line_id),
            )
            if line_id not in alloc['ratio_by_line_id']:
                raise AccessError(_('The source entry is not available.'))
            line = self.env['account.move.line'].with_context(active_test=False).browse(line_id)
            self._verify_links(line)
            return {'line_id': line.id, 'move_id': line.move_id.id}
        line = self.env['account.move.line'].with_context(active_test=False).search(
            domain & Domain('id', '=', line_id), limit=1,
        )
        if not line:
            raise AccessError(_('The source entry is not available.'))
        self._verify_links(line)
        return {'line_id': line.id, 'move_id': line.move_id.id}
