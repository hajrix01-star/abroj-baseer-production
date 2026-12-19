from datetime import timedelta
from io import BytesIO
from zipfile import ZipFile
from xml.etree import ElementTree

from odoo import fields
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import HttpCase, TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestPriceMonitor(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        cls.vendor_a = cls.env['res.partner'].create({'name': 'Vendor A'})
        cls.vendor_b = cls.env['res.partner'].create({'name': 'Vendor B'})
        cls.product = cls.env['product.product'].create(
            {'name': 'Monitor product', 'type': 'consu'}
        )
        cls.today = fields.Date.today()
        cls.owner = cls.env['res.users'].create(
            {'name': 'Monitor owner', 'login': 'monitor_owner', 'baseer_access_role': 'owner'}
        )
        cls.service = (
            cls.env['baseer.purchase.price.monitor']
            .with_user(cls.owner)
            .with_context(allowed_company_ids=[cls.company.id])
        )
        cls.params = {
            'date_from': (cls.today - timedelta(days=29)).isoformat(),
            'date_to': cls.today.isoformat(),
        }

    def bill(self, vendor, price, days, qty=1, uom=None, taxes=None, product=None):
        product = product or self.product
        move = self.env['account.move'].create(
            {
                'move_type': 'in_invoice',
                'partner_id': vendor.id,
                'invoice_date': self.today - timedelta(days=days),
                'invoice_line_ids': [
                    (
                        0,
                        0,
                        {
                            'product_id': product.id,
                            'quantity': qty,
                            'product_uom_id': (uom or product.uom_id).id,
                            'price_unit': price,
                            'tax_ids': [(6, 0, (taxes or self.env['account.tax']).ids)],
                        },
                    )
                ],
            }
        )
        move.action_post()
        return move

    def multi_bill(self, vendor, days, lines):
        move = self.env['account.move'].create({
            'move_type': 'in_invoice', 'partner_id': vendor.id,
            'invoice_date': self.today - timedelta(days=days),
            'invoice_line_ids': [(0, 0, {
                'product_id': self.product.id, 'quantity': qty,
                'product_uom_id': uom.id, 'price_unit': price,
                'tax_ids': [(5, 0, 0)],
            }) for qty, price, uom in lines],
        })
        move.action_post()
        return move

    def xlsx_cells(self, content, sheet):
        ns = {'x': 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}
        with ZipFile(BytesIO(content)) as archive:
            strings = ElementTree.fromstring(archive.read('xl/sharedStrings.xml'))
            shared = [''.join(node.itertext()) for node in strings.findall('x:si', ns)]
            root = ElementTree.fromstring(archive.read('xl/worksheets/sheet%s.xml' % sheet))
            return {cell.get('r'): (shared[int(value.text)] if cell.get('t') == 's'
                                    else float(value.text))
                    for cell in root.findall('.//x:c', ns)
                    if (value := cell.find('x:v', ns)) is not None}

    def test_bonus_aggregation_and_exports(self):
        unit = self.product.uom_id
        self.bill(self.vendor_a, 30, 4)
        for days, lines in [(3, [(10, 30, unit), (1, 0, unit)]),
                            (1, [(1, 0, unit), (10, 30, unit)])]:
            self.multi_bill(self.vendor_a, days, lines)
        data = self.service.dashboard(self.params)
        row = data['rows'][0]
        self.assertAlmostEqual(row['last'], 300 / 11)
        self.assertAlmostEqual(row['previous'], 300 / 11)
        self.assertFalse(row['decreased'])
        self.assertFalse(data['alerts'])
        self.assertEqual(len(row['history']), 3)
        for entry in row['history'][:2]:
            self.assertEqual(entry['qty'], 11)
            self.assertEqual(entry['purchase_qty'], 11)
            self.assertAlmostEqual(entry['price'], 300 / 11)
            self.assertAlmostEqual(entry['purchase_price'], 300 / 11)
        detail = self.service.detail(self.product.id, self.params)
        self.assertEqual(detail['last'], row['last'])
        item = self.service.export_xlsx(self.params, self.product.id)
        self.assertAlmostEqual(self.xlsx_cells(item, 1)['B4'], row['last'])
        self.assertAlmostEqual(self.xlsx_cells(item, 2)['B2'], row['last'])
        self.assertAlmostEqual(self.xlsx_cells(item, 3)['I2'], row['last'])
        self.assertEqual(self.xlsx_cells(item, 3)['H2'], 11)
        dashboard = self.service.export_xlsx(self.params)
        self.assertAlmostEqual(self.xlsx_cells(dashboard, 1)['E15'], row['last'])

    def test_free_bills_do_not_affect_monitor(self):
        self.bill(self.vendor_a, 10, 4)
        baseline = self.service.dashboard(self.params)
        self.bill(self.vendor_b, 0, 3, qty=3)
        self.assertEqual(self.service.dashboard(self.params), baseline)
        self.bill(self.vendor_a, 10, 2)
        data = self.service.dashboard(self.params)
        row = data['rows'][0]
        for key in ('last', 'previous', 'avg', 'lowest', 'highest_six', 'best_price'):
            self.assertEqual(row[key], 10, key)
        self.assertEqual(len(row['history']), 2)
        self.assertEqual([supplier['name'] for supplier in row['suppliers']], [self.vendor_a.name])
        self.assertFalse(data['alerts'])
        self.assertEqual(data['kpis']['extra'], 0)
        self.assertEqual(data['kpis']['saving'], 0)
        self.bill(self.vendor_a, 20, 1)
        data = self.service.dashboard(self.params)
        self.assertEqual(data['rows'][0]['previous'], 10)
        self.assertEqual(data['rows'][0]['change'], 100)
        self.assertEqual(data['kpis']['extra'], 10)
        self.assertEqual(data['kpis']['saving'], 0)
        self.assertEqual(data['vendors'][0]['change'], 50)

    def test_only_free_bill_and_free_only_period(self):
        self.bill(self.vendor_a, 0, 1, qty=3)
        self.assertFalse(self.service.dashboard(self.params)['rows'])
        self.assertFalse(self.service.detail(self.product.id, self.params))
        self.bill(self.vendor_a, 10, 40)
        self.assertFalse(self.service.dashboard(self.params)['rows'])
        self.assertFalse(self.service.detail(self.product.id, self.params))

    def test_multiple_paid_lines_and_mixed_units(self):
        unit = self.product.uom_id
        dozen = self.env['uom.uom'].create({
            'name': 'Bonus dozen', 'relative_uom_id': unit.id, 'relative_factor': 12,
        })
        self.bill(self.vendor_a, 10, 4, qty=2)
        self.multi_bill(self.vendor_a, 2, [(2, 10, unit), (1, 20, unit)])
        row = self.service.detail(self.product.id, self.params)
        self.assertAlmostEqual(row['last'], 40 / 3)
        self.assertEqual(row['previous'], 10)
        self.assertEqual(row['history'][0]['purchase_qty'], 3)
        self.multi_bill(self.vendor_a, 1, [(1, 120, dozen), (1, 0, unit)])
        entry = self.service.detail(self.product.id, self.params)['history'][0]
        self.assertEqual(entry['qty'], 13)
        self.assertEqual(entry['purchase_qty'], 13)
        self.assertEqual(entry['purchase_uom_id'], unit.id)
        self.assertEqual(entry['uom_factor'], 1)
        self.assertAlmostEqual(entry['purchase_price'], 120 / 13)

    def test_previous_weighted_average_and_extra_cost(self):
        self.bill(self.vendor_a, 10, 3, qty=2)
        self.bill(self.vendor_a, 12, 2, qty=3)
        self.bill(self.vendor_a, 9, 1, qty=4)
        data = self.service.dashboard(self.params)
        row = data['rows'][0]
        self.assertEqual(row['previous'], 12)
        self.assertAlmostEqual(row['avg'], 92 / 9)
        self.assertEqual(data['kpis']['extra'], 6)
        self.assertEqual(data['kpis']['saving'], 12)
        self.assertEqual(row['status'], 'انخفاض')

    def test_thresholds_and_status_tags(self):
        self.bill(self.vendor_a, 100, 5)
        self.bill(self.vendor_a, 106, 4)
        self.assertEqual(self.service.dashboard(self.params)['rows'][0]['status'], 'ارتفاع بسيط')
        self.bill(self.vendor_a, 117, 3)
        self.assertEqual(self.service.dashboard(self.params)['rows'][0]['status'], 'ارتفاع')
        self.bill(self.vendor_a, 150, 2)
        data = self.service.dashboard(self.params)
        self.assertEqual(data['rows'][0]['status'], 'ارتفاع حاد')
        self.assertEqual(data['kpis']['sharp'], 1)
        self.assertEqual(
            self.service.dashboard(dict(self.params, threshold_pct=15))['rows'][0]['status'],
            'ارتفاع بسيط',
        )
        self.bill(self.vendor_a, 130, 1)
        self.assertEqual(
            self.service.dashboard(dict(self.params, threshold_pct=15))['rows'][0]['status'],
            'مستقر',
        )

    def test_best_supplier_latest_and_savings(self):
        self.bill(self.vendor_b, 8, 10)
        self.bill(self.vendor_b, 11, 8)
        self.bill(self.vendor_a, 16, 2)
        row = self.service.dashboard(self.params)['rows'][0]
        self.assertEqual(row['best'], self.vendor_b.name)
        self.assertEqual(row['best_price'], 11)
        self.assertTrue(row['opportunity'])
        self.assertAlmostEqual(row['monthly_saving'], 5)
        self.bill(self.vendor_b, 9, 0)
        self.assertFalse(self.service.dashboard(self.params)['rows'][0]['opportunity'])

    def test_repeated_increase(self):
        for days, price in [(5, 10), (4, 11), (3, 12), (2, 13)]:
            self.bill(self.vendor_a, price, days)
        data = self.service.dashboard(self.params)
        self.assertTrue(data['rows'][0]['repeated'])
        alert = next(alert for alert in data['alerts'] if alert['type'] == 'repeated')
        self.assertIn('10.00 → 13.00', alert['text'])

    def test_analysis_uses_history_and_current_supplier(self):
        self.bill(self.vendor_b, 8, 100)
        self.bill(self.vendor_a, 10, 60)
        jump = self.bill(self.vendor_a, 20, 40)
        self.bill(self.vendor_b, 25, 1)
        row = self.service.dashboard(self.params)['rows'][0]
        self.assertIn('8.00 و25.00', row['analysis'])
        self.assertIn(jump.invoice_date.strftime('%Y-%m'), row['analysis'])
        self.assertIn('100.0٪', row['analysis'])
        self.assertIn(self.vendor_a.name, row['analysis'])
        self.assertIn('الأرخص حالياً هو %s' % self.vendor_a.name, row['analysis'])
        self.assertIn(self.vendor_b.name, row['analysis'])

    def test_item_export_summary_kpis(self):
        self.bill(self.vendor_b, 8, 10)
        self.bill(self.vendor_a, 12, 1)
        row = self.service.detail(self.product.id, self.params)
        content = self.service.export_xlsx(self.params, self.product.id)
        ns = {'x': 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}
        with ZipFile(BytesIO(content)) as archive:
            strings = ElementTree.fromstring(archive.read('xl/sharedStrings.xml'))
            shared = [''.join(node.itertext()) for node in strings.findall('x:si', ns)]
            sheet = ElementTree.fromstring(archive.read('xl/worksheets/sheet1.xml'))
            cells = {}
            for cell in sheet.findall('.//x:c', ns):
                value = cell.find('x:v', ns)
                if value is not None:
                    cells[cell.get('r')] = shared[int(value.text)] if cell.get('t') == 's' else float(value.text)
        for index, key in enumerate(('last', 'previous', 'avg', 'lowest', 'best_price'), 4):
            self.assertAlmostEqual(cells['B%s' % index], row[key])
        self.assertEqual(cells['C4'], self.vendor_a.name)
        self.assertEqual(cells['C8'], self.vendor_b.name)
        self.assertEqual(cells['B11'], row['analysis'])
        self.assertEqual(cells['B12'], row['banner'])

    def test_dashboard_and_item_exports(self):
        self.bill(self.vendor_a, 10, 0)
        for content, expected in [
            (self.service.export_xlsx(self.params), 1),
            (self.service.export_xlsx(self.params, self.product.id), 3),
        ]:
            with ZipFile(BytesIO(content)) as archive:
                self.assertIsNone(archive.testzip())
                self.assertEqual(
                    len(
                        [
                            n
                            for n in archive.namelist()
                            if n.startswith('xl/worksheets/sheet') and n.endswith('.xml')
                        ]
                    ),
                    expected,
                )

    def test_access_and_companies(self):
        other = self.env['res.company'].create({'name': 'Other company'})
        self.owner.write({'company_ids': [(6, 0, [self.company.id])]})
        self.assertEqual(self.service.dashboard(dict(self.params, company_ids=[other.id]))['count'], 0)
        with self.assertRaises(AccessError):
            self.service.with_context(allowed_company_ids=[other.id]).dashboard(self.params)
        user = self.env['res.users'].create(
            {
                'name': 'No role',
                'login': 'monitor_no_role',
                'group_ids': [(6, 0, [self.env.ref('base.group_user').id])],
            }
        )
        with self.assertRaises(AccessError):
            self.service.with_user(user).dashboard(self.params)

    def test_company_isolation(self):
        self.bill(self.vendor_a, 10, 2)
        other = self.env['res.company'].create(
            {'name': 'Isolated company', 'currency_id': self.company.currency_id.id}
        )
        expense = self.env['account.account'].create(
            {
                'name': 'Expenses B',
                'code': '600001',
                'account_type': 'expense',
                'company_ids': [(6, 0, [other.id])],
            }
        )
        payable = self.env['account.account'].create(
            {
                'name': 'Payable B',
                'code': '200001',
                'account_type': 'liability_payable',
                'reconcile': True,
                'company_ids': [(6, 0, [other.id])],
            }
        )
        journal = self.env['account.journal'].create(
            {'name': 'Purchases B', 'code': 'PB', 'type': 'purchase', 'company_id': other.id}
        )
        vendor = self.vendor_b.with_company(other)
        vendor.property_account_payable_id = payable
        move = (
            self.env['account.move']
            .with_company(other)
            .create(
                {
                    'move_type': 'in_invoice',
                    'company_id': other.id,
                    'journal_id': journal.id,
                    'partner_id': vendor.id,
                    'invoice_date': self.today,
                    'invoice_line_ids': [
                        (
                            0,
                            0,
                            {
                                'product_id': self.product.id,
                                'account_id': expense.id,
                                'quantity': 1,
                                'price_unit': 99,
                                'tax_ids': [(5, 0, 0)],
                            },
                        )
                    ],
                }
            )
        )
        move.action_post()
        earlier = move.copy({'invoice_date': self.today - timedelta(days=1)})
        earlier.invoice_line_ids.price_unit = 40
        earlier.action_post()
        isolated_category = self.env['product.category'].create({'name': 'Other company only'})
        other_product = self.env['product.product'].create({'name': 'Other only', 'categ_id': isolated_category.id})
        other_bill = move.copy({'invoice_date': self.today})
        other_bill.invoice_line_ids.product_id = other_product
        other_bill.action_post()
        self.assertNotIn(isolated_category.id, {c['id'] for c in self.service.dashboard(self.params)['categories']})
        row = self.service.dashboard(self.params)['rows'][0]
        self.assertEqual(row['last'], 10)
        self.assertIsNone(row['previous'])
        self.assertEqual(row['avg'], 10)
        self.owner.write({'company_ids': [(4, other.id)]})
        service = self.service.with_context(allowed_company_ids=[self.company.id, other.id])
        data = service.dashboard(dict(self.params, company_ids=[other.id]))
        self.assertEqual([r['company_id'] for r in data['rows']], [self.company.id])
        self.assertEqual(data['rows'][0]['last'], 10)
        self.assertEqual(data['kpis']['increased'], 0)
        self.assertFalse(data['alerts'])
        self.assertFalse(data['vendors'])
        switched = service.with_context(allowed_company_ids=[other.id, self.company.id])
        data = switched.dashboard(dict(self.params, company_ids=[self.company.id]))
        self.assertTrue(all(r['company_id'] == other.id for r in data['rows']))
        self.assertIn(isolated_category.id, {c['id'] for c in data['categories']})
        self.assertEqual(next(r for r in data['rows'] if r['product_id'] == self.product.id)['last'], 99)
        self.assertEqual(data['kpis']['increased'], 1)
        self.assertTrue(data['alerts'])
        self.assertEqual([v['name'] for v in data['vendors']], [self.vendor_b.name])
        self.assertEqual(switched.detail(self.product.id, self.params)['last'], 99)
        self.assertEqual(service.detail(self.product.id, self.params)['last'], 10)

    def test_uom_normalization(self):
        dozen = self.env['uom.uom'].create(
            {
                'name': 'Monitor dozen',
                'relative_uom_id': self.product.uom_id.id,
                'relative_factor': 12,
            }
        )
        self.bill(self.vendor_a, 120, 2, uom=dozen)
        self.bill(self.vendor_b, 10, 0)
        row = self.service.dashboard(self.params)['rows'][0]
        self.assertAlmostEqual(row['last'], 10, places=2)
        self.assertAlmostEqual(row['previous'], 10, places=2)
        self.assertAlmostEqual(row['avg'], 10, places=2)

    def test_tax_included(self):
        included = self.env['account.tax'].create(
            {
                'name': 'Included 15%',
                'type_tax_use': 'purchase',
                'amount_type': 'percent',
                'amount': 15,
                'price_include_override': 'tax_included',
            }
        )
        excluded = self.env['account.tax'].create(
            {
                'name': 'Excluded 15%',
                'type_tax_use': 'purchase',
                'amount_type': 'percent',
                'amount': 15,
                'price_include_override': 'tax_excluded',
            }
        )
        self.bill(self.vendor_a, 10, 2, taxes=excluded)
        self.bill(self.vendor_b, 11.5, 0, taxes=included)
        row = self.service.dashboard(self.params)['rows'][0]
        self.assertAlmostEqual(row['last'], 10, places=2)
        self.assertAlmostEqual(row['previous'], 10, places=2)

    def test_notify_deduplicates_without_email(self):
        self.bill(self.vendor_a, 10, 0)
        before = self.env['mail.mail'].search_count([])
        self.product.product_tmpl_id.message_subscribe(partner_ids=[self.vendor_b.id])
        notifications_before = self.env['mail.notification'].search_count(
            [('notification_type', '=', 'email')]
        )
        note_domain = [
            ('model', '=', 'product.template'),
            ('res_id', '=', self.product.product_tmpl_id.id),
            ('subtype_id', '=', self.env.ref('mail.mt_note').id),
        ]
        notes_before = self.env['mail.message'].search_count(note_domain)
        self.assertEqual(
            self.service.notify_manager(self.product.id, self.params), 'created'
        )
        self.assertEqual(
            self.service.notify_manager(self.product.id, self.params), 'already'
        )
        self.assertEqual(before, self.env['mail.mail'].search_count([]))
        self.assertEqual(
            notifications_before,
            self.env['mail.notification'].search_count([('notification_type', '=', 'email')]),
        )
        self.assertTrue(
            self.env['mail.activity'].search_count(
                [
                    ('res_model', '=', 'product.template'),
                    ('res_id', '=', self.product.product_tmpl_id.id),
                ]
            )
        )
        self.assertEqual(self.env['mail.message'].search_count(note_domain), notes_before + 1)
        note = self.env['mail.message'].search(note_domain, order='id desc', limit=1)
        self.assertFalse(note.partner_ids)
        activities = self.env['mail.activity'].search(
            [
                ('res_model', '=', 'product.template'),
                ('res_id', '=', self.product.product_tmpl_id.id),
            ]
        )
        self.assertIn(self.owner, activities.user_id)

    def test_accountant_can_notify(self):
        self.bill(self.vendor_a, 10, 0)
        accountant = self.env['res.users'].create(
            {
                'name': 'Monitor accountant',
                'login': 'monitor_accountant',
                'baseer_access_role': 'accountant',
            }
        )
        self.assertEqual(
            self.service.with_user(accountant).notify_manager(
                self.product.id, self.params
            ),
            'created',
        )

    def test_cashier_denied(self):
        user = self.env['res.users'].create(
            {
                'name': 'Branch manager',
                'login': 'monitor_cashier',
                'baseer_access_role': 'cashier',
            }
        )
        with self.assertRaises(AccessError):
            self.service.with_user(user).dashboard(self.params)

    def test_alerts_and_analysis(self):
        self.bill(self.vendor_b, 8, 6)
        for days, price in [(5, 10), (4, 11), (3, 12), (2, 20)]:
            self.bill(self.vendor_a, price, days)
        data = self.service.dashboard(self.params)
        self.assertTrue(
            {'sharp', 'savings', 'repeated', 'total'} <= {a['type'] for a in data['alerts']}
        )
        self.assertTrue(all(a['title'] and a['text'] and 'meta' in a for a in data['alerts']))
        self.assertIn(self.vendor_b.name, data['rows'][0]['analysis'])

    def test_filters_and_categories(self):
        parent = self.env['product.category'].create({'name': 'Filter parent'})
        child = self.env['product.category'].create({'name': 'Filter child', 'parent_id': parent.id})
        self.product.write({'categ_id': child.id, 'default_code': 'ABC123'})
        self.bill(self.vendor_a, 10, 2)
        self.bill(self.vendor_a, 20, 1)
        for params in ({'search': 'monitor PRODUCT'}, {'search': 'abc123'}, {'category_id': parent.id}):
            data = self.service.dashboard(dict(self.params, **params))
            self.assertEqual(data['count'], 1)
            self.assertEqual(data['kpis']['increased'], 1)
            self.assertTrue(data['alerts'])
            self.assertTrue(data['vendors'])
        data = self.service.dashboard(dict(self.params, search='missing'))
        self.assertEqual(data['count'], 0)
        self.assertFalse(data['alerts'])
        self.assertFalse(data['vendors'])
        self.assertEqual(data['kpis']['increased'], 0)
        self.assertTrue({parent.id, child.id} <= {c['id'] for c in data['categories']})
        self.assertTrue(self.service.detail(self.product.id, dict(self.params, search='missing')))
        for invalid in ({'search': 1}, {'search': 'x' * 101}, {'category_id': '1'}, {'category_id': True}):
            with self.assertRaises(ValidationError):
                self.service.dashboard(dict(self.params, **invalid))
        with ZipFile(BytesIO(self.service.export_xlsx(dict(self.params, search='missing')))) as archive:
            self.assertNotIn(b'Monitor product', archive.read('xl/sharedStrings.xml'))

    def test_excluded_and_history_metadata(self):
        unit = self.product.uom_id
        dozen = self.env['uom.uom'].create({'name': 'Monitor dozen 12', 'relative_uom_id': unit.id, 'relative_factor': 12})
        six = self.env['uom.uom'].create({'name': 'Monitor pack 6', 'relative_uom_id': unit.id, 'relative_factor': 6})
        crate = self.env['uom.uom'].create({'name': 'Monitor crate'})
        self.bill(self.vendor_a, 120, 4, uom=dozen)
        self.bill(self.vendor_a, 60, 3, uom=six)
        move = self.bill(self.vendor_b, 10, 2)
        self.bill(self.vendor_b, 100, 1, uom=crate)
        missing = self.bill(self.vendor_b, 100, 0)
        self.env.cr.execute('UPDATE account_move_line SET product_uom_id = NULL WHERE id = %s', [missing.invoice_line_ids.id])
        missing.invoice_line_ids.invalidate_recordset(['product_uom_id'])
        data = self.service.dashboard(self.params)
        row = data['rows'][0]
        self.assertEqual(data['excluded']['count'], 2)
        self.assertEqual(row['excluded_lines'], 2)
        self.assertEqual(row['last'], 10)
        self.assertEqual(row['previous'], 10)
        self.assertEqual(row['avg'], 10)
        self.assertTrue(row['mixed_uom'])
        self.assertEqual(row['history'][0]['move_id'], move.id)
        self.assertEqual(self.env['account.move'].browse(row['history'][0]['move_id']).name, row['history'][0]['ref'])
        self.assertEqual(row['history'][-1]['purchase_price'], 120)
        self.assertEqual(row['history'][-1]['uom_factor'], 12)
        self.assertTrue(any('بدون وحدة' in x['reason'] for x in row['excluded']))
        with ZipFile(BytesIO(self.service.export_xlsx(self.params, self.product.id))) as archive:
            self.assertIn('مستبعد', archive.read('xl/workbook.xml').decode())
            self.assertIn('وحدة الشراء', archive.read('xl/sharedStrings.xml').decode())

    def test_only_unconvertible_products(self):
        crate = self.env['uom.uom'].create({'name': 'Standalone monitor crate'})
        kg = self.env.ref('uom.product_uom_kgm')
        self.bill(self.vendor_a, 8, 2, uom=crate)
        self.bill(self.vendor_a, 8, 1, uom=kg)
        data = self.service.dashboard(self.params)
        self.assertEqual(data['count'], 0)
        self.assertEqual(data['excluded'], {'count': 2, 'products': 1})
        self.assertEqual(data['kpis']['increased'], 0)
        self.assertFalse(data['alerts'])
        self.assertFalse(self.service.detail(self.product.id, self.params))

    def test_only_goods_enter_monitoring(self):
        self.bill(self.vendor_a, 100, 3)
        self.bill(self.vendor_a, 150, 1)
        baseline = self.service.dashboard(self.params)
        goods = next(row for row in baseline['rows'] if row['product_id'] == self.product.id)
        self.assertTrue(goods['increased'])
        self.assertEqual(goods['status'], 'ارتفاع حاد')
        self.assertTrue(any(alert.get('product_id') == self.product.id for alert in baseline['alerts']))

        category = self.env['product.category'].create({'name': 'Service only category'})
        vendor = self.env['res.partner'].create({'name': 'Service only vendor'})
        service_product = self.env['product.product'].create({
            'name': 'Excluded service product', 'type': 'service', 'categ_id': category.id,
        })
        self.bill(vendor, 100, 3, product=service_product)
        self.bill(vendor, 150, 1, product=service_product)
        crate = self.env['uom.uom'].create({'name': 'Service incompatible unit'})
        self.bill(vendor, 150, 0, uom=crate, product=service_product)
        data = self.service.dashboard(self.params)
        for key in ('rows', 'kpis', 'alerts', 'vendors', 'excluded', 'categories', 'count'):
            self.assertEqual(data[key], baseline[key], key)
        self.assertNotIn(category.id, {entry['id'] for entry in data['categories']})
        self.assertFalse(self.service.detail(service_product.id, self.params))
        activity_count = self.env['mail.activity'].sudo().search_count([])
        with self.assertRaises(ValidationError):
            self.service.notify_manager(service_product.id, self.params)
        self.assertEqual(activity_count, self.env['mail.activity'].sudo().search_count([]))
        for product_id in (None, service_product.id):
            with ZipFile(BytesIO(self.service.export_xlsx(self.params, product_id))) as archive:
                self.assertNotIn(service_product.name, archive.read('xl/sharedStrings.xml').decode())
        with ZipFile(BytesIO(self.service.export_xlsx(self.params))) as archive:
            self.assertIn(self.product.name, archive.read('xl/sharedStrings.xml').decode())

    def test_historical_products_excluded_in_all_languages(self):
        category = self.env['product.category'].create({'name': 'Historical only category'})
        historical_vendor = self.env['res.partner'].create({'name': 'Historical only vendor'})
        products = self.env['product.product']
        for name in ('تاريخي المعلم - دجاج (ضريبة 15%)', 'Historical Doha Consumer - item',
                     '  تاريخي spaced', 'تاريخى variant'):
            products |= self.env['product.product'].create({
                'name': name, 'type': 'consu', 'categ_id': category.id,
            })
        doha = products[1]
        # Set the exact stored translations, independent of installed languages.
        doha.product_tmpl_id.flush_recordset(['name'])
        self.env.cr.execute(
            "UPDATE product_template SET name = name || %s::jsonb WHERE id = %s",
            ['{"ar_001": "تاريخي دوحة المستهلك - صنف"}', doha.product_tmpl_id.id],
        )
        doha.product_tmpl_id.invalidate_recordset(['name'])
        real_products = self.env['product.product']
        for name in ('دفتر تاريخي قديم', 'تاريخ فقط'):
            real_products |= self.env['product.product'].create({'name': name, 'type': 'consu'})
        for product in real_products:
            self.bill(self.vendor_a, 10, 2, product=product)
            self.bill(self.vendor_a, 20, 1, product=product)
        baseline = self.service.dashboard(self.params)
        crate = self.env['uom.uom'].create({'name': 'Historical incompatible unit'})
        for product in products:
            self.bill(historical_vendor, 10, 3, product=product)
            self.bill(historical_vendor, 100, 1, product=product)
            self.bill(historical_vendor, 100, 0, uom=crate, product=product)
        data = self.service.dashboard(self.params)
        for key in ('rows', 'kpis', 'alerts', 'vendors', 'excluded', 'categories', 'count'):
            self.assertEqual(data[key], baseline[key], key)
        self.assertEqual({row['product_id'] for row in data['rows']}, set(real_products.ids))
        self.assertNotIn(category.id, {entry['id'] for entry in data['categories']})
        self.assertEqual(data['excluded']['count'], 0)
        for product in products:
            self.assertFalse(self.service.detail(product.id, self.params))
            with self.assertRaises(ValidationError):
                self.service.notify_manager(product.id, self.params)
            with ZipFile(BytesIO(self.service.export_xlsx(self.params, product.id))) as archive:
                self.assertIsNone(archive.testzip())
                self.assertNotIn(product.name, archive.read('xl/sharedStrings.xml').decode())
        with ZipFile(BytesIO(self.service.export_xlsx(self.params))) as archive:
            strings = archive.read('xl/sharedStrings.xml').decode()
            for product in products:
                self.assertNotIn(product.name, strings)
            for product in real_products:
                self.assertIn(product.name, strings)

    def test_template_forbidden_conversions(self):
        from pathlib import Path
        xml = (Path(__file__).resolve().parents[1] / 'static/src/monitor.xml').read_text()
        self.assertNotIn('String(', xml)
        self.assertNotIn('Number(', xml)

    def test_assets_compile(self):
        bundle = self.env['ir.qweb']._get_asset_bundle('web.assets_backend')
        self.assertTrue(bundle.js())
        self.assertTrue(bundle.css())
        self.assertIn('baseer_purchase_price_monitor.Monitor', bundle.generate_xml_bundle())


@tagged('post_install', '-at_install')
class TestPriceMonitorHttp(HttpCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.owner = cls.env['res.users'].create(
            {
                'name': 'HTTP owner',
                'login': 'monitor_http_owner',
                'password': 'monitor_http_test',
                'baseer_access_role': 'owner',
            }
        )
        cls.product = cls.env['product.product'].create({'name': 'HTTP product', 'type': 'consu'})
        vendor = cls.env['res.partner'].create({'name': 'HTTP vendor'})
        move = cls.env['account.move'].create(
            {
                'move_type': 'in_invoice',
                'partner_id': vendor.id,
                'invoice_date': fields.Date.today(),
                'invoice_line_ids': [
                    (
                        0,
                        0,
                        {
                            'product_id': cls.product.id,
                            'quantity': 1,
                            'price_unit': 10,
                            'tax_ids': [(5, 0, 0)],
                        },
                    )
                ],
            }
        )
        move.action_post()
        cls.service_product = cls.env['product.product'].create({
            'name': 'HTTP excluded service', 'type': 'service',
        })
        service_move = cls.env['account.move'].create({
            'move_type': 'in_invoice', 'partner_id': vendor.id, 'invoice_date': fields.Date.today(),
            'invoice_line_ids': [(0, 0, {'product_id': cls.service_product.id,
                'quantity': 1, 'price_unit': 100, 'tax_ids': [(5, 0, 0)]})],
        })
        service_move.action_post()
        cls.other = cls.env['res.company'].create({'name': 'HTTP company B'})
        cls.forbidden = cls.env['res.company'].create({'name': 'HTTP forbidden company'})
        cls.owner.write({'company_ids': [(6, 0, [cls.env.company.id, cls.other.id])]})
        expense = cls.env['account.account'].create({
            'name': 'HTTP expense B', 'code': '600099', 'account_type': 'expense',
            'company_ids': [(6, 0, [cls.other.id])],
        })
        payable = cls.env['account.account'].create({
            'name': 'HTTP payable B', 'code': '200099', 'account_type': 'liability_payable',
            'reconcile': True, 'company_ids': [(6, 0, [cls.other.id])],
        })
        journal = cls.env['account.journal'].create({
            'name': 'HTTP purchases B', 'code': 'HB', 'type': 'purchase', 'company_id': cls.other.id,
        })
        vendor.with_company(cls.other).property_account_payable_id = payable
        product_b = cls.env['product.product'].create({'name': 'HTTP product B', 'type': 'consu'})
        move_b = cls.env['account.move'].with_company(cls.other).create({
            'move_type': 'in_invoice', 'company_id': cls.other.id, 'journal_id': journal.id,
            'partner_id': vendor.id, 'invoice_date': fields.Date.today(),
            'invoice_line_ids': [(0, 0, {'product_id': product_b.id, 'account_id': expense.id,
                'quantity': 1, 'price_unit': 99, 'tax_ids': [(5, 0, 0)]})],
        })
        move_b.action_post()

    def test_export_routes(self):
        import json
        from urllib.parse import urlencode

        self.authenticate('monitor_http_owner', 'monitor_http_test')
        path = '/baseer_purchase_price_monitor/export?'
        params = {'company_ids': [self.env.company.id]}
        for extra in ({}, {'product_id': self.product.id}, {'product_id': self.service_product.id}):
            response = self.url_open(path + urlencode(dict(extra, params=json.dumps(params))))
            self.assertEqual(response.status_code, 200)
            self.assertIn('application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
                          response.headers['Content-Type'])
            self.assertNotIn('HTTP excluded service', response.headers['Content-Disposition'])
            with ZipFile(BytesIO(response.content)) as archive:
                self.assertNotIn('HTTP excluded service', archive.read('xl/sharedStrings.xml').decode())
        for separator in ('-', ','):
            self.opener.cookies.set('cids', f'{self.other.id}{separator}{self.env.company.id}')
            response = self.url_open(path + urlencode({'params': json.dumps(params)}))
            self.assertEqual(response.status_code, 200)
            with ZipFile(BytesIO(response.content)) as archive:
                strings = archive.read('xl/sharedStrings.xml').decode()
                self.assertIn('HTTP product B', strings)
                self.assertNotIn('HTTP product</t>', strings)
                self.assertNotIn('الشركة</t>', strings)
        self.opener.cookies.set('cids', str(self.forbidden.id))
        response = self.url_open(path)
        self.assertNotEqual(response.status_code, 200)
