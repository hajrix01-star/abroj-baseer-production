import importlib.util
from pathlib import Path
from unittest.mock import patch

from odoo.exceptions import AccessError
from odoo.tests import TransactionCase, tagged
from odoo.tests.common import new_test_user


@tagged('post_install', '-at_install')
class TestOverviewCompanyScope(TransactionCase):
    """Dashboard 2 is strictly bound to the active Odoo company (self.env.company)."""

    def setUp(self):
        super().setUp()
        self.company_a = self.env.company
        self.company_b = self.env['res.company'].create({'name': 'Doha-like test company'})
        self.env['ir.config_parameter'].set_param(
            'baseer_dashboard2.company_map',
            '%s:One,%s:Two,54:Forbidden,56:Forbidden' % (self.company_a.id, self.company_b.id),
        )
        self.user = new_test_user(
            self.env, login='bd2_scope_reader', groups='account.group_account_readonly',
            company_id=self.company_a.id,
            company_ids=[(6, 0, [self.company_a.id, self.company_b.id])],
        )
        self.manager = new_test_user(
            self.env, login='bd2_scope_manager', groups='account.group_account_manager',
            company_id=self.company_a.id,
            company_ids=[(6, 0, [self.company_a.id, self.company_b.id])],
        )
        self.only_a_user = new_test_user(
            self.env, login='bd2_only_a_reader', groups='account.group_account_readonly',
            company_id=self.company_a.id,
            company_ids=[(6, 0, [self.company_a.id])],
        )
        self.accounts = {}
        for company, code_prefix, sale_amount, purchase_amount in (
            (self.company_a, 'D2SA', 1000, 100),
            (self.company_b, 'D2SB', 2500, 250),
        ):
            env = self.env(context=dict(self.env.context, allowed_company_ids=[company.id]))
            account_model = env['account.account'].with_company(company)
            revenue = account_model.create({
                'code': f'{code_prefix}REV', 'name': 'Sales', 'account_type': 'income',
                'company_ids': [(6, 0, [company.id])],
            })
            expense = account_model.create({
                'code': f'{code_prefix}EXP', 'name': 'Material purchase', 'account_type': 'expense_direct_cost',
                'company_ids': [(6, 0, [company.id])],
            })
            cash = account_model.create({
                'code': f'{code_prefix}CSH', 'name': 'Cash', 'account_type': 'asset_cash',
                'company_ids': [(6, 0, [company.id])],
            })
            payable = account_model.create({
                'code': f'{code_prefix}PAY', 'name': 'Payable', 'account_type': 'liability_payable',
                'reconcile': True, 'company_ids': [(6, 0, [company.id])],
            })
            partner = env['res.partner'].create({
                'name': f'Supplier {code_prefix}', 'company_id': company.id,
                'property_account_payable_id': payable.id,
            })
            misc = env['account.journal'].create({
                'name': f'Misc {code_prefix}', 'code': f'{code_prefix}M', 'type': 'general',
                'company_id': company.id,
            })
            purchase_journal = env['account.journal'].create({
                'name': f'Purchase {code_prefix}', 'code': f'{code_prefix}P', 'type': 'purchase',
                'company_id': company.id,
            })
            settings = env['baseer.dashboard2.settings'].search([('company_id', '=', company.id)], limit=1)
            if not settings:
                settings = env['baseer.dashboard2.settings'].create({'company_id': company.id})
            settings.pos_cutover_date = False
            settings.food_purchase_account_ids = expense
            sale_move = env['account.move'].with_company(company).create({
                'journal_id': misc.id, 'company_id': company.id, 'date': '2026-10-15',
                'line_ids': [
                    (0, 0, {'name': 'Cash', 'account_id': cash.id, 'debit': sale_amount}),
                    (0, 0, {'name': 'Sales', 'account_id': revenue.id, 'credit': sale_amount}),
                ],
            })
            sale_move.action_post()
            bill = env['account.move'].with_company(company).create({
                'move_type': 'in_invoice', 'journal_id': purchase_journal.id, 'partner_id': partner.id,
                'company_id': company.id, 'invoice_date': '2026-10-15', 'date': '2026-10-15',
                'invoice_line_ids': [(0, 0, {
                    'name': 'Materials', 'account_id': expense.id, 'quantity': 1, 'price_unit': purchase_amount,
                })],
            })
            bill.action_post()
            self.accounts[company.id] = {'revenue': revenue, 'expense': expense, 'sale_move': sale_move}

    def _service(self, user, company_ids):
        return self.env['baseer.dashboard2.service'].with_user(user).with_context(allowed_company_ids=company_ids)

    def test_active_company_a_isolates_meta_and_data(self):
        for ctx_ids in ([self.company_a.id], [self.company_a.id, self.company_b.id]):
            service = self._service(self.user, ctx_ids)
            meta = service.get_meta()
            self.assertEqual([c['id'] for c in meta['companies']], [self.company_a.id])
            self.assertEqual(meta['default_company_key'], str(self.company_a.id))
            self.assertFalse(meta['flags']['empty_scope'])
            self.assertNotIn('all', [c['key'] for c in meta['companies']])

            overview = service.get_section('overview', {
                'company_key': str(self.company_a.id),
                'period': {'mode': 'month', 'month': '2026-10'},
                'timeline_mode': 'monthly',
            })
            self.assertTrue(overview['available'])
            self.assertEqual(overview['current']['sales_net'], 1000)
            self.assertEqual(overview['purchases']['value'], 100)
            self.assertNotIn('companies_compare', overview)
            self.assertTrue(all(a['company_id'] == self.company_a.id for a in overview['current']['accounts']))

    def test_mismatched_company_key_and_all_raise_access_error(self):
        service = self._service(self.user, [self.company_a.id])
        period = {'mode': 'month', 'month': '2026-10'}
        for bad_key in (str(self.company_b.id), 'all', '54', '56', ''):
            with self.assertRaises(AccessError, msg=bad_key):
                service.get_section('overview', {'company_key': bad_key, 'period': period})
            with self.assertRaises(AccessError, msg=bad_key):
                service.get_section('pnl', {'company_key': bad_key, 'period': period, 'pnl_view': 'month'})
            with self.assertRaises(AccessError, msg=bad_key):
                service.get_drilldown({'section': 'overview', 'key': 'sales_net', 'company_key': bad_key, 'period': period})
            with self.assertRaises(AccessError, msg=bad_key):
                service.get_cash_drill_availability({'company_key': bad_key, 'period': period})
            with self.assertRaises(AccessError, msg=bad_key):
                service.get_pnl_details({
                    'section': 'pnl', 'key': 'revenue', 'child': None, 'column': 0,
                    'company_key': bad_key, 'period': period, 'pnl_view': 'month', 'tax_inclusive': True,
                }, {'kind': 'row'})

        # Even with a valid company_key for A, selectors targeting company B are rejected.
        descriptor = {
            'section': 'pnl', 'key': 'revenue', 'child': None, 'column': 0,
            'company_key': str(self.company_a.id), 'period': period, 'pnl_view': 'month', 'tax_inclusive': True,
        }
        b_rev = self.accounts[self.company_b.id]['revenue']
        with self.assertRaises(AccessError):
            service.get_pnl_details(descriptor, {'kind': 'account', 'company_id': self.company_b.id, 'account_id': b_rev.id})
        with self.assertRaises(AccessError):
            service.open_pnl_detail_source(descriptor, {
                'kind': 'source', 'company_id': self.company_b.id, 'account_id': b_rev.id, 'line_id': 1,
            })

        manager_service = self._service(self.manager, [self.company_a.id])
        with self.assertRaises(AccessError):
            manager_service.save_target(str(self.company_b.id), 'food_pct', 30)
        with self.assertRaises(AccessError):
            manager_service.save_target('all', 'food_pct', 30)

    def test_active_company_b_returns_only_b_data(self):
        service = self._service(self.user, [self.company_b.id])
        meta = service.get_meta()
        self.assertEqual([c['id'] for c in meta['companies']], [self.company_b.id])
        self.assertEqual(meta['default_company_key'], str(self.company_b.id))

        overview = service.get_section('overview', {
            'company_key': str(self.company_b.id),
            'period': {'mode': 'month', 'month': '2026-10'},
            'timeline_mode': 'monthly',
        })
        self.assertTrue(overview['available'])
        self.assertEqual(overview['current']['sales_net'], 2500)
        self.assertEqual(overview['purchases']['value'], 250)
        self.assertTrue(all(a['company_id'] == self.company_b.id for a in overview['current']['accounts']))

        pnl = service.get_section('pnl', {
            'company_key': str(self.company_b.id),
            'period': {'mode': 'month', 'month': '2026-10'},
            'pnl_view': 'month',
            'tax_inclusive': True,
        })
        self.assertTrue(pnl['available'])
        self.assertEqual(next(r['total'] for r in pnl['rows'] if r['key'] == 'revenue'), 2500)

        with self.assertRaises(AccessError):
            service.get_section('overview', {
                'company_key': str(self.company_a.id),
                'period': {'mode': 'month', 'month': '2026-10'},
            })

    def test_unauthorized_or_forbidden_active_company_gets_empty_scope(self):
        # User does not belong to active company B.
        unauthorized = self._service(self.only_a_user, [self.company_b.id])
        meta = unauthorized.get_meta()
        self.assertEqual(meta['companies'], [])
        self.assertFalse(meta['default_company_key'])
        self.assertTrue(meta['flags']['empty_scope'])
        section = unauthorized.get_section('overview', {'period': {'mode': 'yesterday'}})
        self.assertEqual(section, {'available': False, 'reason': 'empty_company_scope'})

        # Forbidden companies (54, 56 and simulated forbidden active company B).
        for forbidden_id in (54, 56):
            svc = self._service(self.user, [forbidden_id])
            self.assertTrue(svc.get_meta()['flags']['empty_scope'])
            self.assertEqual(svc.get_meta()['companies'], [])
            self.assertEqual(svc.get_section('overview', {'period': {'mode': 'yesterday'}}),
                             {'available': False, 'reason': 'empty_company_scope'})

        with patch('odoo.addons.baseer_dashboard2.models.service.FORBIDDEN_COMPANY_IDS', {54, 56, self.company_b.id}):
            svc = self._service(self.user, [self.company_b.id])
            self.assertTrue(svc.get_meta()['flags']['empty_scope'])
            self.assertEqual(svc.get_meta()['companies'], [])
            self.assertEqual(svc.get_section('overview', {'period': {'mode': 'yesterday'}}),
                             {'available': False, 'reason': 'empty_company_scope'})

        # Active company not listed in company_map.
        self.env['ir.config_parameter'].set_param('baseer_dashboard2.company_map', f'{self.company_a.id}:One')
        unmapped = self._service(self.user, [self.company_b.id])
        self.assertTrue(unmapped.get_meta()['flags']['empty_scope'])
        self.assertEqual(unmapped.get_meta()['companies'], [])
        self.assertEqual(unmapped.get_section('overview', {'period': {'mode': 'yesterday'}}),
                         {'available': False, 'reason': 'empty_company_scope'})

    def test_material_cost_labels_and_migration(self):
        from ..models.service import SOURCES

        for key in ('profit', 'ratios', 'purchases', 'food_cost', 'gross_profit'):
            self.assertNotIn('الأكل', SOURCES[key], key)
            self.assertNotIn('الطعام', SOURCES[key], key)
        self.assertIn('تكلفة المواد', SOURCES['food_cost'])
        self.assertIn('مشتريات المواد', SOURCES['purchases'])
        self.assertEqual(
            self.env['baseer.dashboard2.settings']._fields['food_purchase_account_ids'].string,
            'حسابات مشتريات المواد',
        )

        category = self.env.ref('baseer_dashboard2.category_food_cost')
        self.assertEqual(category.name, 'تكلفة المواد')

        path = Path(__file__).resolve().parents[1] / 'migrations/19.0.2.4.0/post-migration.py'
        spec = importlib.util.spec_from_file_location('bd2_mig_2_4_0', path)
        migration = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(migration)

        category.with_context(lang='en_US').name = 'تكلفة الأكل'
        migration.migrate(self.env.cr, '19.0.2.3.3')
        category.invalidate_recordset(['name'])
        self.assertEqual(category.with_context(lang='en_US').name, 'تكلفة المواد')

        # Custom names are preserved by the migration.
        category.with_context(lang='en_US').name = 'تكلفة خامات مخصصة'
        migration.migrate(self.env.cr, '19.0.2.3.3')
        category.invalidate_recordset(['name'])
        self.assertEqual(category.with_context(lang='en_US').name, 'تكلفة خامات مخصصة')
