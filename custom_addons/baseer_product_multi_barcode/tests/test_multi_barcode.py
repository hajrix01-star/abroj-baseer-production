import importlib.util
from pathlib import Path

from odoo import Command
from odoo.exceptions import ValidationError
from odoo.tests import Form, TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestMultiBarcode(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.unit = cls.env.ref('uom.product_uom_unit')
        cls.carton = cls.env['uom.uom'].create({
            'name': 'Test carton of 12', 'relative_uom_id': cls.unit.id,
            'relative_factor': 12,
        })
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

    def test_packaging_links_and_sale_line(self):
        template = self.product.product_tmpl_id
        self.assertIn(self.carton, template.uom_ids)
        self.assertNotIn(self.unit, template.uom_ids)
        self.assertIn(self.carton, self._sale_line(self.carton).allowed_uom_ids)
        self.env['product.uom'].create({
            'product_id': self.product.id, 'uom_id': self.carton.id,
            'barcode': 'MB-SAME-PACK-824',
        })
        self.assertEqual(template.uom_ids.ids.count(self.carton.id), 1)
        self.pack.unlink()
        self.assertIn(self.carton, template.uom_ids)

    def test_write_packaging_and_product(self):
        template = self.product.product_tmpl_id
        template.write({'uom_ids': [Command.unlink(self.carton.id)]})
        self.piece.write({'uom_id': self.carton.id})
        self.assertIn(self.carton, template.uom_ids)
        self.piece.write({'product_id': self.other.id})
        self.assertIn(self.carton, self.other.product_tmpl_id.uom_ids)

    def test_archived_packaging_unit(self):
        self.carton.active = False
        template = self.product.product_tmpl_id
        template.with_context(active_test=False).write({'uom_ids': [Command.unlink(self.carton.id)]})
        self.pack._link_packaging_uoms()
        self.assertIn(self.carton, template.with_context(active_test=False).uom_ids)
        self.assertNotIn(self.carton, template.uom_ids)
        self.assertNotIn(self.carton, self._sale_line(self.unit).allowed_uom_ids)
        self.carton.active = True
        self.assertIn(self.carton, template.uom_ids)
        # Archive and reactivate are separate user requests, each with a fresh
        # ORM cache. The delegated variant field can cache the filtered value
        # when both actions are simulated in the same transaction.
        self.env.invalidate_all()
        self.assertIn(self.carton, self._sale_line(self.unit).allowed_uom_ids)

    def test_backfill_archived_product(self):
        template = self.product.product_tmpl_id
        template.write({'uom_ids': [Command.unlink(self.carton.id)]})
        self.product.active = False
        path = Path(__file__).resolve().parents[1] / 'migrations/19.0.1.0.4/post-migrate.py'
        spec = importlib.util.spec_from_file_location('barcode_post_migrate', path)
        migration = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(migration)
        migration.migrate(self.cr, '19.0.1.0.3')
        self.assertIn(self.carton, template.uom_ids)
        self.assertNotIn(self.unit, template.uom_ids)

    def test_template_form_packaging(self):
        template = self.other.product_tmpl_id
        with Form(template) as form:
            with form.extra_barcode_ids.new() as barcode:
                barcode.barcode = 'MB-FORM-PACK-824'
                barcode.uom_id = self.carton
        self.assertIn(self.carton, template.uom_ids)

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

    def test_sale_price_field_and_pos_loading(self):
        self.assertEqual(self.pack.sale_price, 0.0)
        self.pack.sale_price = 22.0
        self.assertEqual(self.pack.sale_price, 22.0)
        with self.assertRaises(ValidationError), self.cr.savepoint():
            self.pack.sale_price = -1
        with self.assertRaises(ValidationError), self.cr.savepoint():
            self.env['product.uom'].create({
                'product_id': self.product.id, 'uom_id': self.unit.id,
                'barcode': 'MB-NEGATIVE-824', 'sale_price': -1,
            })
        config = self.env['pos.config'].create({'name': 'Barcode price POS'})
        self.assertIn('sale_price', self.env['product.uom']._load_pos_data_fields(config))

    def _sale_line(self, uom, context=None):
        partner = self.env['res.partner'].create({'name': 'Barcode sale customer'})
        order = self.env['sale.order'].create({'partner_id': partner.id})
        line = self.env['sale.order.line'].with_context(**(context or {})).create({
            'order_id': order.id, 'product_id': self.product.id,
            'product_uom_id': uom.id, 'product_uom_qty': 1,
        })
        return line

    def test_sale_price_uom_and_ambiguity(self):
        self.product.list_price = 2
        self.pack.sale_price = 22
        line = self._sale_line(self.carton)
        self.assertEqual(line.price_unit, 22)
        self.pack.sale_price = 0
        self.assertAlmostEqual(line._get_pricelist_price(), 24)
        self.pack.sale_price = 22
        self.env['product.uom'].create({
            'product_id': self.product.id, 'uom_id': self.carton.id,
            'barcode': 'MB-OTHER-CARTON-824', 'sale_price': 23,
            'company_id': self.pack.company_id.id,
        })
        self.assertAlmostEqual(line._get_pricelist_price(), 24)
        self.assertEqual(line.with_context(multi_barcode_scanned=' MB-CARTON-824 ')._get_pricelist_price(), 22)

    def test_sale_price_base_uom_requires_scan(self):
        self.product.list_price = 2
        self.piece.sale_price = 3
        line = self._sale_line(self.unit)
        self.assertEqual(line.price_unit, 2)
        self.assertEqual(line.with_context(multi_barcode_scanned=' MB-PIECE-824 ')._get_pricelist_price(), 3)

    def test_sale_price_does_not_change_stock_or_cost(self):
        if 'move_ids' not in self.env['sale.order.line']._fields:
            self.skipTest('sale_stock is not installed')
        self.product.write({'is_storable': True, 'list_price': 2, 'standard_price': 5})
        self.pack.sale_price = 22
        line = self._sale_line(self.carton)
        line.order_id.action_confirm()
        moves = line.move_ids.filtered(lambda move: move.state != 'cancel')
        self.assertTrue(moves)
        quantity = sum(move.product_uom._compute_quantity(move.product_uom_qty, self.unit) for move in moves)
        self.assertAlmostEqual(quantity, 12)
        self.assertEqual(self.product.standard_price, 5)
        self.assertEqual(line.price_unit, 22)

    def test_pos_refund_preserves_discounted_barcode_total(self):
        config = self.env['pos.config'].create({'name': 'Barcode refund POS'})
        session = self.env['pos.session'].create({'config_id': config.id})
        discount = (1 - 22 / (2 * 12)) * 100
        order = self.env['pos.order'].create({
            'session_id': session.id, 'company_id': self.env.company.id,
            'lines': [Command.create({
                'product_id': self.product.id, 'price_unit': 2, 'discount': discount,
                'qty': 12, 'tax_ids': [Command.clear()],
                'price_subtotal': 22, 'price_subtotal_incl': 22,
            })],
            'amount_paid': 22, 'amount_total': 22, 'amount_tax': 0, 'amount_return': 0,
            'last_order_preparation_change': '{}',
        })
        refund = self.env['pos.order'].browse(order.refund()['res_id'])
        self.assertEqual(refund.lines.qty, -12)
        self.assertAlmostEqual(refund.lines.discount, discount)
        # Odoo stores a positive line subtotal on a refund order; its order total is signed.
        self.assertEqual(refund.amount_total, -22)
