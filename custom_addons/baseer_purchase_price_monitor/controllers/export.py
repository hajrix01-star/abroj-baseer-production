import json
from odoo import fields, http
from odoo.http import request, content_disposition


class PriceMonitorExport(http.Controller):
    @http.route('/baseer_purchase_price_monitor/export', type='http', auth='user', methods=['GET'])
    def export(self, params='{}', company_id=None, product_id=None, **kwargs):
        data = json.loads(params)
        company_id = int(company_id) if company_id else None
        product_id = int(product_id) if product_id else None
        content = request.env['baseer.purchase.price.monitor'].export_xlsx(
            data, company_id, product_id
        )
        label = (
            request.env['product.product'].browse(product_id).display_name
            if product_id
            else 'dashboard'
        )
        label = label.replace('/', '-').replace('\\', '-')
        return request.make_response(
            content,
            headers=[
                (
                    'Content-Type',
                    'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
                ),
                (
                    'Content-Disposition',
                    content_disposition(
                        'purchase-price-monitor-%s-%s.xlsx' % (label, fields.Date.today())
                    ),
                ),
            ],
        )
