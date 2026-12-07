"""Expose the native cash movement engine through the existing Heritage report."""

from odoo import api, fields, models


class BaseerCashCategoryHandler(models.AbstractModel):
    _name = 'eh.account.dynamic.report.handler.baseer_cash_categories'
    _inherit = 'eh.account.dynamic.report.handler'
    _description = 'Baseer cash movement by category'

    REPORT_CODE = 'baseer_cash_categories'
    REPORT_NAME = 'Cash movement by category'

    @api.model
    @api.private
    def build_default_options(self):
        options = super().build_default_options()
        options.update(baseer_include_tax=True, posted_only=True,
                       baseer_months=[fields.Date.context_today(self).strftime('%Y-%m')])
        return options

    @api.model
    @api.private
    def normalize_options(self, options):
        options = options or {}
        engine = self.env['baseer.cash.movement.engine']
        engine._validate_filters(options)
        result = super().normalize_options(options)
        result['baseer_include_tax'] = options.get('baseer_include_tax', True)
        if 'baseer_months' in options:
            result['baseer_months'] = engine._validate_months(options['baseer_months'])
        return result

    @api.model
    @api.private
    def compute(self, options):
        return self.env['baseer.cash.movement.engine']._compute(options)

    @api.model
    @api.private
    def get_drilldown_action(self, options, line_id):
        engine = self.env['baseer.cash.movement.engine']
        engine._validate_drilldown_row(line_id)
        return engine._get_drilldown_action(self.normalize_options(options or {}), line_id)


class BaseerCashReportRegistry(models.Model):
    _inherit = 'eh.account.dynamic.report'

    @api.private
    def _eh_render_result(self, options, result_format='json', use_cache=True,
                          result_builder=None, persist_payload=True):
        self.ensure_one()
        if self.code == 'baseer_cash_categories':
            use_cache = False
        return super()._eh_render_result(options, result_format=result_format, use_cache=use_cache,
                                         result_builder=result_builder, persist_payload=persist_payload)
