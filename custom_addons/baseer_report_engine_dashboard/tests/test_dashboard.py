from odoo import Command
from odoo.exceptions import AccessError
from odoo.tests import tagged
from odoo.tests.common import TransactionCase, new_test_user


@tagged('post_install', '-at_install')
class TestDashboardRedirect(TransactionCase):
    def test_legacy_action_opens_the_native_journal_dashboard(self):
        journals = self.env['account.journal']
        old_action = self.env.ref('baseer_report_engine_dashboard.action_dashboard')
        native_action = self.env.ref('account.open_account_journal_dashboard_kanban')
        menu = self.env.ref('account.menu_board_journal_1')

        self.assertEqual(old_action.tag, 'baseer_accounting_dashboard')
        self.assertEqual(menu.action, native_action)
        self.assertFalse(self.env.ref('baseer_report_engine_dashboard.menu_dashboard', raise_if_not_found=False))
        self.assertNotIn('baseer.accounting.dashboard', self.env.registry)

        for role in ('readonly', 'user', 'manager'):
            user = new_test_user(self.env, login=f'dashboard_redirect_{role}', groups=f'account.group_account_{role}')
            with self.subTest(role=role):
                self.assertIn(menu.id, self.env['ir.ui.menu'].with_user(user).load_menus(False))
                result = journals.with_user(user).baseer_open_accounting_dashboard()
                self.assertEqual(result['id'], native_action.id)
                self.assertEqual(result['res_model'], 'account.journal')
                self.assertIn('kanban', {view_type for _view_id, view_type in result['views']})

        employee = new_test_user(self.env, login='dashboard_redirect_employee', groups='base.group_user')
        with self.assertRaises(AccessError):
            journals.with_user(employee).baseer_open_accounting_dashboard()

    def test_redirect_respects_a_restricted_native_menu(self):
        reader = new_test_user(self.env, login='dashboard_redirect_reader', groups='account.group_account_readonly')
        menu = self.env.ref('account.menu_board_journal_1')
        menu.group_ids = [Command.set(self.env.ref('account.group_account_manager').ids)]
        with self.assertRaises(AccessError):
            self.env['account.journal'].with_user(reader).baseer_open_accounting_dashboard()
