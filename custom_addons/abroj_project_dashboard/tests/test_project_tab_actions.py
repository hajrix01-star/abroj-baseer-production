from lxml import etree

from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class ProjectTabActionsCase(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.account = cls.env['account.account'].create({
            'name': 'Tab custody', 'code': 'TAB61', 'account_type': 'asset_cash',
        })
        cls.journal = cls.env['account.journal'].create({
            'name': 'Tab custody', 'code': 'TB1', 'type': 'cash',
            'default_account_id': cls.account.id, 'company_id': cls.env.company.id,
        })
        cls.project = cls.env['project.project'].create({
            'name': 'Tab project', 'abroj_custody_journal_id': cls.journal.id,
        })

    def test_actions(self):
        cases = [
            ('action_open_abroj_voucher_tab', 'abroj.contracting.voucher'),
            ('action_open_abroj_invoice_tab', 'abroj.contracting.invoice'),
            ('action_open_abroj_cost_tab', 'abroj.contracting.cost'),
            ('action_open_abroj_budget_tab', 'abroj.project.budget.line'),
            ('action_open_abroj_subcontractor_tab', 'abroj.contracting.subcontractor'),
        ]
        for method, model in cases:
            with self.subTest(method=method):
                action = getattr(self.project, method)()
                self.assertEqual(action['res_model'], model)
                self.assertEqual(action['domain'], [('project_id', '=', self.project.id)])
                self.assertEqual(action['view_mode'], 'list,form')
                self.assertEqual(action['context'], {'default_project_id': self.project.id})
        self.assertEqual(self.project.action_open_abroj_voucher_tab()['search_view_id'],
                         self.env.ref('abroj_contracting.voucher_search').id)
        action = self.project.action_open_abroj_custody_tab()
        self.assertEqual(action['res_model'], 'account.move.line')
        self.assertEqual(action['domain'], [('account_id', '=', self.account.id),
                         ('company_id', '=', self.project.company_id.id), ('parent_state', '=', 'posted')])
        self.assertEqual(action['view_mode'], 'list,form')
        self.assertEqual(action['views'], [(self.env.ref('abroj_project_dashboard.custody_move_list').id, 'list'), (False, 'form')])
        self.assertEqual(action['search_view_id'], self.env.ref('abroj_project_dashboard.custody_move_search').id)
        self.assertEqual(action['context'], {'create': False, 'edit': False, 'delete': False})
        empty = self.env['project.project'].create({'name': 'No custody account'})
        self.assertEqual(empty.action_open_abroj_custody_tab()['domain'], [('id', '=', 0)])

    def test_buttons_in_combined_project_form(self):
        view = self.env.ref('abroj_contracting.project_form')
        arch = view._get_combined_arch()
        cases = [
            ('abroj_custody_moves', 'action_open_abroj_custody_tab', 'فتح بملء الشاشة / فلترة'),
            ('vouchers', 'action_open_abroj_voucher_tab', 'فتح بملء الشاشة / فلترة'),
            ('invoices_costs', 'action_open_abroj_invoice_tab', 'فتح فواتير المقاولين بملء الشاشة / فلترة'),
            ('invoices_costs', 'action_open_abroj_cost_tab', 'فتح المصروفات بملء الشاشة / فلترة'),
            ('abroj_budget_lines', 'action_open_abroj_budget_tab', 'فتح بملء الشاشة / فلترة'),
            ('contractors', 'action_open_abroj_subcontractor_tab', 'فتح بملء الشاشة / فلترة'),
        ]
        for page, method, label in cases:
            with self.subTest(method=method):
                buttons = arch.xpath("//page[@name=$page]/button[@name=$method]", page=page, method=method)
                self.assertEqual(len(buttons), 1)
                button = buttons[0]
                self.assertEqual((button.get('type'), button.get('string'), button.get('class'), button.get('icon')),
                                 ('object', label, 'btn-secondary btn-sm mb-2', 'fa-expand'))
                self.assertFalse(button.xpath('preceding-sibling::field'))
        custody = arch.xpath("//page[@name='abroj_custody_moves']/button[@name='action_open_abroj_custody_tab']")[0]
        self.assertEqual(custody.get('groups'), 'account.group_account_readonly,account.group_account_invoice,account.group_account_manager')

    def test_custody_views(self):
        model = self.env['account.move.line']
        list_view = self.env.ref('abroj_project_dashboard.custody_move_list')
        search_view = self.env.ref('abroj_project_dashboard.custody_move_search')
        listing = etree.fromstring(model.get_view(view_id=list_view.id, view_type='list')['arch'].encode())
        search = etree.fromstring(model.get_view(view_id=search_view.id, view_type='search')['arch'].encode())
        self.assertEqual(listing.xpath('./field/@name'), ['date', 'move_id', 'partner_id', 'abroj_custody_description', 'debit', 'credit', 'balance'])
        self.assertEqual([listing.get(key) for key in ('create', 'edit', 'delete')], ['0'] * 3)
        self.assertEqual(search.xpath('./filter/@name'), ['custody_funding', 'custody_spending'])
        self.assertEqual(search.xpath('./filter/@domain'), ["[('debit', '>', 0)]", "[('credit', '>', 0)]"])
        self.assertEqual(search.xpath('./group/filter/@context'), ["{'group_by': 'partner_id'}", "{'group_by': 'date:month'}"])
