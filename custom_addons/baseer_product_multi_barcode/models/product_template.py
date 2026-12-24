from odoo import api, fields, models
from odoo.fields import Domain


class ProductTemplate(models.Model):
    _inherit = 'product.template'

    extra_barcode_ids = fields.One2many(
        'product.uom', 'product_tmpl_id', string='Additional Barcodes'
    )

    @api.model
    def _search(self, domain, *args, **kwargs):
        if not self.env.context.get('skip_multi_barcode_search'):
            def map_variant_barcode(condition):
                if condition.field_expr != 'product_variant_ids.barcode':
                    return condition
                value = condition.value
                if value in (False, None) or (condition.operator in ('in', 'not in') and (
                    not value or any(v in (False, None) for v in value)
                )):
                    return condition
                # Negative conditions must exclude a match on any variant.
                negative = {'!=': '=', 'not in': 'in', 'not ilike': 'ilike', 'not like': 'like'}
                operator = negative.get(condition.operator, condition.operator)
                query = self.env['product.product'].with_context(active_test=False)._search(
                    [('barcode', operator, value)]
                )
                match = Domain('product_variant_ids', 'in', query)
                return ~match if condition.operator in negative else match
            domain = Domain(domain).map_conditions(map_variant_barcode)
        return super()._search(domain, *args, **kwargs)

    @api.model
    def load_product_from_pos(self, config_id, domain, offset=0, limit=0):
        # Core's packaging loader flattens barcode condition values as sequences.
        def normalize(condition):
            if 'barcode' in condition.field_expr and condition.operator == '=' and isinstance(condition.value, str):
                return Domain(condition.field_expr, 'in', [condition.value])
            return condition
        return super().load_product_from_pos(config_id, Domain(domain).map_conditions(normalize), offset, limit)
