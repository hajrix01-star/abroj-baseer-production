from odoo import api, models
from odoo.fields import Domain


class ProductProduct(models.Model):
    _inherit = 'product.product'

    @api.model
    def _map_multi_barcode_condition(self, condition):
        if condition.field_expr != 'barcode':
            return condition
        value, operator = condition.value, condition.operator
        if value in (False, None) or (
            operator in ('in', 'not in')
            and (not value or any(v in (False, None) for v in value))
        ):
            return condition
        if operator in ('=', 'in', 'ilike', '=ilike', 'like', '=like'):
            return condition | Domain('product_uom_ids.barcode', operator, value)
        positive = {'!=': '=', 'not in': 'in', 'not ilike': 'ilike', 'not like': 'like'}
        if operator in positive:
            return condition & ~Domain('product_uom_ids.barcode', positive[operator], value)
        return condition

    @api.model
    def _search(self, domain, *args, **kwargs):
        if not self.env.context.get('skip_multi_barcode_search'):
            domain = Domain(domain).map_conditions(self._map_multi_barcode_condition)
        return super()._search(domain, *args, **kwargs)

    def _check_duplicated_product_barcodes(self, barcodes_within_company, company_id):
        return super(ProductProduct, self.with_context(
            skip_multi_barcode_search=True, active_test=False
        ))._check_duplicated_product_barcodes(barcodes_within_company, company_id)
