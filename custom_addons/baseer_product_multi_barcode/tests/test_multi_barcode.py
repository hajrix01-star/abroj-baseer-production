from odoo import Command
from odoo.exceptions import ValidationError
from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestMultiBarcode(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.unit = cls.env.ref('uom.product_uom_unit')
        cls.carton = cls.env.ref('uom.product_uom_dozen')
        cls.product = cls.env['product.product'].create({
            'name': 'Multi barcode example', 'barcode': 'MB-MAIN-824',
            'uom_id': cls.unit.id, 'available_in_pos': True, 'sale_ok': True,
        })
        cls.piece, cls.pack = cls.env['product.uom'].create([
            {'product_id': cls.product.id, 'uom_id': cls.unit.id, 'barcode': ' MB-PIECE-824 '},
            {'product_id': cls.product.id, 'uom_id': cls.carton.id, 'barcode': 'MB-CARTON-824'},
        ])
        cls.other = cls.env['product.product'].create({'name': 'Other barcode example', 'barcode': 'MB-OTHER-824'})
        cls.no_barcode = cls.env['product.product'].create({'name': 'No barcode example'})

    def test_searches(self):
        self.assertEqual(self.piece.barcode, 'MB-PIECE-824')
        for model, record in ((self.env['product.product'], self.product),
                              (self.env['product.template'], self.product.product_tmpl_id)):
            for barcode in ('MB-MAIN-824', 'MB-PIECE-824', 'MB-CARTON-824'):
                for operator, value in [('=', barcode), ('in', [barcode]),
                                        ('ilike', barcode.lower()), ('like', barcode)]:
                    self.assertIn(record, model.search([('barcode', operator, value)]), (model, operator, value))
                for operator, value in [('!=', barcode), ('not in', [barcode]), ('not ilike', barcode.lower()), ('not like', barcode)]:
                    self.assertNotIn(record, model.search([('barcode', operator, value)]), (model, operator, value))
                self.assertIn(record.id, dict(model.name_search(barcode)))
            self.assertIn(record, model.search([('barcode', '!=', False)]))
            self.assertNotIn(record, model.search([('barcode', '=', False)]))
        self.assertIn(self.no_barcode, self.env['product.product'].search([('barcode', '=', False)]))
        self.assertNotIn(self.no_barcode, self.env['product.product'].search([('barcode', '!=', False)]))

    def test_uniqueness_and_edits(self):
        units = self.env['product.uom']
        for barcode in (self.product.barcode, self.other.barcode, self.piece.barcode):
            with self.assertRaises(ValidationError), self.cr.savepoint():
                units.create({'product_id': self.product.id, 'uom_id': self.unit.id, 'barcode': barcode})
        with self.assertRaises(ValidationError), self.cr.savepoint():
            self.other.barcode = self.piece.barcode
        self.other.active = False
        with self.assertRaises(ValidationError), self.cr.savepoint():
            units.create({'product_id': self.product.id, 'uom_id': self.unit.id, 'barcode': self.other.barcode})
        with self.assertRaises(ValidationError), self.cr.savepoint():
            self.piece.barcode = '   '
        self.piece.barcode = ' MB-PIECE-EDITED '
        self.assertEqual(self.piece.barcode, 'MB-PIECE-EDITED')
        self.product.barcode = 'MB-MAIN-EDITED'
        self.assertEqual(self.product.barcode, 'MB-MAIN-EDITED')

    def test_batch_duplicate_barcodes(self):
        with self.assertRaises(ValidationError), self.cr.savepoint():
            self.env['product.uom'].create([
                {'product_id': self.product.id, 'uom_id': self.unit.id, 'barcode': 'MB-DUPLICATE-824'},
                {'product_id': self.product.id, 'uom_id': self.carton.id, 'barcode': 'MB-DUPLICATE-824'},
            ])
        with self.assertRaises(ValidationError), self.cr.savepoint():
            (self.piece | self.pack).write({'barcode': 'MB-DUPLICATE-824'})

    def test_document_lines_from_extra_barcodes(self):
        partner = self.env['res.partner'].create({'name': 'Barcode test partner'})
        orders = {}
        if 'purchase.order' in self.env:
            orders['purchase.order.line'] = self.env['purchase.order'].create({'partner_id': partner.id})
        if 'sale.order' in self.env:
            orders['sale.order.line'] = self.env['sale.order'].create({'partner_id': partner.id})
        invoice = self.env['account.move'].create({'move_type': 'out_invoice', 'partner_id': partner.id})
        for barcode in (self.piece.barcode, self.pack.barcode):
            matches = self.env['product.product'].name_search(barcode)
            self.assertEqual([product_id for product_id, _name in matches], [self.product.id])
            product_id = matches[0][0]
            for model, order in orders.items():
                line = self.env[model].create({'order_id': order.id, 'product_id': product_id})
                self.assertEqual(line.product_id, self.product)
            line = self.env['account.move.line'].create({
                'move_id': invoice.id, 'product_id': product_id,
            })
            self.assertEqual(line.product_id, self.product)
            move = self.env['stock.move'].create({
                'product_id': product_id, 'product_uom_qty': 1,
                'product_uom': self.unit.id,
                'location_id': self.env.ref('stock.stock_location_stock').id,
                'location_dest_id': self.env.ref('stock.stock_location_customers').id,
            })
            self.assertEqual(move.product_id, self.product)

    def test_template_edit(self):
        self.product.product_tmpl_id.write({'extra_barcode_ids': [Command.create({
            'barcode': 'MB-TEMPLATE-824', 'uom_id': self.unit.id,
        })]})
        self.assertIn('MB-TEMPLATE-824', self.product.product_uom_ids.mapped('barcode'))

    def test_pos_loading(self):
        config = self.env['pos.config'].create({'name': 'Multi barcode POS'})
        self.env['pos.session'].create({'config_id': config.id})
        for barcode in (self.piece.barcode, self.pack.barcode):
            results = self.env['product.template'].load_product_from_pos(
                config.id, [('barcode', '=', barcode)]
            )
            self.assertIn(self.product.id, [row['id'] for row in results['product.product']])
            self.assertIn(self.pack.id, [row['id'] for row in results['product.uom']])
            results = self.env['pos.session'].find_product_by_barcode(barcode, config.id)
            self.assertIn(self.product.id, [row['id'] for row in results['product.product']])
            self.assertIn(self.piece.id, [row['id'] for row in results['product.uom']])

        # This is the domain used by the POS typed search, including both
        # template and variant barcode conditions with scalar ilike values.
        results = self.env['product.template'].load_product_from_pos(config.id, [
            '|', '|', '|',
            ('name', 'ilike', 'piece-824'),
            ('product_variant_ids.name', 'ilike', 'piece-824'),
            '|', ('default_code', 'ilike', 'piece-824'),
            ('product_variant_ids.default_code', 'ilike', 'piece-824'),
            '|', ('barcode', 'ilike', 'piece-824'),
            ('product_variant_ids.barcode', 'ilike', 'piece-824'),
            ('available_in_pos', '=', True), ('sale_ok', '=', True),
        ])
        self.assertIn(self.product.id, [row['id'] for row in results['product.product']])
        self.assertTrue({self.piece.id, self.pack.id} <= {row['id'] for row in results['product.uom']})
