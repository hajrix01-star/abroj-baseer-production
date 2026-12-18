import ast
from pathlib import Path

from lxml import etree

from odoo import Command, fields
from odoo.exceptions import AccessError
from odoo.tests import TransactionCase, tagged
from odoo.addons.abroj_contracting.models.contracting import FrozenDocument


@tagged('post_install', '-at_install')
class NativeDashboardCase(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.account = cls.env['account.account'].create({'name': 'Native custody', 'code': 'NAT61', 'account_type': 'asset_cash'})
        cls.other = cls.env['account.account'].create({'name': 'Native counterpart', 'code': 'NAT62', 'account_type': 'asset_current'})
        cls.journal = cls.env['account.journal'].create({'name': 'Native cash', 'code': 'N61', 'type': 'cash', 'company_id': cls.env.company.id, 'default_account_id': cls.account.id})
        cls.partner = cls.env['res.partner'].create({'name': 'Native partner'})
        cls.project = cls.env['project.project'].create({'name': 'Native dashboard', 'company_id': cls.env.company.id, 'partner_id': cls.partner.id, 'contract_value': 1000, 'abroj_custody_journal_id': cls.journal.id})

    def test_computed_fields(self):
        move = self.env['account.move'].create({'journal_id': self.journal.id, 'date': fields.Date.today(), 'line_ids': [Command.create({'name': 'Cash', 'account_id': self.account.id, 'debit': 500}), Command.create({'name': 'Other', 'account_id': self.other.id, 'credit': 500})]})
        move.action_post()
        voucher = self.env['abroj.contracting.voucher'].create({'project_id': self.project.id, 'partner_id': self.partner.id, 'journal_id': self.journal.id, 'amount': 40, 'kind': 'payment'})
        super(FrozenDocument, voucher).write({'state': 'issued'})
        sub = self.env['abroj.contracting.subcontractor'].create({'project_id': self.project.id, 'partner_id': self.partner.id, 'agreed_amount': 100})
        line = self.env['abroj.project.budget.line'].create({'project_id': self.project.id, 'name': 'Budget', 'budget': 200})
        self.assertEqual(line.abroj_spent_ratio, 0)
        self.assertEqual(sub.abroj_status, 'open')
        self.assertEqual(self.project.abroj_custody_balance, 500)
        self.assertEqual(self.project.abroj_custody_expected_balance, 460)
        self.assertEqual(self.project.abroj_voucher_count, 1)
        self.assertEqual(self.project.abroj_posted_received, 0)
        self.assertEqual(self.project.abroj_posted_paid, 0)
        self.assertEqual(self.project.abroj_contract_remaining, 1000)
        self.assertEqual(self.project.abroj_subcontractor_count, 1)
        self.assertEqual(self.project.abroj_pending_voucher_count, 1)
        self.assertEqual(self.project.abroj_custody_move_line_ids, move.line_ids.filtered(lambda l: l.account_id == self.account))
        self.assertEqual(self.project.abroj_pending_voucher_ids, voucher)
        payment = self.env['account.payment'].create({'payment_type': 'inbound', 'partner_type': 'customer', 'partner_id': self.partner.id, 'amount': 120, 'journal_id': self.journal.id})
        receipt = self.env['abroj.contracting.voucher'].create({'project_id': self.project.id, 'partner_id': self.partner.id, 'journal_id': self.journal.id, 'amount': 120, 'kind': 'receipt'})
        super(FrozenDocument, receipt).write({'state': 'issued', 'payment_id': payment.id})
        self.project.invalidate_recordset()
        self.assertEqual(self.project.abroj_posted_received, 120)
        self.assertEqual(self.project.abroj_contract_remaining, 880)
        outgoing = self.env['account.payment'].create({'payment_type': 'outbound', 'partner_type': 'supplier', 'partner_id': self.partner.id, 'amount': 40, 'journal_id': self.journal.id})
        super(FrozenDocument, voucher).write({'payment_id': outgoing.id, 'subcontractor_id': sub.id})
        self.project.invalidate_recordset()
        sub.invalidate_recordset()
        self.assertEqual(self.project.abroj_posted_paid, 40)
        self.assertEqual(self.project.abroj_pending_voucher_count, 0)
        self.assertEqual(sub.abroj_status, 'partial')
        sub.agreed_amount = 40
        self.assertEqual(sub.abroj_status, 'settled')

    def test_actions(self):
        pid = self.project.id
        cases = [
            ('action_open_abroj_custody_moves', 'account.move.line', [('account_id', '=', self.account.id), ('company_id', '=', self.project.company_id.id), ('parent_state', '=', 'posted')]),
            ('action_open_abroj_vouchers', 'abroj.contracting.voucher', [('project_id', '=', pid)]),
            ('action_open_abroj_receipts', 'abroj.contracting.voucher', [('project_id', '=', pid), ('kind', '=', 'receipt'), ('state', '=', 'issued')]),
            ('action_open_abroj_subcontractors', 'abroj.contracting.subcontractor', [('project_id', '=', pid)]),
            ('action_open_abroj_pending_vouchers', 'abroj.contracting.voucher', [('project_id', '=', pid), ('state', '=', 'issued'), ('payment_id', '=', False)]),
        ]
        for method, model, domain in cases:
            action = getattr(self.project, method)()
            self.assertEqual((action['res_model'], action['domain']), (model, domain))
            self.assertEqual(action['context'], {'create': False, 'edit': False, 'delete': False})

    def test_views_and_menu(self):
        for name, tag in [('project_form_native_dashboard', 'form'), ('project_list_native_dashboard', 'list')]:
            view = self.env.ref('abroj_project_dashboard.' + name)
            arch = etree.fromstring(view.arch_db.encode())
            self.assertEqual(arch.tag, tag)
            self.assertEqual([arch.get(k) for k in ('create', 'edit', 'delete')], ['0'] * 3)
            self.assertFalse(arch.xpath('//tree'))
            if tag == 'form':
                self.assertEqual(len(arch.xpath('//div[@name="button_box"]/button')), 5)
                self.assertEqual(len(arch.xpath('//notebook/page')), 4)
                self.assertEqual(len(arch.xpath('//notebook/page/field/list')), 4)
        self.assertEqual(self.env.ref('abroj_project_dashboard.menu_dashboard').action, self.env.ref('abroj_project_dashboard.action_project_dashboard_native'))

    def test_accounting_access(self):
        user = self.env['res.users'].create({'name': 'Native user', 'login': 'native_dashboard_user', 'group_ids': [Command.set([self.env.ref('base.group_user').id, self.env.ref('project.group_project_user').id])]})
        project = self.project.with_user(user)
        self.assertFalse(self.env['account.move.line'].with_user(user).has_access('read'))
        self.assertEqual(project.abroj_custody_balance, 0)
        with self.assertRaises(AccessError):
            project.abroj_custody_move_line_ids
        self.env['project.project'].with_user(user).get_view(view_id=self.env.ref('abroj_project_dashboard.project_form_native_dashboard').id, view_type='form')
        for field, value in [('abroj_custody_journal_id', self.journal.id), ('abroj_custody_account_id', self.account.id)]:
            with self.assertRaises(AccessError), self.env.cr.savepoint():
                project.write({field: value})


@tagged('post_install', '-at_install')
class UnifiedProjectFormCase(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.view = cls.env.ref('abroj_contracting.project_form')
        cls.project_user = cls.env['res.users'].create({
            'name': 'Unified project user', 'login': 'unified_project_user',
            'group_ids': [Command.set([cls.env.ref('base.group_user').id, cls.env.ref('project.group_project_user').id])],
        })
        cls.accountant = cls.env['res.users'].create({
            'name': 'Unified accountant', 'login': 'unified_accountant',
            'group_ids': [Command.set([cls.env.ref('base.group_user').id, cls.env.ref('project.group_project_user').id, cls.env.ref('account.group_account_invoice').id])],
        })

    def _arch(self, user=None):
        model = self.env['project.project']
        if user:
            model = model.with_user(user)
        return etree.fromstring(model.get_view(view_id=self.view.id, view_type='form')['arch'].encode())

    def test_chatter_style_scope(self):
        addon = Path(__file__).resolve().parents[1]
        manifest = ast.literal_eval((addon / '__manifest__.py').read_text())
        asset = 'abroj_project_dashboard/static/src/project_form_unified.scss'
        self.assertIn(asset, manifest['assets']['web.assets_backend'])
        scss = (addon / 'static/src/project_form_unified.scss').read_text()
        for chatter_class in ('o-mail-Form-chatter', 'o-mail-ChatterContainer'):
            self.assertIn(
                f'.o_form_view.abroj_project_unified_form .{chatter_class}.o-aside', scss,
            )
        combined = self.view._get_combined_arch()
        self.assertIn('abroj_project_unified_form', combined.get('class', '').split())

    def test_menu_hidden(self):
        menu = self.env.ref('abroj_project_dashboard.menu_dashboard').with_context(active_test=False)
        self.assertFalse(menu.active)
        self.assertNotIn(menu.id, self.env['ir.ui.menu']._visible_menu_ids())

    def test_form_contents_and_order(self):
        arch = self._arch(self.accountant)
        custody_lists = arch.xpath("//field[@name='abroj_custody_move_line_ids']/list")
        self.assertEqual(len(custody_lists), 1)
        self.assertEqual(custody_lists[0].xpath('./field/@name'), [
            'date', 'move_id', 'partner_id', 'abroj_custody_description', 'debit', 'credit', 'company_currency_id',
        ])
        self.assertEqual(custody_lists[0].xpath("./field[@name='partner_id']/@string"), ['المورد / الطرف'])
        buttons = ['action_project_notes', 'action_open_abroj_custody_moves', 'action_open_abroj_vouchers',
                   'action_open_abroj_receipts', 'action_open_abroj_subcontractors', 'action_open_abroj_pending_vouchers']
        for name in buttons:
            self.assertTrue(arch.xpath("//div[@name='button_box']/button[@name=$name]", name=name), name)
        self.assertEqual([page.get('string') for page in arch.xpath('//notebook/page')], [
            'المعلومات العامة والعقد', 'بنود الميزانية', 'حركات العهدة', 'السندات',
            'مقاولو الباطن', 'الفواتير والمصروفات', 'المراحل',
            'الملاحظات', 'المكتبة', 'التقارير اليومية', 'السجلات',
        ])
        combined = self.view._get_combined_arch()
        names = set(combined.xpath('//field/@name'))
        expected = {
            'name', 'abroj_client_party_id', 'partner_id', 'company_id', 'abroj_analytic_account_id',
            'active', 'contracting_goal', 'contracting_goal_en', 'contracting_goal_ar', 'contract_value',
            'contract_vat_percent', 'contract_retention_percent', 'contract_payment_schedule',
            'contract_payment_schedule_en', 'contract_payment_schedule_ar', 'value_type',
            'contracting_start', 'contracting_end', 'duration_days', 'estimated_cost', 'total_costs',
            'materials_purchase_total', 'total_paid', 'total_received', 'remaining', 'profit',
            'abroj_expected_profit', 'abroj_progress', 'abroj_budget', 'abroj_effective_budget',
            'abroj_budget_lines_total', 'abroj_actual', 'abroj_over', 'abroj_custody_journal_id',
            'abroj_custody_account_id', 'abroj_contract_number', 'clause_line_ids', 'subcontractor_ids',
            'voucher_ids', 'project_note_ids', 'abroj_gallery_widget', 'invoice_ids', 'cost_ids',
            'abroj_daily_line_ids', 'inbox_ids', 'abroj_budget_line_ids', 'task_ids',
        }
        self.assertFalse(expected - names, expected - names)
        general = combined.xpath("//page[@name='abroj_general_info']")[0]
        for name in ('company_id', 'contracting_goal', 'abroj_custody_journal_id', 'abroj_custody_account_id'):
            self.assertTrue(general.xpath('.//field[@name=$name]', name=name), name)
            self.assertFalse(combined.xpath("//sheet/notebook/preceding-sibling::*//field[@name=$name]", name=name), name)
        for name in ('contract_value', 'contracting_start', 'contracting_end', 'value_type', 'estimated_cost'):
            fields = combined.xpath("//notebook//field[@name=$name and not(ancestor::field)]", name=name)
            self.assertEqual(len(fields), 1, name)
            self.assertTrue(general.xpath(".//field[@name=$name and not(ancestor::field)]", name=name), name)
        for name in ('contracting_goal_ar', 'contracting_goal_en', 'contract_payment_schedule_ar',
                     'contract_payment_schedule_en', 'contract_vat_percent', 'contract_retention_percent'):
            fields = combined.xpath("//field[@name=$name and not(ancestor::field)]", name=name)
            self.assertEqual(len(fields), 1, name)
            self.assertTrue(general.xpath(".//field[@name=$name and not(ancestor::field)]", name=name), name)
            self.assertIsNone(fields[0].get('readonly'), name)
        contractors = combined.xpath("//page[@name='contractors']")[0]
        self.assertEqual([child.tag for child in contractors], ['button', 'field'])
        self.assertEqual(contractors[0].get('name'), 'action_open_abroj_subcontractor_tab')
        self.assertEqual(contractors.xpath('./field/@name'), ['subcontractor_ids'])
        self.assertFalse(contractors.xpath(".//field[starts-with(@name, 'contract_') and not(ancestor::field)]"))
        summary = combined.xpath("//group[@name='abroj_short_summary']")[0]
        self.assertEqual(summary.xpath('.//field/@name'), [
            'contract_value', 'abroj_posted_received', 'abroj_posted_paid', 'abroj_contract_remaining',
            'abroj_custody_balance', 'abroj_custody_expected_balance',
        ])
        self.assertTrue(all(field.get('readonly') == '1' for field in summary.xpath('.//field')))

    def test_analytic_plans_and_access(self):
        self.env['account.analytic.plan'].create([{'name': 'Unified extra plan A'}, {'name': 'Unified extra plan B'}])
        project_model = self.env['project.project']
        self.assertTrue(any(name.startswith('x_plan') for name in project_model._fields))
        self.assertFalse(any(name.startswith('x_plan') for name in self.env['abroj.project.budget.line']._fields))
        combined = self.view._get_combined_arch()
        first_account = combined.xpath("//field[@name='account_id']")[0]
        self.assertEqual(first_account.getparent().tag, 'sheet')
        self.assertEqual(first_account.get('invisible'), '1')
        self.assertIs(first_account, combined.xpath('//sheet/*[1]')[0])

        def check_subviews(container, model):
            for field in container.xpath('.//field[@name]'):
                # A nested sub-view is checked with its own comodel below.
                if field.xpath('ancestor::*[self::list or self::form or self::kanban][parent::field]') != container.xpath('ancestor-or-self::*[self::list or self::form or self::kanban][parent::field]'):
                    continue
                name = field.get('name')
                self.assertIn(name, model._fields, (model._name, name))
                for subview in field.xpath('./list | ./form | ./kanban'):
                    comodel = model._fields[name].comodel_name
                    self.assertTrue(comodel, (model._name, name))
                    check_subviews(subview, self.env[comodel])

        for user in (self.env.ref('base.user_admin'), self.accountant, self.project_user):
            model = project_model.with_user(user)
            results = (
                model.get_view(view_id=self.view.id, view_type='form'),
                model.get_views([(self.view.id, 'form')])['views']['form'],
            )
            for result in results:
                with self.subTest(user=user.login, api='get_view' if result is results[0] else 'get_views'):
                    arch = etree.fromstring(result['arch'].encode())
                    self.assertIn('abroj_project_unified_form', arch.get('class', '').split())
                    self.assertFalse(arch.xpath("//field[starts-with(@name, 'x_plan')][ancestor::*[self::list or self::form or self::kanban][parent::field]]"))
                    self.assertFalse(arch.xpath("//field[@name='abroj_budget_line_ids']//list//field[starts-with(@name, 'x_plan')]"))
                    plan_fields = arch.xpath("//field[starts-with(@name, 'x_plan')]")
                    self.assertTrue(all(field.get('invisible') in ('1', 'True') for field in plan_fields))
                    analytic_fields = arch.xpath("//field[(@name='account_id' or @name='abroj_analytic_account_id' or @string='الحساب التحليلي') and not(ancestor::*[self::list or self::form or self::kanban][parent::field])]")
                    visible = [field for field in analytic_fields if field.get('invisible') not in ('1', 'True') and not field.xpath("ancestor::*[@invisible='1' or @invisible='True']")]
                    self.assertLessEqual(len(visible), 1)
                    check_subviews(arch, model)

        accountant_arch = self._arch(self.accountant)
        self.assertTrue(accountant_arch.xpath("//page[@name='abroj_custody_moves']"))
        user_arch = self._arch(self.project_user)
        self.assertFalse(user_arch.xpath("//page[@name='abroj_custody_moves']"))
        self.assertFalse(user_arch.xpath("//button[@name='action_open_abroj_custody_moves']"))
