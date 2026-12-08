import json

from odoo import http
from odoo.exceptions import AccessError, UserError
from odoo.http import content_disposition, request


class CashReportDownload(http.Controller):
    @http.route('/baseer/cash_report/export', type='http', auth='user', methods=['POST'],
                csrf=True, readonly=True)
    def download_cash_report(self, filters=None, file_format=None):
        headers = [('Cache-Control', 'private, no-store'), ('X-Content-Type-Options', 'nosniff')]
        try:
            if not isinstance(filters, str) or len(filters) > 4096:
                raise ValueError('Invalid cash report filters')
            options = json.loads(filters)
            data, content_type, filename = request.env['baseer.cash.report.viewer']._export_cash_report(
                options, file_format,
            )
        except (AccessError, UserError, ValueError, TypeError, KeyError):
            return request.make_response('Cash report export unavailable. Check your access and filters.',
                status=400, headers=[*headers, ('Content-Type', 'text/plain; charset=utf-8')])
        return request.make_response(data, headers=[*headers, ('Content-Type', content_type),
            ('Content-Disposition', content_disposition(filename))])
