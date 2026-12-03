import re
from pathlib import Path
from unittest.mock import patch

from odoo.exceptions import AccessError, ValidationError
from odoo.service.model import call_kw
from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestCustodyCashCheck(TransactionCase):
    def test_dashboard_columns_match_stored_model_fields(self):
        root = Path(__file__).resolve().parents[1]
        dashboard = root / 'static/src/js/dashboard'
        helpers = (dashboard / 'ccc_helpers.js').read_text(encoding='utf-8')
        columns = re.search(r'export const COLUMNS = \[(.*?)\];', helpers, re.S)
        self.assertIsNotNone(columns)
        keys = re.findall(r'key:\s*["\'](\w+)["\']', columns.group(1))
        self.assertEqual(keys, ['custody_amount', 'official_custody', 'purchases_amount',
                                'rep_remaining', 'cash_sales_amount', 'cash_purchases_amount',
                                'till_remaining', 'official_cash', 'official_counted_cash', 'system_cash_match'])
        js = (dashboard / 'ccc_dashboard.js').read_text(encoding='utf-8')
        self.assertRegex(js, r'const fields\s*=\s*\[[^\]]*\.\.\.ALL_AMOUNTS')
        model = self.env['baseer.custody.cash.check']
        descriptions = model.fields_get(keys)
        self.assertEqual(set(descriptions), set(keys))
        for key in keys:
            self.assertEqual(descriptions[key]['type'], 'monetary')
            self.assertTrue(model._fields[key].store, key)
        check = model.create({'date': '2046-02-01', 'custody_amount': 1234.5})
        fetched = ['name', 'date', 'user_id', 'representative_partner_id', *keys,
                   'custody_difference', 'cash_difference']
        rows = model.search_read([('id', '=', check.id)], fetched)
        self.assertEqual(len(rows), 1)
        self.assertTrue(set(keys).issubset(rows[0]))
        template = (dashboard / 'ccc_dashboard.xml').read_text(encoding='utf-8')
        self.assertIn('t-att-data-label="col.label"', template)
        self.assertIn('o_ccc_table_wrap', template)
        self.assertIn('نقد نقاط البيع', helpers)
        self.assertIn('العدّ الفعلي للصندوق', helpers)
        self.assertIn('row.amounts[col.key].note', template)
        self.assertIn('t-att-colspan="group.colspan"', template)
        for label in ('المطابقة', 'العهدة', 'الكاش'):
            self.assertIn(label, helpers)
        self.assertNotIn('row.name', template[template.index('o_ccc_table_wrap'):])

    def test_official_remaining_recomputes_on_snapshot(self):
        model = self.env['baseer.custody.cash.check']
        check = model.create({'custody_amount': 1500, 'purchases_amount': 800})
        self.assertTrue(model._fields['official_remaining'].store)
        original_fetch = type(check)._fetch_official_figures
        def fetch(preview):
            original_fetch(preview)
            preview.official_custody = 1000
        with patch.object(type(check), '_fetch_official_figures', fetch):
            check.action_refresh_official()
        self.assertEqual(check.official_remaining, 200)
        self.assertEqual(check.rep_remaining, 700)
        self.assertEqual(check.custody_difference, -300)
        check.purchases_amount = 1320
        def fetch_updated(preview):
            original_fetch(preview)
            preview.official_custody = 1550
        with patch.object(type(check), '_fetch_official_figures', fetch_updated):
            check.action_refresh_official()
        self.assertEqual(check.official_remaining, 230)
        self.assertEqual(check.rep_remaining, 180)
        self.assertEqual(check.custody_difference, -1370)
        with self.assertRaises(AccessError):
            check.write({'official_remaining': 1})
        with self.assertRaises(AccessError):
            model.create({'official_remaining': 1})

    def test_system_cash_match_snapshot_and_guard(self):
        model = self.env['baseer.custody.cash.check']
        check = model.create({'cash_sales_amount': 500, 'cash_purchases_amount': 30})
        original_fetch = type(check)._fetch_official_figures

        def fetch(preview):
            original_fetch(preview)
            preview.official_cash = 500

        with patch.object(type(check), '_fetch_official_figures', fetch):
            check.action_refresh_official()
        self.assertEqual(check.system_cash_match, 0)
        self.assertEqual(check.cash_difference, -30)
        check.cash_sales_amount = 250

        def fetch_updated(preview):
            original_fetch(preview)
            preview.official_cash = 270

        with patch.object(type(check), '_fetch_official_figures', fetch_updated):
            check.action_refresh_official()
        self.assertEqual(check.system_cash_match, 20)
        self.assertEqual(check.cash_difference, check.till_remaining - check.official_cash)
        self.assertEqual(check.cash_difference, -50)
        check.flush_recordset(['system_cash_match'])
        self.env.cr.execute('SELECT system_cash_match FROM baseer_custody_cash_check WHERE id = %s', [check.id])
        self.assertEqual(self.env.cr.fetchone()[0], 20)
        with self.assertRaises(AccessError):
            check.write({'system_cash_match': 1})
        with self.assertRaises(AccessError):
            model.create({'system_cash_match': 1})

    def test_calculation_and_snapshot_guard(self):
        check = self.env['baseer.custody.cash.check'].create(
            {
                'date': '2046-02-01',
                'custody_amount': 1000,
                'purchases_amount': 1250,
                'cash_sales_amount': 25.25,
                'cash_purchases_amount': 5.10,
            }
        )
        self.assertEqual(check.rep_remaining, -250)
        self.assertEqual(check.till_remaining, 20.15)
        self.assertEqual(check.custody_difference, -250 - check.official_custody)
        with self.assertRaises(AccessError):
            check.write({'official_cash': 9})
        with self.assertRaises(ValidationError), self.cr.savepoint():
            check.write({'custody_amount': -1})
        check.action_refresh_official()
        self.assertTrue(check.official_fetched_at)
        content, name = check._export_xlsx_bytes()
        self.assertTrue(content.startswith(b'PK'))
        self.assertTrue(name.endswith('.xlsx'))

    def _user(self, role):
        from uuid import uuid4
        from odoo import Command

        return (
            self.env['res.users']
            .with_context(no_reset_password=True)
            .create(
                {
                    'name': 'Reconciliation ' + role,
                    'login': uuid4().hex,
                    'company_id': self.env.company.id,
                    'company_ids': [Command.set(self.env.company.ids)],
                    'baseer_access_role': role,
                }
            )
        )

    def test_workspace_and_rules(self):
        model = self.env['baseer.custody.cash.check']
        first = self._user('cashier')
        second = self._user('pos_cashier')
        accountant = self._user('accountant')
        a = model.with_user(first).create({'date': '2046-02-01'})
        b = model.with_user(second).create({'date': '2046-02-01'})
        self.assertEqual(model.with_user(first).search([('id', 'in', (a | b).ids)]), a)
        self.assertEqual(
            set(model.with_user(accountant).search([('id', 'in', (a | b).ids)]).ids),
            set((a | b).ids),
        )
        with self.assertRaises(AccessError):
            a.with_user(first).write({'official_cash': 100})
        foreign = self.env['res.company'].create({'name': 'Reconciliation foreign'})
        self.env.user.company_ids |= foreign
        other = model.with_company(foreign).create({'company_id': foreign.id})
        self.assertFalse(model.with_user(accountant).search([('id', '=', other.id)]))
        with self.assertRaises(AccessError), self.cr.savepoint():
            model.with_user(first).create({'company_id': foreign.id})
        with self.assertRaises(AccessError):
            a.with_user(first).write({'create_uid': second.id})
        for role, user in [('cashier', first), ('pos_cashier', second), ('accountant', accountant)]:
            item = self.env.ref('baseer_custody_cash_check.workspace_' + role)
            workspace = self.env['baseer.basser.workspace.section'].with_user(user)
            self.assertIn(
                item.id,
                [i['id'] for s in workspace.get_workspace()['sections'] for i in s['items']],
            )
            self.assertEqual(
                workspace.open_workspace_item(item.id)['action']['tag'],
                'baseer_ccc_dashboard',
            )

    def test_company_is_fixed(self):
        from odoo import Command, SUPERUSER_ID

        company_a = self.env.company
        company_b = self.env['res.company'].create({'name': 'Fixed company B'})
        accountant = self._user('accountant')
        accountant.company_ids = [Command.link(company_b.id)]
        self.env.user.company_ids |= company_b
        model = self.env['baseer.custody.cash.check']
        account_model = model.with_user(accountant).with_company(company_a)
        self.assertEqual(account_model.create({}).company_id, company_a)
        self.assertEqual(account_model.create({'company_id': False}).company_id, company_a)
        self.assertEqual(account_model.with_company(company_b).create({}).company_id, company_b)
        self.assertEqual(account_model.create({'company_id': company_a.id}).company_id, company_a)
        defaults = account_model.with_context(default_company_id=company_b.id).default_get(['company_id'])
        self.assertEqual(defaults['company_id'], company_a.id)
        for guarded in (account_model, model.with_user(SUPERUSER_ID).with_company(company_a),
                        model.sudo().with_company(company_a)):
            with self.assertRaises(AccessError):
                guarded.create({'company_id': company_b.id})
        record = account_model.create({})
        for guarded in (record, record.sudo()):
            with self.assertRaises(AccessError):
                guarded.write({'company_id': company_b.id})
            guarded.write({'company_id': company_a.id})
        older = account_model.with_company(company_b).create({})
        older.with_company(company_a).write({'notes': 'Older record'})
        self.assertEqual(older.notes, 'Older record')

    def test_exports(self):
        import io
        import openpyxl

        check = self.env['baseer.custody.cash.check'].create(
            {
                'date': '2046-02-01',
                'custody_amount': 1000,
                'purchases_amount': 1250,
            }
        )
        html, _ = self.env['ir.actions.report']._render_qweb_html(
            'baseer_custody_cash_check.action_report', check.ids
        )
        for value in (
            'مطابقة العهدة والكاش',
            'عجز',
            '-250.00',
            '2046-02-01',
            check.company_id.name,
            check.user_id.name,
        ):
            self.assertIn(value, html.decode())
        content, _ = check._export_xlsx_bytes()
        sheet = openpyxl.load_workbook(io.BytesIO(content)).active
        self.assertEqual(sheet['A1'].value, 'المرجع')
        self.assertEqual(sheet['H2'].value, -250)
        self.assertEqual(sheet['H3'].value, '=SUM(H2:H2)')
        self.assertIn('[Red]', sheet['H2'].number_format)

    def test_default_representative_company_scope(self):
        model = self.env['baseer.custody.cash.check']
        company_a = self.env['res.company'].create({'name': 'Default company A'})
        company_b = self.env['res.company'].create({'name': 'Default company B'})
        self.env.user.company_ids |= company_a | company_b
        partner = self.env['res.partner']
        # Isolate the company counts from shared representatives in the base database.
        shared = partner.sudo().search([('is_purchase_representative', '=', True), ('company_id', '=', False)])
        shared.write({'active': False})
        fields_list = ['company_id', 'date', 'representative_partner_id', 'official_custody']
        self.assertFalse(model.with_company(company_a).default_get(fields_list).get('representative_partner_id'))
        a = partner.with_company(company_a).create({'name': 'Buyer A', 'company_id': company_a.id, 'is_purchase_representative': True})
        ignored = partner.create({'name': 'Inactive buyer', 'company_id': company_a.id, 'is_purchase_representative': True, 'active': False})
        b = partner.with_company(company_b).create({'name': 'Buyer B', 'company_id': company_b.id, 'is_purchase_representative': True})
        self.assertFalse(ignored.active)
        self.assertEqual(model.with_company(company_a).default_get(fields_list)['representative_partner_id'], a.id)
        self.assertEqual(model.with_company(company_b).default_get(fields_list)['representative_partner_id'], b.id)
        partner.with_company(company_b).create({'name': 'Second buyer B', 'company_id': company_b.id, 'is_purchase_representative': True})
        self.assertFalse(model.with_company(company_b).default_get(fields_list).get('representative_partner_id'))
        self.assertFalse(model.with_company(company_a).with_context(default_representative_partner_id=False).default_get(fields_list).get('representative_partner_id'))

    def test_official_custody_from_funding(self):
        from uuid import uuid4
        from odoo import Command

        company = self.env.company
        self.env.user.group_ids |= self.env.ref(
            'baseer_procurement_requests.group_procurement_accountant'
        )
        self.env.user.group_ids |= self.env.ref(
            'baseer_procurement_requests.group_procurement_manager'
        )
        self.env['baseer.custody.cash.check']._available_representatives(company).write({'active': False})
        representative = self.env['res.partner'].create(
            {'name': 'Synthetic buyer', 'company_id': company.id}
        )
        representative.with_company(company).write({'is_purchase_representative': True})
        receivable = self.env['account.account'].create(
            {
                'name': 'Custody test',
                'code': 'CCC701',
                'account_type': 'asset_receivable',
                'reconcile': True,
                'company_ids': [Command.set(company.ids)],
            }
        )
        cash = self.env['account.account'].create(
            {
                'name': 'Cash test',
                'code': 'CCC702',
                'account_type': 'asset_cash',
                'company_ids': [Command.set(company.ids)],
            }
        )
        general = self.env['account.journal'].create(
            {'name': 'Custody entries', 'code': 'CCCG', 'type': 'general', 'company_id': company.id}
        )
        bank = self.env['account.journal'].create(
            {
                'name': 'Custody bank',
                'code': 'CCCB',
                'type': 'bank',
                'company_id': company.id,
                'default_account_id': cash.id,
            }
        )
        company.write(
            {
                'baseer_procurement_representative_petty_cash_account_id': receivable.id,
                'baseer_procurement_representative_petty_cash_journal_id': general.id,
                'baseer_procurement_representative_petty_cash_payment_journal_ids': [
                    Command.set(bank.ids)
                ],
            }
        )
        check = self.env['baseer.custody.cash.check'].create(
            {
                'date': '2046-02-01',
                'representative_partner_id': representative.id,
                'custody_amount': 100,
            }
        )
        self.assertEqual(check.official_custody, 0)
        self.assertFalse(check.official_custody_date)
        empty_html, _ = self.env['ir.actions.report']._render_qweb_html(
            'baseer_custody_cash_check.action_report', check.ids
        )
        self.assertIn('—', empty_html.decode())
        self.env['baseer.procurement.representative.advance'].submit_funding(
            False, bank.id, representative.id, '75.00', str(uuid4()), '2046-02-01'
        )
        self.env['baseer.procurement.representative.advance'].submit_funding(
            False, bank.id, representative.id, '25.00', str(uuid4()), '2046-03-02'
        )
        defaults = self.env['baseer.custody.cash.check'].default_get([
            'representative_partner_id', 'official_custody', 'official_custody_date',
        ])
        available = self.env['baseer.custody.cash.check']._available_representatives(company)
        self.assertEqual(available, representative)
        self.assertEqual(defaults['representative_partner_id'], representative.id)
        self.assertEqual(defaults['official_custody'], 100)
        self.assertEqual(str(defaults['official_custody_date']), '2046-03-02')
        other = self.env['res.partner'].create({'name': 'Other buyer', 'company_id': company.id})
        other.with_company(company).write({'is_purchase_representative': True})
        self.env['baseer.procurement.representative.advance'].submit_funding(
            False, bank.id, other.id, '40.00', str(uuid4()), '2046-02-15'
        )
        check.action_refresh_official()
        self.assertEqual(check.official_custody, 100)
        self.assertEqual(str(check.official_custody_date), '2046-03-02')
        self.assertEqual(check.custody_difference, 0)
        all_reps = self.env['baseer.custody.cash.check'].create({})
        self.assertEqual(str(all_reps.official_custody_date), '2046-03-02')
        model = self.env['baseer.custody.cash.check']
        defaults = model.default_get(['company_id', 'date', 'representative_partner_id', 'official_custody',
                                      'official_custody_date', 'official_cash',
                                      'official_custody_note', 'official_cash_note',
                                      'official_sessions_count', 'official_fetched_at'])
        self.assertFalse(defaults.get('representative_partner_id'))
        self.assertEqual(defaults['official_custody'], 140)
        self.assertEqual(str(defaults['official_custody_date']), '2046-03-02')
        spec = {name: {} for name in (
            'company_id', 'date', 'representative_partner_id', 'currency_id',
            'custody_amount', 'purchases_amount', 'cash_sales_amount', 'cash_purchases_amount',
            'official_custody', 'official_custody_date', 'official_cash', 'official_custody_note',
            'official_cash_note', 'official_sessions_count', 'official_fetched_at',
            'rep_remaining', 'till_remaining', 'custody_difference', 'cash_difference',
        )}
        values = {'company_id': company.id, 'date': '2046-02-01', 'currency_id': company.currency_id.id,
                  'custody_amount': 150, 'purchases_amount': 0, 'cash_sales_amount': 0,
                  'cash_purchases_amount': 0, 'official_custody': 0, 'official_cash': 0,
                  'custody_difference': 150, 'cash_difference': 0}
        for rep, amount, difference in ((representative, 100, 50), (other, 40, 110)):
            result = model.onchange(dict(values, representative_partner_id=rep.id),
                                    ['representative_partner_id'], spec)['value']
            self.assertEqual(result['official_custody'], amount)
            self.assertEqual(result['custody_difference'], difference)
        import io
        import openpyxl
        sheet = openpyxl.load_workbook(io.BytesIO(check._export_xlsx_bytes()[0])).active
        self.assertEqual(sheet['M1'].value, 'تاريخ إضافة العهدة')
        self.assertEqual(sheet['M2'].value.date().isoformat(), '2046-03-02')
        self.assertIsNone(sheet['M3'].value)
        self.assertEqual(sheet['N3'].value, '=SUM(N2:N2)')
        html, _ = self.env['ir.actions.report']._render_qweb_html(
            'baseer_custody_cash_check.action_report', check.ids
        )
        self.assertIn('تاريخ إضافة العهدة', html.decode())
        self.assertIn('2046-03-02', html.decode())
        with self.assertRaises(AccessError):
            check.write({'official_custody_date': '2046-01-01'})

    def test_official_session_cash_uses_local_start_day(self):
        from odoo import Command

        company = self.env.company
        journal = self.env['account.journal'].create(
            {
                'name': 'Reconciliation cash',
                'code': 'CCCS',
                'type': 'cash',
                'company_id': company.id,
            }
        )
        method = self.env['pos.payment.method'].create(
            {'name': 'Reconciliation cash', 'journal_id': journal.id, 'company_id': company.id}
        )
        config = self.env['pos.config'].create(
            {
                'name': 'Reconciliation POS',
                'company_id': company.id,
                'payment_method_ids': [Command.set(method.ids)],
            }
        )
        session = self.env['pos.session'].create({'config_id': config.id})
        session.write({'start_at': '2046-02-01 22:30:00', 'cash_register_balance_start': 100})
        self.env['account.bank.statement.line'].create(
            {
                'journal_id': journal.id,
                'date': '2046-02-02',
                'payment_ref': 'Synthetic cash out',
                'amount': -25,
                'pos_session_id': session.id,
            }
        )
        user = self.env.user
        user.tz = 'Asia/Riyadh'
        check = self.env['baseer.custody.cash.check'].create({'date': '2046-02-02'})
        self.assertEqual(check.official_sessions_count, 1)
        self.assertEqual(check.official_cash, -25)
        self.assertIn(session.name, check.official_cash_note)
        self.assertTrue(check.official_counted_incomplete)
        self.assertFalse(check.official_counted_cash)
        self.assertTrue(check.official_counted_cash_note)
        with self.assertRaises(AccessError):
            check.write({'official_counted_cash': 42})
        old_cash, old_time = check.official_cash, check.official_fetched_at
        session.write({'state': 'closed', 'cash_register_balance_start': 0,
                       'cash_register_balance_end_real': 625, 'cash_real_transaction': 621})
        check._fill_counted_cash_snapshot()
        self.assertEqual(check.official_counted_cash, 625)
        self.assertFalse(check.official_counted_incomplete)
        self.assertEqual((check.official_cash, check.official_fetched_at), (old_cash, old_time))
        check.action_refresh_official()
        self.assertEqual(check.official_cash, 621)
        self.assertEqual(check.official_counted_cash, 625)
        self.assertFalse(check.official_counted_incomplete)
        check.date = '2046-02-01'
        self.assertEqual(check.official_sessions_count, 0)

    def test_dialog_actions_and_menus(self):
        from lxml import etree

        model = self.env['baseer.custody.cash.check']
        action = model.action_new_dialog()
        self.assertEqual(action['target'], 'new')
        self.assertEqual(action['context']['dialog_size'], 'medium')
        self.assertFalse(action['res_id'])
        check = model.create({})
        self.assertEqual(check.action_open_dialog()['res_id'], check.id)
        view = self.env.ref('baseer_custody_cash_check.view_check_dialog_form')
        arch = etree.fromstring(view.arch_db)
        self.assertTrue(arch.xpath('//footer/button[@special="save"]'))
        self.assertEqual(arch.xpath('//field[@name="company_id"]')[0].get('readonly'), '1')
        view = self.env.ref('baseer_custody_cash_check.view_check_list')
        self.assertEqual(etree.fromstring(view.arch_db).get('create'), '0')
        dashboard = self.env.ref('baseer_custody_cash_check.action_dashboard')
        menu_dashboard = self.env.ref('baseer_custody_cash_check.menu_custody_cash_check')
        self.assertEqual(dashboard.tag, 'baseer_ccc_dashboard')
        self.assertEqual(menu_dashboard.action, dashboard)
        menu = self.env.ref('baseer_custody_cash_check.menu_custody_cash_check_new')
        for role in ('owner', 'accountant', 'cashier', 'pos_cashier'):
            user = self._user(role)
            visible = self.env['ir.ui.menu'].with_user(user)._visible_menu_ids()
            self.assertIn(menu.id, visible)
            self.assertIn(menu_dashboard.id, visible)
        self.assertNotIn('(s)', check.official_custody_note)

    def test_translated_dialog_and_list_columns(self):
        from lxml import etree
        from odoo.tools.translate import code_translations, load_language

        for lang in ('ar', 'ar_001'):
            terms = code_translations.get_python_translations('baseer_custody_cash_check', lang)
            self.assertEqual(terms['Custody and cash reconciliation'], 'مطابقة العهدة والكاش')
            self.assertEqual(terms['Entered amounts must be zero or greater.'],
                             'يجب أن تكون المبالغ المدخلة صفرًا أو أكبر.')
            self.assertEqual(terms['No POS session on this date.'], 'لا توجد جلسة نقطة بيع بهذا التاريخ')
        load_language(self.cr, 'ar_001')
        model = self.env['baseer.custody.cash.check'].with_context(lang='ar_001')
        self.assertEqual(model.action_new_dialog()['name'], 'مطابقة العهدة والكاش')
        view_id = self.env.ref('baseer_custody_cash_check.view_check_dialog_form').id
        form = etree.fromstring(model.get_view(view_id, 'form')['arch'])
        self.assertEqual(form.xpath('//span[@class="text-danger"]/text()'), ['عجز', 'عجز'])
        buttons = form.xpath('//footer/button')
        self.assertEqual(buttons[0].get('special'), 'save')
        self.assertEqual(buttons[-1].get('special'), 'cancel')
        self.assertTrue(all('o_ccc_form' in button.get('class', '').split() for button in buttons))
        self.assertIn('btn-primary', buttons[0].get('class').split())
        list_view = self.env.ref('baseer_custody_cash_check.view_check_list')
        listing = etree.fromstring(list_view.with_context(lang='en_US').arch_db)
        self.assertTrue(listing.get('decoration-danger'))
        visible = {'date', 'user_id', 'rep_remaining', 'till_remaining'}
        for field in listing.xpath('./field'):
            self.assertEqual(field.get('optional'), None if field.get('name') in visible else 'hide')
        for name in ('rep_remaining', 'till_remaining'):
            self.assertTrue(listing.xpath('./field[@name="%s"][@sum]' % name))

    def test_dialog_actions_via_call_kw_as_cashier(self):
        model = self.env['baseer.custody.cash.check'].with_user(self._user('cashier'))
        check = model.create({})
        view_id = self.env.ref('baseer_custody_cash_check.view_check_dialog_form').id
        for method, args, res_id in (
            ('action_new_dialog', [[]], False),
            ('action_open_dialog', [[check.id]], check.id),
        ):
            action = call_kw(model, method, args, {})
            self.assertEqual(action['target'], 'new')
            self.assertEqual(action['view_mode'], 'form')
            self.assertEqual(action['views'], [(view_id, 'form')])
            self.assertEqual(action['view_id'], view_id)
            self.assertEqual(action['res_id'], res_id)

    def test_no_accounting_or_pos_writes(self):
        # Count every installed POS table as well as accounting moves.
        self.cr.execute("""SELECT tablename FROM pg_tables
                           WHERE schemaname = current_schema() AND tablename LIKE 'pos\_%' ESCAPE '\\'""")
        tables = ['account_move'] + [row[0] for row in self.cr.fetchall()]
        from psycopg2 import sql

        def counts():
            self.env.flush_all()
            result = {}
            for table in tables:
                self.cr.execute(sql.SQL('SELECT count(*) FROM {}').format(sql.Identifier(table)))
                result[table] = self.cr.fetchone()[0]
            return result

        before = counts()
        check = self.env['baseer.custody.cash.check'].create({'cash_purchases_amount': 50})
        check.write({'cash_purchases_amount': 75})
        check.action_refresh_official()
        check.action_export_xlsx()
        check.action_export_pdf()
        self.env['ir.actions.report']._render_qweb_html(
            'baseer_custody_cash_check.action_report', check.ids
        )
        self.assertEqual(before, counts())
