from odoo.tests.common import TransactionCase

from ..models.procurement import OPTION_SYSTEM_WRITE


class CatalogDefaultKeyFlushCase(TransactionCase):

    def setUp(self):
        super().setUp()
        self.env.user.group_ids |= self.env.ref(
            'baseer_procurement_requests.group_procurement_cashier'
        )
        self.company = self.env.company
        self.unit = self.env.ref('uom.product_uom_unit')
        self.dozen = self.env['uom.uom'].create({
            'name': 'Flush test dozen',
            'relative_uom_id': self.unit.id,
            'relative_factor': 12,
        })
        self.product = self.env['product.product'].create({
            'name': 'Catalog default flush product',
            'company_id': self.company.id,
            'type': 'consu',
            'purchase_ok': True,
            'uom_id': self.unit.id,
        })
        self.Option = self.env['baseer.procurement.purchase.option'].with_context(active_test=False)
        self.Request = self.env['baseer.procurement.request']

    def _page(self):
        result = self.Request.catalog_page('Catalog default flush product', False, 0, 10)
        self.assertIn(self.product.id, {row['product_id'] for row in result['items']})

    def _check_reassignment(self, candidate=False, archived=False):
        key_domain = [
            ('company_id', '=', self.company.id),
            ('catalog_default_key', '=', str(self.product.id)),
        ]
        if candidate:
            candidate = self.Option.create({
                'name': 'Existing dozen',
                'company_id': self.company.id,
                'product_id': self.product.id,
                'uom_id': self.dozen.id,
                'packaging_note': '',
            })
            old = self.Option.sudo().with_context(**{OPTION_SYSTEM_WRITE: True}).create({
                'name': 'Old unit default',
                'company_id': self.company.id,
                'product_id': self.product.id,
                'uom_id': self.unit.id,
                'packaging_note': '',
                'catalog_default_key': str(self.product.id),
            })
            self.assertGreater(old.id, candidate.id)
        else:
            self._page()
            old = self.Option.search(key_domain)
            self.assertEqual(len(old), 1)
            self.assertEqual(old.uom_id, self.unit)
        if archived:
            old.active = False
        self.product.uom_id = self.dozen

        self._page()

        default = self.Option.search(key_domain)
        self.assertEqual(len(default), 1)
        self.assertEqual(default.product_id, self.product)
        self.assertEqual(default.uom_id, self.dozen)
        if candidate:
            self.assertEqual(default, candidate)
        self.assertTrue(old.exists())
        self.assertFalse(old.catalog_default_key)

    def test_create_new_default_after_uom_change(self):
        self._check_reassignment()

    def test_reuse_candidate_after_uom_change(self):
        self._check_reassignment(candidate=True)

    def test_archived_default_after_uom_change(self):
        self._check_reassignment(archived=True)

    def test_reuse_candidate_after_archived_default_uom_change(self):
        self._check_reassignment(candidate=True, archived=True)
