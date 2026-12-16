from datetime import date

from odoo import Command
from odoo.exceptions import AccessError
from odoo.tests.common import TransactionCase, tagged

from .receipt_fixture import receipt_uploads


@tagged('post_install', '-at_install')
class TestEndDaySupplierSearch(TransactionCase):
    """The add-line supplier picker must list real suppliers and survive Arabic spelling."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        cls.company.baseer_eod_auto_vendor_bill = False
        cls.other = cls.env['res.company'].create({'name': 'Other supplier-search company'})
        cls.hidden = cls.env['res.company'].create({'name': 'Hidden supplier-search company'})
        cls.cashier, cls.accountant, cls.outsider = cls.env['res.users'].create([
            {
                'name': f'Supplier search {role}',
                'login': f'eod-supplier-search-{role}',
                'company_id': cls.company.id,
                'company_ids': [Command.set(companies.ids)],
                'group_ids': [Command.set([cls.env.ref(group).id for group in groups])],
            }
            for role, companies, groups in (
                ('cashier', cls.company | cls.other, ('base.group_user', 'point_of_sale.group_pos_user')),
                ('accountant', cls.company | cls.other, ('base.group_user', 'account.group_account_invoice')),
                ('outsider', cls.company, ('base.group_user',)),
            )
        ])
        cls.journal = cls.env['account.journal'].search([
            ('company_id', '=', cls.company.id), ('type', '=', 'purchase'),
        ], limit=1) or cls.env['account.journal'].create({
            'name': 'Supplier search purchases', 'code': 'ESUP', 'type': 'purchase',
            'company_id': cls.company.id,
        })
        partners = cls.env['res.partner']
        cls.energy = partners.create({
            'name': 'الشركة السعودية للطاقة | Saudi Energy',
            'company_id': cls.company.id, 'supplier_rank': 1,
            'vat': '310998877665544', 'ref': 'EOD-REF-8841',
        })
        cls.legend = partners.create({
            'name': 'أسطورة الأواني التجارية', 'company_id': cls.company.id, 'supplier_rank': 1,
        })
        cls.supply = partners.create({
            'name': 'إمداد الغذاء', 'company_id': cls.company.id, 'supplier_rank': 1,
        })
        cls.horizons = partners.create({
            'name': 'آفاق التموين', 'company_id': cls.company.id, 'supplier_rank': 1,
        })
        cls.hospital = partners.create({
            'name': 'مستشفي النور الخاص', 'company_id': cls.company.id, 'supplier_rank': 1,
        })
        cls.foundation = partners.create({
            'name': 'مؤسسة الهدى', 'company_id': cls.company.id, 'supplier_rank': 1,
        })
        cls.spaced = partners.create({
            'name': 'شر كة شو لاف للبلاستيك', 'company_id': cls.company.id, 'supplier_rank': 1,
        })
        cls.recent, cls.frequent, cls.occasional, cls.unused = partners.create([
            {'name': f'EODORD {name}', 'company_id': cls.company.id, 'supplier_rank': 1}
            for name in ('حديث', 'متكرر', 'قليل', 'بلا')
        ])
        cls.billed_only = partners.create({
            'name': 'EOD-BILL-ONLY مورد بلا تصنيف', 'company_id': cls.company.id, 'supplier_rank': 0,
        })
        cls.cancelled = partners.create({
            'name': 'EOD-CANCEL مورد ملغى', 'company_id': cls.company.id, 'supplier_rank': 0,
        })
        cls.line_only = partners.create({
            'name': 'EOD-LINE مورد البند', 'company_id': cls.company.id, 'supplier_rank': 0,
        })
        cls.customer = partners.create({
            'name': 'AAA Abraj Agent', 'company_id': cls.company.id, 'supplier_rank': 0,
        })
        cls.inactive = partners.create({
            'name': 'EOD-DEAD مورد متوقف', 'company_id': cls.company.id,
            'supplier_rank': 1, 'active': False,
        })
        cls.shared = partners.create({
            'name': 'EOD-SHARED مورد مشترك', 'company_id': False, 'supplier_rank': 1,
        })
        cls.foreign = partners.create({
            'name': 'EOD-FOREIGN مورد خارجي', 'company_id': cls.other.id, 'supplier_rank': 1,
        })
        cls._bill(cls.recent, date(2026, 12, 2))
        for _index in range(3):
            cls._bill(cls.frequent, date(2026, 3, 2))
        cls._bill(cls.occasional, date(2026, 3, 2))
        cls._bill(cls.billed_only, date(2026, 11, 1))
        cancelled = cls._bill(cls.cancelled, date(2026, 11, 2))
        cancelled.button_cancel()
        (cls.billed_only | cls.cancelled | cls.line_only).write({'supplier_rank': 0})
        item = cls.env['baseer.end.day.item'].create({'name': 'Supplier search item'})
        report = cls.env['baseer.end.day.report'].create({'business_date': date(2026, 12, 15)})
        cls.env['baseer.end.day.line'].create({
            'report_id': report.id, 'type': 'cash', 'item_id': item.id,
            'supplier_id': cls.line_only.id, 'amount': 4,
            'receipt_uploads': receipt_uploads(),
        })

    @classmethod
    def _bill(cls, partner, day):
        return cls.env['account.move'].with_company(cls.company).create({
            'move_type': 'in_invoice', 'partner_id': partner.id, 'journal_id': cls.journal.id,
            'invoice_date': day, 'date': day,
        })

    def _search(self, query='', user=None, company=None, **kwargs):
        user = user or self.cashier
        if company is None:
            company = self.company
        # A non-record (a bad id, a string) is the argument under test. The
        # context still needs a real company the caller can open.
        company_id = company.id if hasattr(company, 'id') else company
        context_company_id = company.id if hasattr(company, 'id') else self.company.id
        reports = self.env['baseer.end.day.report'].with_user(user).with_context(
            allowed_company_ids=[context_company_id],
        )
        return reports.search_suppliers(company_id, query, **kwargs)

    def _collect(self, query='', user=None, company=None):
        found = []
        offset = 0
        total = None
        while True:
            page = self._search(query, user=user, company=company, limit=2, offset=offset)
            self.assertEqual(sorted(page), ['records', 'total'])
            if total is None:
                total = page['total']
            else:
                self.assertEqual(page['total'], total)
            ids = [record['id'] for record in page['records']]
            self.assertTrue(all(record['name'] for record in page['records']))
            found.extend(ids)
            if not page['records'] or len(found) >= total:
                break
            offset += len(page['records'])
            self.assertLess(offset, 400)
        self.assertEqual(len(found), total)
        self.assertEqual(len(found), len(set(found)))
        return found

    def test_open_list_is_suppliers_and_reaches_every_match(self):
        ids = self._collect('')
        partners = self.env['res.partner'].browse(ids)
        self.assertTrue(partners)
        self.assertNotIn(self.customer, partners)
        self.assertNotIn(self.inactive, partners)
        self.assertNotIn(self.cancelled, partners)
        self.assertNotIn(self.foreign, partners)
        self.assertIn(self.energy, partners)
        self.assertIn(self.billed_only, partners)
        self.assertIn(self.line_only, partners)
        self.assertIn(self.shared, partners)
        self.assertEqual(self.billed_only.supplier_rank, 0)
        self.assertEqual(self.line_only.supplier_rank, 0)
        for partner in partners:
            self.assertTrue(partner.active)
            self.assertTrue(not partner.company_id or partner.company_id == self.company)
            self.assertTrue(
                partner.supplier_rank > 0 or partner in (self.billed_only | self.line_only)
                or self.env['account.move'].sudo().search_count([
                    ('company_id', '=', self.company.id),
                    ('partner_id', '=', partner.id),
                    ('move_type', 'in', ('in_invoice', 'in_refund')),
                    ('state', '!=', 'cancel'),
                ]) or self.env['baseer.end.day.line'].sudo().search_count([
                    ('company_id', '=', self.company.id), ('supplier_id', '=', partner.id),
                ])
            )

    def test_recent_and_frequent_suppliers_come_first(self):
        self.assertEqual(self._collect('EODORD'), [
            self.recent.id, self.frequent.id, self.occasional.id, self.unused.id,
        ])
        self.assertEqual(self._search('EODORD', limit=1, offset=3)['records'][0]['id'], self.unused.id)
        self.assertEqual(self._search('EODORD', limit=2, offset=10), {'records': [], 'total': 4})
        self.assertEqual(len(self._search('EODORD', limit=0)['records']), 1)
        self.assertEqual(len(self._search('EODORD', limit=10000)['records']), 4)

    def test_arabic_spelling_vat_ref_and_english_name_match(self):
        cases = {
            'الطاقة': self.energy,
            'طاقة': self.energy,
            'الطاقه': self.energy,
            'للطاقة': self.energy,
            '  الشركة    السعودية  ': self.energy,
            'الط\u064eاق\u064eة': self.energy,
            'saudi energy': self.energy,
            'SAUDI': self.energy,
            '310998877665544': self.energy,
            '٣١٠٩٩٨٨٧٧٦٦٥٥٤٤': self.energy,
            '3109 9887 7665 544': self.energy,
            'eod-ref-8841': self.energy,
            'اسطورة الاواني': self.legend,
            'امداد': self.supply,
            'افاق': self.horizons,
            'مستشفى': self.hospital,
            'مستشفي': self.hospital,
            'موسسه الهدي': self.foundation,
            'شركة شولاف': self.spaced,
            'شو لاف': self.spaced,
        }
        for query, partner in cases.items():
            with self.subTest(query=query):
                self.assertIn(partner.id, self._collect(query))
        self.assertNotIn(self.energy.id, self._collect('الكهرباء'))
        self.assertNotIn(self.customer.id, self._collect('Abraj Agent'))
        self.assertEqual(self._collect('EOD-DEAD'), [])
        self.assertEqual(self._collect('EOD-CANCEL'), [])
        self.assertEqual(self._collect('EOD-BILL-ONLY'), [self.billed_only.id])
        self.assertEqual(self._collect('EOD-LINE'), [self.line_only.id])

    def test_company_boundary_and_who_may_search(self):
        self.assertEqual(self._collect('EOD-FOREIGN'), [])
        self.assertEqual(self._collect('EOD-FOREIGN', company=self.other), [self.foreign.id])
        self.assertNotIn(self.energy.id, self._collect('Saudi Energy', company=self.other))
        self.assertIn(self.shared.id, self._collect('EOD-SHARED'))
        self.assertIn(self.shared.id, self._collect('EOD-SHARED', company=self.other))
        self.assertIn(self.energy.id, self._collect('Saudi Energy', user=self.accountant))
        with self.assertRaises(AccessError):
            self._search(user=self.outsider)
        with self.assertRaises(AccessError):
            self._search(company=self.hidden)
        with self.assertRaises(AccessError):
            self._search(company='not-a-company')
