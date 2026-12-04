"""Bounded presentation of keyed P&L periods and all account sections."""

from decimal import Decimal

from odoo import _, models
from odoo.exceptions import ValidationError
from odoo.fields import Domain
from odoo.addons.baseer_reports_menu.report_values import export_document, require_active_filters, source_money
from ..report.profit_loss_report import LABELS
from .profit_loss import SECTION_GROUPS


class ProfitLossExport(models.AbstractModel):
    _inherit = 'baseer.profit.loss.report'

    def _get_export_document(self, filters):
        self = self.with_context(_baseer_pl_inclusive=self._tax_inclusive_display(filters))
        self = self._with_payment_alloc_cache()
        require_active_filters(self.env, filters, {
            'company_id', 'period', 'comparison', 'journal_ids', 'date_from', 'date_to',
            'period_mode', 'anchor_date', 'period_direction', 'comparison_mode', 'comparison_count',
            'comparison_order', 'comparison_date_from', 'comparison_date_to', 'tax_inclusive',
            'recognition_basis',
        })
        company, journal_ids, periods, _period_control, _comparison_control = self._scope(filters)
        recognition_basis = periods[0].get('_basis', 'accrual') if periods else 'accrual'
        grouped = {}
        adjustments_by_period = {}
        for period in periods:
            adjustments = {}
            payment_scope = self._payment_scope(period)
            kwargs = {'adjustments_out': adjustments}
            if payment_scope is not None:
                kwargs['payment_scope'] = payment_scope
            grouped[period['key']] = self._section_rows(
                period['domain'], **kwargs,
            )
            adjustments_by_period[period['key']] = adjustments
        report_rows, totals = self._report_rows(grouped, periods, company.currency_id)
        if recognition_basis == 'payment':
            report_rows = report_rows + self._reference_rows(
                company, periods, totals, company.currency_id,
            )
        # All collections live only in this call. The normal verified collectors,
        # account ordering, native amounts and channel allocation remain authoritative.
        # Reject an excessive account projection before the optional POS work.
        section_ids = {}
        for row in report_rows:
            if row.get('expandable'):
                keys = SECTION_GROUPS.get(row['section'], (row['section'],))
                section_ids[row['section']] = {
                    entry['account'].id for period in periods for key in keys
                    for entry in grouped[period['key']][key]
                }
        if len(report_rows) + sum(map(len, section_ids.values())) > 5000:
            raise ValidationError(_('The export is limited to 5,000 rows. Narrow the period or selected journals.'))
        # Account type is singular; combined expense is the only multi-type row.
        # Fail closed if a future layout renders any account in two sections,
        # because its repeated channel rows would need a section-aware budget.
        rendered_ids = [account_id for ids in section_ids.values() for account_id in ids]
        if len(set(rendered_ids)) != len(rendered_ids):
            raise ValidationError(_('The export account sections overlap. Retry after correcting the report layout.'))
        revenue_totals = {period['key']: totals[period['key']]['income'] for period in periods}
        expense_categories, _expense_breakdown, expense_cat_totals = self._expense_analytic_breakdown(
            company, periods, grouped, revenue_totals,
            adjustments_by_period=adjustments_by_period, strict=True,
        )
        cost_categories, _cost_breakdown, cost_cat_totals = self._expense_analytic_breakdown(
            company, periods, grouped, revenue_totals,
            adjustments_by_period=adjustments_by_period, strict=True,
            account_types=('expense_direct_cost',),
        )
        analytic_sections = {'expense', 'expense_direct_cost'}
        non_expense_account_count = sum(
            len(ids) for sec, ids in section_ids.items() if sec not in analytic_sections
        )
        expense_row_count = sum(1 + len(cat['lines']) for cat in expense_categories)
        cost_row_count = sum(1 + len(cat['lines']) for cat in cost_categories)
        base_row_count = len(report_rows) + non_expense_account_count + expense_row_count + cost_row_count
        if base_row_count > 5000:
            raise ValidationError(_('The export is limited to 5,000 rows. Narrow the period or selected journals.'))
        income_ids = sorted(section_ids.get('income', set()) | section_ids.get('income_other', set()))
        channel_periods = {}
        budget = {'keys': set(), 'limit': 5000 - base_row_count}
        income_filter = Domain('account_id', 'in', income_ids)
        for period in periods if income_ids else []:
            payment_scope = self._payment_scope(period, extra_domain=income_filter)
            ch_kwargs = {'_export_channel_budget': budget}
            if payment_scope is not None:
                ch_kwargs['payment_scope'] = payment_scope
            channels = self._revenue_channels(
                company, period['domain'] & income_filter, **ch_kwargs,
            )
            # Also guard extension collectors before creating any display payload.
            for account_id, entries in channels.items():
                for key in entries:
                    self._claim_export_channel(budget, account_id, key)
            channel_periods[period['key']] = channels
        arabic = (self.env.lang or '').startswith('ar')
        period_labels = [('الفترة' if arabic else 'Period') + (f' {index}' if len(periods) > 1 else '')
                         for index in range(1, len(periods) + 1)]
        columns = [{'key': 'label', 'label': 'الحساب' if arabic else 'Account', 'type': 'text', 'width': 52}]
        for period, label in zip(periods, period_labels):
            columns.append({
                'key': period['key'],
                'label': label if len(periods) > 1 else ('المبلغ' if arabic else 'Amount'),
                'type': 'money',
                'width': 22,
            })
            columns.append({
                'key': f"{period['key']}_share",
                'label': (f'{label} (%)' if len(periods) > 1
                          else ('% من الإيرادات' if arabic else '% of revenue')),
                'type': 'percent',
                'width': 14,
            })
        rows = []

        def share_cell(shares_dict, period_key):
            share = (shares_dict or {}).get(period_key)
            if not share or not share.get('available') or not share.get('ratio'):
                return None
            return Decimal(share['ratio'])

        def add_row(label, amounts, shares=None, kind='detail', indent=0):
            if len(rows) >= 5000:
                raise ValidationError(_('The export is limited to 5,000 rows. Narrow the period or selected journals.'))
            cells = {'label': label}
            for period in periods:
                pk = period['key']
                cells[pk] = source_money(amounts[pk]['amount'])
                cells[f'{pk}_share'] = share_cell(shares, pk)
            rows.append({'kind': kind, 'indent': indent, 'cells': cells})

        for row in report_rows:
            label = LABELS.get(row['key'], (row['label'], row['label']))[0 if arabic else 1]
            export_kind = (
                'total' if row['kind'] == 'result'
                else 'detail' if row['kind'] == 'reference'
                else row['kind']
            )
            add_row(label, row['amounts'], row.get('shares'), export_kind)
            if not row.get('expandable'):
                continue
            if row['section'] == 'expense':
                for category in expense_categories:
                    add_row(category['name'], category['amounts'], category.get('shares'), indent=1)
                    for line in category['lines']:
                        line_label = f"{line['code']} {line['name']}".strip()
                        add_row(line_label, line['amounts'], line.get('shares'), indent=2)
                continue
            if row['section'] == 'expense_direct_cost':
                for category in cost_categories:
                    add_row(category['name'], category['amounts'], category.get('shares'), indent=1)
                    for line in category['lines']:
                        line_label = f"{line['code']} {line['name']}".strip()
                        add_row(line_label, line['amounts'], line.get('shares'), indent=2)
                continue
            detail = self._account_section(
                company, periods, grouped, row['section'],
                channel_periods=channel_periods, revenue_totals=revenue_totals,
            )
            if detail['total_count'] != len(detail['accounts']):
                raise ValidationError(_('The complete report is not available. Retry.'))
            for account in detail['accounts']:
                add_row(f"{account['code']} {account['name']}".strip(),
                        account['amounts'], account.get('shares'), indent=1)
                for channel in account.get('channels', []):
                    add_row(channel['name'], channel['amounts'], channel.get('shares'), indent=2)
        journals = self.env['account.journal'].with_context(active_test=False).browse(journal_ids)
        journals.check_access('read')
        basis = 'شامل الضريبة' if arabic else 'Tax inclusive'
        rec_basis_label = (
            ('تاريخ الدفع الفعلي' if recognition_basis == 'payment' else 'الأساس المحاسبي (تاريخ القيد)')
            if arabic else
            ('Payment date' if recognition_basis == 'payment' else 'Accounting date (Accrual)')
        )
        metadata = [
            ('أساس الضريبة' if arabic else 'Tax basis', basis),
            ('أساس الاعتراف' if arabic else 'Recognition basis', rec_basis_label),
            ('الدفاتر' if arabic else 'Journals', ', '.join(journals.mapped('display_name')) if journals
             else ('جميع الدفاتر' if arabic else 'All journals')),
        ]
        metadata += [(label, f"{period['date_from']} — {period['date_to']}") for period, label in zip(periods, period_labels)]
        title = 'الربح والخسارة — شامل الضريبة' if arabic else 'Profit and Loss — Tax inclusive'
        reconciliation = self._reconciliation_payload(
            company, journal_ids, periods, grouped, totals,
            adjustments_by_period, expense_cat_totals,
            cost_of_sales_cat_totals=cost_cat_totals,
        )
        notes = ['الأرقام شاملة الضريبة' if arabic else 'Figures include VAT']
        if not reconciliation['ok']:
            mismatches = [item for item in reconciliation['periods'] if not item['ok']]
            for item in mismatches or reconciliation['periods']:
                notes.append(
                    f"تنبيه: مجموع التقرير لا يطابق مجموع قيود الفترة ({item['label']}) — الفرق: {item['difference']}"
                    if arabic else
                    f"Warning: report total does not match period ledger entries ({item['label']}) — difference: {item['difference']}"
                )
        return export_document(self.env, title, columns, rows, metadata=metadata, notes=notes)
