from collections import defaultdict
from datetime import date

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, ValidationError
from odoo.tools.date_utils import end_of, start_of


SUMMARY_ACCOUNTING_MANAGER_PARAM = 'baseer_end_of_day.summary_accounting_manager_user_id'
REPORT_PAGE_SIZE = 31
DETAIL_PAGE_SIZE = 50
BILL_STATES = ('draft', 'posted', 'cancel')


class EndDayManagementSummary(models.Model):
    _inherit = 'baseer.end.day.report'

    @api.model
    def can_view_management_summary(self):
        user = self.env.user
        if user.has_group('baseer_access_roles.group_owner'):
            return self.has_access('read')
        if (user.has_group('baseer_access_roles.group_accountant')
                or not user.has_group('account.group_account_manager')):
            return False
        selected_manager = self.env['ir.config_parameter'].sudo().get_param(
            SUMMARY_ACCOUNTING_MANAGER_PARAM, '',
        )
        return selected_manager == str(user.id) and self.has_access('read')

    @api.model
    def _check_management_summary_access(self):
        if not self.can_view_management_summary():
            raise AccessError(_('You do not have access to the end-of-day summary.'))

    @api.model
    def _summary_date(self, value, default):
        if not value:
            return default
        try:
            return fields.Date.to_date(value) if isinstance(value, date) else date.fromisoformat(value)
        except (TypeError, ValueError):
            raise ValidationError(_('Choose a valid date.')) from None

    @api.model
    def _summary_offset(self, page, page_size):
        if type(page) is not int or page < 0 or page > 1_000_000:
            raise ValidationError(_('Choose a valid page.'))
        return page * page_size

    @api.model
    def _summary_bill_counts(self, company, report_domain, reports):
        # Invoice states are already disclosed on end-of-day lines, including to
        # the management role without native Accounting access. Read only
        # aggregate states for source rows in the active company.
        moves = self.env['account.move'].sudo()
        move_domain = [
            ('company_id', '=', company.id),
            ('move_type', '=', 'in_invoice'),
            ('state', 'in', BILL_STATES),
            ('baseer_eod_line_id.company_id', '=', company.id),
        ]
        period_domain = move_domain + [
            ('baseer_eod_line_id.report_id.' + field, operator, value)
            for field, operator, value in report_domain
        ]
        period_counts = dict.fromkeys(BILL_STATES, 0)
        period_counts.update(moves._read_group(period_domain, ['state'], ['__count']))

        daily_counts = defaultdict(lambda: dict.fromkeys(BILL_STATES, 0))
        lines = self.env['baseer.end.day.line'].search_fetch(
            [('company_id', '=', company.id), ('report_id', 'in', reports.ids)], ['report_id'],
        )
        report_by_line = {line.id: line.report_id.id for line in lines}
        groups = moves._read_group(
            move_domain + [('baseer_eod_line_id', 'in', lines.ids)],
            ['baseer_eod_line_id', 'state'], ['__count'],
        )
        for line, state, count in groups:
            daily_counts[report_by_line[line.id]][state] += count
        return period_counts, daily_counts

    @api.model
    def _summary_cash(self, company, report_domain):
        # The EOD lookup view deliberately uses the native POS method's ID.
        # Include archived methods so old reports still reconcile.
        cash_methods = self.env['pos.payment.method'].sudo().with_context(active_test=False).search([
            ('company_id', '=', company.id),
            ('is_cash_count', '=', True),
        ])
        payment_domain = [
            ('company_id', '=', company.id),
            ('payment_method_id', 'in', cash_methods.ids),
        ] + [('report_id.' + field, operator, value) for field, operator, value in report_domain]

        [(cash_receipts,)] = self.env['baseer.end.day.payment']._read_group(
            payment_domain, [], ['amount:sum'],
        )
        missing = self.search_count(report_domain + [
            '|', ('sales_refreshed_at', '=', False),
            '&', ('sales_total', '!=', 0), ('payment_line_ids', '=', False),
        ])
        return cash_receipts or 0.0, missing

    @api.model
    def get_management_summary(self, date_from=None, date_to=None, report_state='confirmed', page=0):
        self._check_management_summary_access()
        if report_state not in ('confirmed', 'draft', 'all'):
            raise ValidationError(_('Choose a valid report status.'))
        offset = self._summary_offset(page, REPORT_PAGE_SIZE)
        today = fields.Date.context_today(self)
        date_from = self._summary_date(date_from, start_of(today, 'month'))
        date_to = self._summary_date(date_to, end_of(today, 'month'))
        if date_from > date_to:
            raise ValidationError(_('The start date must be on or before the end date.'))

        company = self.env.company
        currency = company.currency_id
        domain = [
            ('company_id', '=', company.id),
            ('business_date', '>=', date_from),
            ('business_date', '<=', date_to),
        ]
        if report_state != 'all':
            domain.append(('state', '=', report_state))

        [(count, sales, cash, custody)] = self._read_group(
            domain, [], ['__count', 'sales_total:sum', 'cash_total:sum', 'custody_total:sum'],
        )
        reports = self.search_fetch(
            domain, ['business_date', 'state', 'sales_total', 'cash_total', 'custody_total'],
            offset=offset, limit=REPORT_PAGE_SIZE,
        )
        bills, daily_bills = self._summary_bill_counts(company, domain, reports)
        cash_receipts, missing = self._summary_cash(company, domain)
        last_confirmed = self.search([
            ('company_id', '=', company.id),
            ('business_date', '>=', start_of(date_to, 'month')),
            ('business_date', '<=', date_to),
            ('state', '=', 'confirmed'),
        ], limit=1, order='business_date desc')

        return {
            'company': {'id': company.id, 'name': company.name, 'currency': currency.name},
            'date_from': date_from.isoformat(),
            'date_to': date_to.isoformat(),
            'report_state': report_state,
            'page': page,
            'page_size': REPORT_PAGE_SIZE,
            'total_count': count,
            'cards': {
                'report_count': count,
                'sales': currency.round(sales or 0.0),
                'cash_expenses': currency.round(cash or 0.0),
                'custody_expenses': currency.round(custody or 0.0),
                'remaining_custody': last_confirmed.custody_remaining if last_confirmed else 0.0,
                'custody_as_of': date_to.isoformat(),
                'cash_receipts': currency.round(cash_receipts),
                'remaining_cash': None if missing else currency.round(cash_receipts - (cash or 0.0)),
                'missing_snapshots': missing,
                'bills': bills,
            },
            'reports': [{
                'id': report.id,
                'date': report.business_date.isoformat(),
                'state': report.state,
                'sales': report.sales_total,
                'cash': report.cash_total,
                'custody': report.custody_total,
                'draft_bills': daily_bills[report.id]['draft'],
                'posted_bills': daily_bills[report.id]['posted'],
            } for report in reports],
        }

    @api.model
    def get_management_report_details(self, report_id, source='all', bill_status='all', page=0):
        self._check_management_summary_access()
        offset = self._summary_offset(page, DETAIL_PAGE_SIZE)
        if source not in ('all', 'cash', 'custody'):
            raise ValidationError(_('Choose a valid expense source.'))
        if bill_status not in ('all', 'none', 'pending', *BILL_STATES):
            raise ValidationError(_('Choose a valid vendor bill status.'))
        if type(report_id) is not int or report_id <= 0:
            raise ValidationError(_('Choose a saved end-of-day report.'))

        report = self.search([('id', '=', report_id), ('company_id', '=', self.env.company.id)], limit=1)
        if not report:
            raise AccessError(_('This report is not available in the active company.'))

        domain = [('company_id', '=', self.env.company.id), ('report_id', '=', report.id)]
        if source != 'all':
            domain.append(('type', '=', source))
        lines = self.env['baseer.end.day.line'].search_fetch(
            domain, ['type', 'item_id', 'supplier_id', 'employee_id', 'amount'],
        )
        if bill_status != 'all':
            lines = lines.filtered(lambda line: line.vendor_bill_status == bill_status)
        visible_lines = lines[offset:offset + DETAIL_PAGE_SIZE]
        return {
            'report': {'id': report.id, 'date': report.business_date.isoformat()},
            'page': page,
            'page_size': DETAIL_PAGE_SIZE,
            'total_count': len(lines),
            'lines': [{
                'id': line.id,
                'item': line.item_id.name,
                'supplier': line.supplier_id.display_name if line.supplier_id.has_access('read') else False,
                'employee': line.employee_id.display_name if line.employee_id.has_access('read') else False,
                'source': line.type,
                'amount': line.amount,
                'bill_status': line.vendor_bill_status,
                'bill_can_open': line.vendor_bill_can_open,
            } for line in visible_lines],
        }
