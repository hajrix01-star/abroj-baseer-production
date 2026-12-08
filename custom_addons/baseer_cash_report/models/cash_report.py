import logging
from contextlib import contextmanager
from time import perf_counter

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError


_logger = logging.getLogger(__name__)
_READER_GROUP = 'baseer_cash_report.group_cash_report_reader'
_LEGACY_REPORT_MODEL = 'eh.account.dynamic.report'
_LEGACY_CASH_MODULE = 'baseer_cash_categories'


@contextmanager
def _measure_operation(operation):
    started = perf_counter()
    status = 'ok'
    try:
        yield
    except AccessError:
        status = 'denied'
        raise
    except UserError:
        status = 'rejected'
        raise
    except Exception:
        status = 'error'
        raise
    finally:
        _logger.info('Native cash report operation=%s status=%s elapsed_ms=%.1f',
                     operation, status, (perf_counter() - started) * 1000)


class BaseerCashReportViewer(models.AbstractModel):
    _name = 'baseer.cash.report.viewer'
    _description = 'Baseer Cash Movement Report Viewer'

    def _legacy_can_read(self, *, allow_inactive_adapter=True):
        if _LEGACY_REPORT_MODEL not in self.env:
            return allow_inactive_adapter

        lookup = self.env['ir.model.data']._xmlid_to_res_model_res_id
        menu_model, menu_id = lookup(f'{_LEGACY_CASH_MODULE}.menu_cash_categories')
        report_model, report_id = lookup(f'{_LEGACY_CASH_MODULE}.report_cash_categories')
        if not menu_id and not report_id:
            # Heritage Base can stay installed after its cash adapter has been removed.
            return allow_inactive_adapter and not self.env['ir.module.module'].sudo().search_count([
                ('name', '=', _LEGACY_CASH_MODULE),
                ('state', 'not in', ('uninstalled', 'uninstallable')),
            ], limit=1)

        if menu_model != 'ir.ui.menu' or report_model != _LEGACY_REPORT_MODEL:
            return False

        menu = self.env[menu_model].browse(menu_id)
        report = self.env[report_model].browse(report_id)
        try:
            visible = self.env['ir.ui.menu']._visible_menu_ids()
            while menu:
                if menu.id not in visible:
                    return False
                menu = menu.parent_id
            return bool(report.exists() and report.has_access('read'))
        except AccessError:
            return False

    def _check_report_access(self):
        if not self.env.user.active or not self.env.user.has_group(_READER_GROUP) or not self._legacy_can_read():
            raise AccessError(_('You do not have access to the cash movement report.'))
        self.env['account.move.line'].check_access('read')
        self.env['account.move'].check_access('read')

    def _prepare_scope(self, options):
        self._check_report_access()
        if type(options) is not dict or options.keys() != {'company_id', 'months', 'include_tax'}:
            raise ValidationError(_('Select a company, calendar months, and a VAT basis.'))
        company_id = options['company_id']
        if type(company_id) is not int or type(options['include_tax']) is not bool:
            raise ValidationError(_('Select a valid company and VAT basis.'))
        if company_id not in self.env.user.company_ids.ids:
            raise AccessError(_('The requested company is outside your authorized companies.'))

        engine = self.env['baseer.cash.movement.engine'].with_context(allowed_company_ids=[company_id])
        company = engine.env.company
        company.check_access('read')
        engine_options = {
            'company_ids': [company.id],
            'baseer_months': engine._validate_months(options['months']),
            'baseer_include_tax': options['include_tax'],
            'posted_only': True,
        }
        return engine, company, engine_options

    @api.model
    @api.readonly
    def bootstrap(self):
        with _measure_operation('bootstrap'):
            self._check_report_access()
            companies = self.env.user.company_ids
            companies = companies.with_context(allowed_company_ids=companies.ids)
            return {
                'companies': companies.sorted('name').read(['name']),
                'options': {
                    'company_id': self.env.company.id,
                    'months': [fields.Date.context_today(self).strftime('%Y-%m')],
                    'include_tax': True,
                },
            }

    def _get_payload(self, options):
        engine, company, engine_options = self._prepare_scope(options)
        payload = engine._compute(engine_options)
        currency = company.currency_id
        return dict(payload, currency={
            'id': currency.id,
            'name': currency.name,
            'symbol': currency.symbol,
            'position': currency.position,
            'decimal_places': currency.decimal_places,
            'multi_currency': False,
        }), company

    @api.model
    @api.readonly
    def load_report(self, options):
        with _measure_operation('load'):
            payload, _company = self._get_payload(options)
            return payload

    @api.model
    @api.readonly
    def drill_report(self, options, row_id, column):
        with _measure_operation('drill'):
            engine, _company, engine_options = self._prepare_scope(options)
            if type(row_id) is not str or not row_id or len(row_id) > 4096:
                raise ValidationError(_('Invalid cash report row.'))
            if type(column) is not str or not column or len(column) > 64:
                raise ValidationError(_('Invalid cash report column.'))
            return engine._get_drilldown_action(dict(engine_options, baseer_drill_column=column), row_id)
