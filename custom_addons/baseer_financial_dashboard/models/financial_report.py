"""Isolated projection of the posted P&L, preserving the billing report."""
from odoo import _, api, models
from odoo.exceptions import AccessError, ValidationError


class FinancialDashboardReport(models.AbstractModel):
    _name = 'baseer.financial.dashboard.report'
    _inherit = 'baseer.profit.loss.report'
    _description = 'Financial Dashboard Profit and Loss Projection'

    @api.model
    def get_dashboard_report(self, filters):
        self = self.with_context(_baseer_pl_inclusive=self._tax_inclusive_display(filters))
        self = self._with_payment_alloc_cache()
        dashboard = self.env.ref(
            'baseer_financial_dashboard.dashboard_financial_performance',
            raise_if_not_found=False,
        )
        if not dashboard:
            raise AccessError(_('The financial dashboard is not available.'))
        dashboard.check_access('read')
        dashboard.check_access_rule('read')
        if dashboard.baseer_dashboard_kind != 'financial_dashboard' or not dashboard.is_published:
            raise AccessError(_('The financial dashboard is not available.'))
        if dashboard.group_ids and not (dashboard.group_ids & self.env.user.all_group_ids):
            raise AccessError(_('The financial dashboard is not available.'))
        company, journal_ids, periods, period_control, comparison_control = self._scope(filters)
        if dashboard.company_ids and (
            company not in dashboard.company_ids or self.env.company not in dashboard.company_ids
        ):
            raise AccessError(_('The financial dashboard is not available for this company.'))
        if len(periods) > 2:
            raise ValidationError(_('Select no more than one comparison period.'))
        return self._build_report_payload(
            company, journal_ids, periods, period_control, comparison_control,
        )
