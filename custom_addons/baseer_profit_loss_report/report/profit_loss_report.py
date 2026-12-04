"""A4 print adapter for the existing posted profit/loss report."""

from odoo import _, fields, models
from odoo.exceptions import AccessError, ValidationError


LABELS = {
    'income': ('الإيرادات', 'Income'),
    'cost_of_sales': ('تكلفة المواد', 'Cost of Sales'),
    'gross_profit': ('إجمالي الربح', 'Gross Profit'),
    'expense': ('المصروفات', 'Expense'),
    'net_operating_income': ('صافي الربح التشغيلي', 'Net Operating Income'),
    'other_income': ('إيرادات أخرى', 'Other Income'),
    'other_expense': ('مصروفات أخرى', 'Other Expense'),
    'net_other_income': ('صافي الإيرادات الأخرى', 'Net Other Income'),
    'net_income': ('صافي الربح', 'Net Income'),
    'unpaid_vendor_bills': (
        'فواتير موردين غير مسددة (للعلم — غير داخل في الحساب)',
        'Unpaid vendor bills (for reference — not included in the result)',
    ),
    'unpaid_customer_invoices': (
        'فواتير عملاء غير محصّلة (للعلم — غير داخل في الحساب)',
        'Unpaid customer invoices (for reference — not included in the result)',
    ),
}


class _ProfitLossPdfValues:
    _pdf_landscape = False

    @staticmethod
    def _share_display(entity, period_key):
        share = (entity.get('shares') or {}).get(period_key) or {}
        return share.get('display', '') if share.get('available') else ''

    def _get_report_values(self, docids, data=None):
        if docids or not isinstance(data, dict) or not isinstance(data.get('filters'), dict):
            raise ValidationError(_('Select valid profit and loss filters.'))
        filters = data['filters']
        if type(filters.get('company_id')) is not int or filters['company_id'] != self.env.company.id:
            raise AccessError(_('Print the report for the active company only.'))
        # get_report is the sole financial read. It enforces the accounting group,
        # ACLs, record rules, all selected periods, and journal ownership.
        report = self.env['baseer.profit.loss.report'].get_report(filters)
        periods = report['periods']
        if not 1 <= len(periods) <= 4 or (len(periods) > 1) != self._pdf_landscape:
            raise ValidationError(_('Select the correct page layout for this comparison.'))
        journal_ids = filters.get('journal_ids', [])
        journals = self.env['account.journal'].with_context(active_test=False).browse(journal_ids)
        journals.check_access('read')
        arabic = (self.env.user.lang or '').startswith('ar')
        labels = {key: pair[0 if arabic else 1] for key, pair in LABELS.items()}
        source = self.env['baseer.profit.loss.report']
        revenue_accounts = {}
        for key, section in (('income', 'income'), ('other_income', 'income_other')):
            revenue_accounts[key] = []
            page = 1
            while True:
                detail = source.get_accounts(filters, section, page)
                revenue_accounts[key].extend(detail['accounts'])
                if page * detail['page_size'] >= detail['total_count']:
                    break
                page += 1
        analytic_categories = {}
        for key, section in (('cost_of_sales', 'expense_direct_cost'), ('expense', 'expense')):
            detail = source.get_accounts(filters, section, 1)
            analytic_categories[key] = detail.get('categories') or []
        return {
            'doc_ids': [],
            'doc_model': 'baseer.profit.loss.report',
            'company_record': self.env.company,
            'report': report,
            'periods': periods,
            'rows': report['rows'],
            'revenue_accounts': revenue_accounts,
            'analytic_categories': analytic_categories,
            'share_display': self._share_display,
            'labels': labels,
            'journal_names': ', '.join(journals.mapped('display_name')),
            'arabic': arabic,
            'generated_at': fields.Datetime.context_timestamp(self, fields.Datetime.now()),
        }


class ProfitLossPdfPortrait(_ProfitLossPdfValues, models.AbstractModel):
    _name = 'report.baseer_profit_loss_report.profit_loss_pdf_portrait'
    _description = 'Baseer Profit and Loss A4 Portrait'


class ProfitLossPdfLandscape(_ProfitLossPdfValues, models.AbstractModel):
    _name = 'report.baseer_profit_loss_report.profit_loss_pdf_landscape'
    _description = 'Baseer Profit and Loss A4 Landscape'
    _pdf_landscape = True
