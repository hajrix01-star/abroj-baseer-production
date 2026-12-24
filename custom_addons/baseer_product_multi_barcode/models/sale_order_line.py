from odoo import fields, models


class SaleOrderLine(models.Model):
    _inherit = 'sale.order.line'

    def _get_barcode_uom_sale_price(self):
        """Find an unambiguous barcode price for the line's unit of measure.

        Sale order lines do not persist the scanned barcode string; they store
        only product_id and product_uom_id. An explicit scan context can
        identify a barcode, including one for the product's base unit.
        """
        self.ensure_one()
        if not self.product_id or not self.product_uom_id or self.pricelist_item_id:
            return False
        company = self.company_id or self.order_id.company_id or self.env.company
        barcodes = self.product_id.product_uom_ids.filtered(
            lambda rec: rec.sale_price > 0 and (not rec.company_id or rec.company_id == company)
        )
        scanned = self.env.context.get('multi_barcode_scanned')
        if scanned:
            barcodes = barcodes.filtered(
                lambda rec: rec.barcode == scanned.strip() and rec.uom_id == self.product_uom_id
            )
        else:
            if self.product_uom_id == self.product_id.uom_id:
                return False
            barcodes = barcodes.filtered(lambda rec: rec.uom_id == self.product_uom_id)
            company_barcodes = barcodes.filtered(lambda rec: rec.company_id == company)
            barcodes = company_barcodes or barcodes.filtered(lambda rec: not rec.company_id)
        src_currency = self.product_id.currency_id or company.currency_id
        prices = {src_currency.round(rec.sale_price) for rec in barcodes}
        if len(prices) != 1:
            return False
        price = prices.pop()
        if src_currency != self.currency_id:
            price = src_currency._convert(
                price, self.currency_id, company,
                self._get_order_date() or fields.Date.context_today(self), round=False,
            )
        return price

    def _get_pricelist_price(self):
        custom_price = self._get_barcode_uom_sale_price()
        if custom_price is not False:
            return custom_price
        return super()._get_pricelist_price()
