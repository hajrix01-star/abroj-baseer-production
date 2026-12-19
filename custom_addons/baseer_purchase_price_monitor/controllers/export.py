import json
import re

from odoo.exceptions import AccessError
from odoo import fields, http
from odoo.http import request, content_disposition

from ..models.monitor import GOODS_TYPE


class PriceMonitorExport(http.Controller):
    @http.route('/baseer_purchase_price_monitor/export', type='http', auth='user', methods=['GET'])
    def export(self, params='{}', product_id=None, **kwargs):
        data = json.loads(params)
        cids = request.httprequest.cookies.get('cids')
        service = request.env['baseer.purchase.price.monitor']
        if cids:
            try:
                ids = [int(cid) for cid in re.split('[-,]', cids)]
            except ValueError:
                raise AccessError('الشركات المطلوبة غير متاحة')
            if not ids or not set(ids) <= set(request.env.user.company_ids.ids):
                raise AccessError('الشركات المطلوبة غير متاحة')
            service = service.with_context(allowed_company_ids=ids)
        # Do not accept a legacy company_id to override the active company.
        if kwargs.get('company_id') and int(kwargs['company_id']) != service.env.company.id:
            raise AccessError('الشركات المطلوبة غير متاحة')
        product_id = int(product_id) if product_id else None
        content = service.export_xlsx(data, product_id)
        product = request.env['product.product'].browse(product_id).exists() if product_id else False
        label = product.display_name if product and product.type == GOODS_TYPE else 'dashboard'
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
