"""Read-only, posted P&L in the company's currency."""

from collections import Counter
from calendar import monthrange
from datetime import date, timedelta
from decimal import Decimal, ROUND_HALF_UP, localcontext
import re

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, ValidationError
from odoo.fields import Domain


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
