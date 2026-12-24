from odoo import Command, _, api, fields, models
from odoo.exceptions import ValidationError


class ProductUom(models.Model):
    _inherit = 'product.uom'

    product_tmpl_id = fields.Many2one(
        'product.template', related='product_id.product_tmpl_id', store=True, index=True
    )

    sale_price = fields.Float(
        string='Sale Price', digits='Product Price',
        help='Optional custom selling price for this additional barcode. Leave empty or 0 to use the product main selling price.',
    )

    @api.constrains('sale_price')
    def _check_sale_price(self):
        for record in self:
            if record.sale_price < 0:
                raise ValidationError(_('Sale price cannot be negative.'))

    @api.model
    def _load_pos_data_fields(self, config):
        fields_list = super()._load_pos_data_fields(config)
        if 'sale_price' not in fields_list:
            fields_list = [*fields_list, 'sale_price']
        return fields_list

    @api.model
    def _validate_barcodes(self, barcodes, excluded_ids=()):
        barcodes = [barcode for barcode in barcodes if barcode]
        if not barcodes:
            return
        if len(barcodes) != len(set(barcodes)) or self.sudo().with_context(active_test=False).search_count([
            ('barcode', 'in', barcodes), ('id', 'not in', list(excluded_ids)),
        ], limit=1):
            raise ValidationError(_('An additional barcode already uses this barcode.'))
        if self.env['product.product'].sudo().with_context(
            skip_multi_barcode_search=True, active_test=False
        ).search_count([('barcode', 'in', barcodes)], limit=1):
            raise ValidationError(_('A product already uses the barcode'))

    @api.model
    def _normalize_barcode_vals(self, vals):
        vals = dict(vals)
        if isinstance(vals.get('barcode'), str):
            vals['barcode'] = vals['barcode'].strip()
            if not vals['barcode']:
                raise ValidationError(_('A barcode cannot contain only whitespace.'))
        return vals

    def _link_packaging_uoms(self):
        # Barcode editors may not have permission to write product templates.
        # Keep archived units linked so reactivating one restores its availability.
        for record in self.sudo().with_context(active_test=False):
            product = record.product_id
            unit = record.uom_id
            template = product.product_tmpl_id
            if product and unit and unit != product.uom_id and unit not in template.uom_ids:
                template.write({'uom_ids': [Command.link(unit.id)]})

    @api.model_create_multi
    def create(self, vals_list):
        vals_list = [self._normalize_barcode_vals(vals) for vals in vals_list]
        for vals in vals_list:
            if not vals.get('product_id') and vals.get('product_tmpl_id'):
                tmpl = self.env['product.template'].browse(vals['product_tmpl_id'])
                if not tmpl.product_variant_id:
                    raise ValidationError(_('The product template must have a variant to add a barcode.'))
                vals['product_id'] = tmpl.product_variant_id.id
        self._validate_barcodes([vals.get('barcode') for vals in vals_list])
        records = super().create(vals_list)
        records._link_packaging_uoms()
        return records

    def write(self, vals):
        vals = self._normalize_barcode_vals(vals)
        if vals.get('barcode'):
            self._validate_barcodes([vals['barcode']] * len(self), self.ids)
        result = super().write(vals)
        if 'uom_id' in vals or 'product_id' in vals:
            self._link_packaging_uoms()
        return result

    @api.constrains('barcode')
    def _check_barcode_uniqueness(self):
        self._validate_barcodes(self.mapped('barcode'), self.ids)
