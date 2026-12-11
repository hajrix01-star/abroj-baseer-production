from uuid import uuid4

from odoo import Command
from odoo.exceptions import AccessError, ValidationError
from odoo.tests.common import TransactionCase
from odoo.addons.baseer_basser_workspace.models.workspace import BASEER_WORKSPACE_TARGET_POLICY, MAX_WORKSPACE_ITEMS


class BasserWorkspaceCase(TransactionCase):
    def __init__(self, methodName='runTest'):
        super().__init__(methodName)
        # The optional module depends on this one and loads later in the registry.
        if methodName in {
            'test_basser_t00_pos_cashier_gets_pos_and_end_day_report',
            'test_basser_t01_cashier_gets_only_seeded_shortcuts_and_native_actions',
            'test_basser_t01a_accountant_gets_current_representative_petty_cash',
        }:
            self.test_tags = (self.test_tags - {'at_install'}) | {'post_install'}

    def _custody_cash_item_ids(self, role, user):
        item = self.env.ref(
            'baseer_custody_cash_check.workspace_' + role, raise_if_not_found=False,
        )
        if item and 'baseer.custody.cash.check' in self.env:
            opened = self.env['baseer.basser.workspace.section'].with_user(user).open_workspace_item(item.id)
            self.assertEqual(opened['action']['type'], 'ir.actions.client')
            self.assertEqual(opened['action']['tag'], 'baseer_ccc_dashboard')
            return {item.id}
        return set()

    def _user(self, role, company=None):
        company = company or self.env.company
        return self.env['res.users'].with_context(no_reset_password=True).create({
            'name': 'BASSER %s %s' % (role, uuid4().hex),
            'login': 'basser-%s-%s' % (role, uuid4().hex),
            'company_id': company.id,
            'company_ids': [Command.set(company.ids)],
            'baseer_access_role': role,
        })

    def test_branch_manager_pos_route_uses_existing_cashier_rights(self):
        manager = self._user('cashier')
        workspace = self.env['baseer.basser.workspace.section'].with_user(manager)
        card = self.env.ref(
            'baseer_basser_workspace.workspace_item_branch_manager_point_of_sale'
        )
        items = {item['id'] for section in workspace.get_workspace()['sections']
                 for item in section['items']}
        self.assertIn(card.id, items)
        self.assertEqual(workspace.open_workspace_item(card.id), {
            'action_id': self.env.ref('point_of_sale.action_pos_config_kanban').id,
        })
        self.assertTrue(manager.has_group('point_of_sale.group_pos_user'))
        for group in ('point_of_sale.group_pos_manager',
                      'baseer_access_roles.group_pos_cashier',
                      'account.group_account_invoice', 'base.group_system'):
            self.assertFalse(manager.has_group(group))
        for model in ('pos.order', 'pos.order.line', 'pos.session', 'pos.make.payment'):
            for operation in ('read', 'write', 'create'):
                # Odoo 19 succeeds by returning None and raises on denial.
                self.env[model].with_user(manager).check_access(operation)
        with self.assertRaises(AccessError):
            self.env['account.payment'].with_user(manager).check_access('read')
        with self.assertRaises(AccessError):
            self.env['pos.make.payment'].with_user(manager).check_access('unlink')

    def test_branch_manager_pos_route_preserves_role_and_company_gates(self):
        manager = self._user('cashier')
        card = self.env.ref(
            'baseer_basser_workspace.workspace_item_branch_manager_point_of_sale'
        )
        for role in ('accountant', 'pos_cashier'):
            with self.assertRaises(AccessError):
                self.env['baseer.basser.workspace.section'].with_user(
                    self._user(role)
                ).open_workspace_item(card.id)
        company_b = self.env['res.company'].create({'name': 'POS forbidden company'})
        with self.assertRaises(AccessError):
            self.env['baseer.basser.workspace.section'].with_user(manager).with_context(
                allowed_company_ids=[company_b.id],
            ).open_workspace_item(card.id)
        card.action_hide_from_basser()
        with self.assertRaises(AccessError):
            self.env['baseer.basser.workspace.section'].with_user(manager).open_workspace_item(card.id)
        card.action_show_in_basser()
        self.assertTrue(self.env['baseer.basser.workspace.section'].with_user(
            manager
        ).open_workspace_item(card.id))

    def test_branch_manager_role_label_is_distinct_from_pos_cashier(self):
        labels = dict(self.env['baseer.basser.workspace.section'].with_context(
            lang='en_US'
        ).fields_get(['role'])['role']['selection'])
        self.assertEqual(labels['cashier'], 'Branch Manager')
        self.assertEqual(labels['pos_cashier'], 'Cashier')

    def test_retired_hidden_target_cannot_be_reactivated_or_opened(self):
        item = self.env['baseer.basser.workspace.item'].create({
            'section_id': self.env.ref(
                'baseer_basser_workspace.workspace_section_cashier_operations'
            ).id,
            'menu_id': self.env.ref('point_of_sale.menu_point_of_sale_list').id,
            'active': False,
        })
        manager = self._user('cashier')
        with self.assertRaises(AccessError):
            self.env['baseer.basser.workspace.section'].with_user(manager).open_workspace_item(item.id)
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            item.action_show_in_basser()
        self.assertFalse(item.active)
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            item.write({'active': True})
        self.assertFalse(item.active)

    def test_basser_t00_pos_cashier_gets_pos_and_end_day_report(self):
        """Expose the POS dashboard card and the report in the sidebar."""
        cashier = self._user('pos_cashier')
        pos_menu = self.env.ref(
            'baseer_basser_workspace.menu_pos_cashier_point_of_sale_dashboard'
        )
        native_dashboard = self.env.ref('point_of_sale.action_pos_config_kanban')
        forbidden_config_list = self.env.ref('point_of_sale.menu_point_of_sale_list')

        self.assertTrue(cashier.has_group('baseer_access_roles.group_pos_cashier'))
        self.assertTrue(cashier.has_group('point_of_sale.group_pos_user'))
        self.assertFalse(cashier.has_group('baseer_access_roles.group_cashier'))
        self.assertFalse(cashier.has_group(
            'baseer_procurement_requests.group_procurement_cashier'
        ))
        self.assertIn(
            pos_menu.id,
            self.env['ir.ui.menu'].with_user(cashier)._baseer_native_visible_menu_ids(),
        )

        workspace_model = self.env['baseer.basser.workspace.section'].with_user(cashier)
        workspace = workspace_model.get_workspace()
        self.assertEqual(workspace['role'], 'pos_cashier')
        self.assertFalse(workspace['can_manage'])
        item_ids = {
            item['id']
            for section in workspace['sections']
            for item in section['items']
        }
        pos_item = self.env.ref(
            'baseer_basser_workspace.workspace_item_pos_cashier_point_of_sale'
        )
        report_item = self.env.ref('baseer_basser_workspace.workspace_item_branch_manager_end_day_report')
        report_action = self.env.ref('baseer_end_of_day.action_end_day_report')
        report_menu = self.env.ref('baseer_basser_workspace.menu_basser_end_day_report')
        self.assertEqual(report_menu.parent_id, self.env.ref('baseer_basser_workspace.menu_basser_root'))
        self.assertEqual(report_menu.action, report_action)
        menus = self.env['ir.ui.menu']
        self.assertIn(report_menu.id, menus.with_user(cashier)._visible_menu_ids())
        self.assertIn(report_menu.id, menus.with_user(self._user('owner'))._visible_menu_ids())
        manager = self._user('cashier')
        self.assertIn(report_menu.id, menus.with_user(manager)._visible_menu_ids())
        accountant = self._user('accountant')
        self.assertIn(report_menu.id, menus.with_user(accountant)._visible_menu_ids())
        reports = self.env['baseer.end.day.report']
        self.assertFalse(reports.with_user(accountant).can_view_management_summary())
        self.assertTrue(reports.with_user(self._user('owner')).can_view_management_summary())
        self.assertFalse(reports.with_user(cashier).can_view_management_summary())
        self.assertFalse(reports.with_user(manager).can_view_management_summary())
        expected = {pos_item.id} | self._custody_cash_item_ids('pos_cashier', cashier)
        self.assertSetEqual(item_ids, expected)
        self.env['baseer.end.day.report'].with_user(cashier).check_access('create')
        self.assertFalse(cashier.has_group('account.group_account_invoice'))
        with self.assertRaises(AccessError):
            workspace_model.open_workspace_item(report_item.id)
        opened = workspace_model.open_workspace_item(pos_item.id)
        self.assertEqual(opened['action_id'], native_dashboard.id)
        self.assertEqual(opened['action_id'], pos_menu.action.id)
        self.assertNotEqual(opened['action_id'], forbidden_config_list.action.id)
        self.assertIn('kanban', native_dashboard.view_mode.split(','))
        manager_workspace = workspace_model.with_user(manager)
        self.assertEqual(manager_workspace.open_workspace_item(report_item.id), {'action_id': report_action.id})
        report_item.menu_id.action = native_dashboard
        with self.assertRaises(AccessError):
            manager_workspace.open_workspace_item(report_item.id)
        with self.assertRaises(AccessError):
            workspace_model.open_workspace_item(
                self.env.ref(
                    'baseer_basser_workspace.workspace_item_cashier_procurement_requests'
                ).id,
            )

    def test_basser_t00a_upgrade_repairs_the_protected_pos_cashier_card_target(self):
        """The fixed cashier card must migrate even when its original XML is noupdate."""
        item = self.env.ref(
            'baseer_basser_workspace.workspace_item_pos_cashier_point_of_sale'
        )
        legacy_menu = self.env.ref('point_of_sale.menu_point_of_sale_list')
        dashboard_menu = self.env.ref(
            'baseer_basser_workspace.menu_pos_cashier_point_of_sale_dashboard'
        )
        # Reproduce the already-persisted, pre-policy state seen by a migration.
        # The current ORM correctly rejects creating this old target.
        item.flush_recordset(['menu_id'])
        self.env.cr.execute(
            'UPDATE baseer_basser_workspace_item SET menu_id = %s WHERE id = %s',
            (legacy_menu.id, item.id),
        )
        item.invalidate_recordset(['menu_id'])
        self.env['baseer.basser.workspace.item']._repair_pos_cashier_dashboard_target()
        self.assertEqual(item.menu_id, dashboard_menu)

    def test_basser_t01_cashier_gets_only_seeded_shortcuts_and_native_actions(self):
        cashier = self._user('cashier')
        advance_menu = self.env.ref('baseer_access_roles.menu_pos_advance_entries')
        self.assertIn(
            advance_menu.id,
            self.env['ir.ui.menu'].with_user(cashier)._baseer_native_visible_menu_ids(),
        )
        self.assertTrue(self.env['baseer.advance.entry'].with_user(cashier).check_access_rights(
            'read', raise_exception=False,
        ))
        workspace = self.env['baseer.basser.workspace.section'].with_user(cashier).get_workspace()

        self.assertEqual(workspace['role'], 'cashier')
        self.assertFalse(workspace['can_manage'])
        item_ids = {item['id'] for section in workspace['sections'] for item in section['items']}
        expected = {
            self.env.ref('baseer_basser_workspace.workspace_item_branch_manager_representative_advances').id,
            self.env.ref('baseer_basser_workspace.workspace_item_branch_manager_point_of_sale').id,
            self.env.ref('baseer_basser_workspace.workspace_item_branch_manager_end_day_report').id,
            self.env.ref('baseer_basser_workspace.workspace_item_cashier_new_procurement').id,
            self.env.ref('baseer_basser_workspace.workspace_item_cashier_procurement_requests').id,
            self.env.ref('baseer_basser_workspace.workspace_item_cashier_advances').id,
            self.env.ref('baseer_basser_workspace.workspace_item_cashier_purchase_batches').id,
            self.env.ref('baseer_basser_workspace.workspace_item_cashier_heat_calendar').id,
            self.env.ref('baseer_basser_workspace.workspace_item_cashier_daily_purchase_report').id,
        }
        expected |= self._custody_cash_item_ids('cashier', cashier)
        self.assertSetEqual(item_ids, expected)

        opened = self.env['baseer.basser.workspace.section'].with_user(cashier).open_workspace_item(
            self.env.ref('baseer_basser_workspace.workspace_item_cashier_procurement_requests').id,
        )
        # Kept from #1011: the live "Previous requests" menu is a catalog client action.
        self.assertEqual(opened['action']['type'], 'ir.actions.client')
        self.assertEqual(opened['action']['tag'], 'baseer_procurement_requests.catalog')
        self.assertEqual(opened['action']['params'], {'workspace_tab': 'recent'})
        catalog_opened = self.env['baseer.basser.workspace.section'].with_user(cashier).open_workspace_item(
            self.env.ref('baseer_basser_workspace.workspace_item_cashier_new_procurement').id,
        )
        self.assertEqual(catalog_opened['action']['type'], 'ir.actions.client')
        self.assertEqual(catalog_opened['action']['tag'], 'baseer_procurement_requests.catalog')
        heat_calendar_opened = self.env['baseer.basser.workspace.section'].with_user(
            cashier
        ).open_workspace_item(
            self.env.ref('baseer_basser_workspace.workspace_item_cashier_heat_calendar').id,
        )
        self.assertEqual(heat_calendar_opened['action']['tag'], 'action_spreadsheet_dashboard')
        self.assertEqual(
            heat_calendar_opened['action']['params']['dashboard_id'],
            self.env.ref('baseer_sales_heat_calendar.dashboard_sales_heat_calendar').id,
        )
        self.assertFalse(cashier.has_group('base.group_system'))
        self.assertFalse(cashier.has_group(
            'baseer_sales_heat_calendar.group_heat_calendar_manager'
        ))
        with self.assertRaises(AccessError):
            self.env['baseer.heat.calendar.target'].with_user(cashier).check_access('create')
        with self.assertRaises(AccessError):
            self.env['baseer.official.occasion'].with_user(cashier).check_access('create')

    def test_branch_manager_advance_review_has_no_accountant_rights(self):
        manager = self._user('cashier')
        workspace = self.env['baseer.basser.workspace.section'].with_user(manager)
        card = self.env.ref(
            'baseer_basser_workspace.workspace_item_branch_manager_representative_advances'
        )
        items = {item['id'] for section in workspace.get_workspace()['sections']
                 for item in section['items']}
        self.assertIn(card.id, items)
        self.assertEqual(workspace.open_workspace_item(card.id)['action']['tag'],
                         'baseer_procurement_requests.representative_petty_cash')
        dashboard = self.env['baseer.procurement.representative.advance'].with_user(
            manager
        ).dashboard_data()
        self.assertFalse(dashboard['can_record'])
        self.assertEqual(dashboard['payment_points'], [])
        self.assertFalse(manager.has_group(
            'baseer_procurement_requests.group_procurement_accountant'
        ))
        for operation in ('create', 'write'):
            with self.assertRaises(AccessError):
                self.env['account.move'].with_user(manager).check_access(operation)
        for role in ('pos_cashier', 'accountant'):
            other_workspace = self.env['baseer.basser.workspace.section'].with_user(
                self._user(role)
            )
            with self.assertRaises(AccessError):
                other_workspace.open_workspace_item(card.id)
        foreign = self.env['res.company'].create({'name': 'Unrelated advance company'})
        with self.assertRaises(AccessError):
            workspace.with_context(allowed_company_ids=[foreign.id]).open_workspace_item(card.id)

    def test_basser_t01a_accountant_gets_current_representative_petty_cash(self):
        accountant = self._user('accountant')
        self.assertTrue(accountant.has_group(
            'baseer_procurement_requests.group_procurement_accountant'
        ))
        workspace = self.env['baseer.basser.workspace.section'].with_user(accountant).get_workspace()
        item_ids = {item['id'] for section in workspace['sections'] for item in section['items']}
        expected = {
            self.env.ref('baseer_basser_workspace.workspace_item_accountant_purchase_batches').id,
            self.env.ref('baseer_basser_workspace.workspace_item_accountant_advances').id,
            self.env.ref(
                'baseer_basser_workspace.workspace_item_accountant_representative_petty_cash'
            ).id,
            self.env.ref('baseer_basser_workspace.workspace_item_accountant_daily_purchase_report').id,
        }
        expected |= self._custody_cash_item_ids('accountant', accountant)
        self.assertSetEqual(item_ids, expected)
        with self.assertRaises(AccessError):
            self.env['baseer.basser.workspace.section'].with_user(accountant).open_workspace_item(
                self.env.ref('baseer_basser_workspace.workspace_item_accountant_supplier_bills').id,
            )
        custody_opened = self.env['baseer.basser.workspace.section'].with_user(
            accountant
        ).open_workspace_item(
            self.env.ref('baseer_basser_workspace.workspace_item_accountant_representative_petty_cash').id,
        )
        self.assertEqual(
            custody_opened['action']['tag'],
            'baseer_procurement_requests.representative_petty_cash',
        )
        accountant_policy = BASEER_WORKSPACE_TARGET_POLICY['accountant']
        self.assertNotIn('baseer_procurement_requests.menu_procurement_custody', accountant_policy)
        self.assertNotIn('baseer_procurement_requests.menu_procurement_custody_monthly_statement', accountant_policy)
        for xmlid in (
            'workspace_item_accountant_procurement_custody',
            'workspace_item_accountant_monthly_custody_reconciliation',
        ):
            item = self.env.ref('baseer_basser_workspace.' + xmlid)
            self.assertFalse(item.active, xmlid)
            with self.assertRaises(AccessError):
                self.env['baseer.basser.workspace.section'].with_user(accountant).open_workspace_item(item.id)
            with self.assertRaises(ValidationError), self.env.cr.savepoint():
                item.write({'active': True})
            self.assertFalse(item.active, xmlid)

    def test_daily_purchase_report_role_shortcuts_are_bounded(self):
        menu = self.env.ref('baseer_purchase_daily_report.menu_daily_purchase_report')
        for role in ('cashier', 'accountant'):
            user = self._user(role)
            workspace = self.env['baseer.basser.workspace.section'].with_user(user)
            item = self.env.ref(
                'baseer_basser_workspace.workspace_item_%s_daily_purchase_report' % role
            )
            ids = {entry['id'] for section in workspace.get_workspace()['sections']
                   for entry in section['items']}
            self.assertIn(menu.id, self.env['ir.ui.menu'].with_user(user)._baseer_native_visible_menu_ids())
            self.assertIn(item.id, ids)
            self.assertEqual(workspace.open_workspace_item(item.id)['action']['tag'],
                             'baseer_purchase_daily_report.action')
        pos_cashier = self._user('pos_cashier')
        workspace = self.env['baseer.basser.workspace.section'].with_user(pos_cashier)
        with self.assertRaises(AccessError):
            workspace.open_workspace_item(
                self.env.ref('baseer_basser_workspace.workspace_item_cashier_daily_purchase_report').id
            )
        self.assertFalse(self.env.ref(
            'baseer_basser_workspace.menu_basser_daily_purchase_report', raise_if_not_found=False,
        ))
        self.assertIn(menu.id, self.env['ir.ui.menu'].with_user(self._user('owner'))._visible_menu_ids())
        self.assertEqual(menu.action, self.env.ref('baseer_purchase_daily_report.action_daily_purchase_report'))

    def test_basser_t02_configuration_cannot_expose_unapproved_or_server_actions(self):
        owner = self._user('owner')
        section = self.env.ref('baseer_basser_workspace.workspace_section_cashier_operations')
        item_model = self.env['baseer.basser.workspace.item'].with_user(owner)

        with self.assertRaises(ValidationError):
            item_model.create({
                'section_id': section.id,
                'name': 'Blocked manager catalogue',
                'menu_id': self.env.ref('baseer_procurement_requests.menu_procurement_options').id,
            })

        server_action = self.env['ir.actions.server'].create({
            'name': 'BASSER blocked server action',
            'model_id': self.env['ir.model']._get('baseer.procurement.request').id,
            'state': 'code',
            'code': 'action = {}',
        })
        policy_menu = self.env.ref('baseer_procurement_requests.menu_procurement_requests')
        policy_menu.write({'action': 'ir.actions.server,%s' % server_action.id})
        isolated_section = self.env['baseer.basser.workspace.section'].with_user(owner).create({
            'name': 'Server action validation',
            'role': 'cashier',
        })
        with self.assertRaises(ValidationError):
            item_model.create({
                'section_id': isolated_section.id,
                'name': 'Blocked server action',
                'menu_id': policy_menu.id,
            })

    def test_basser_t03_cashier_cannot_manage_and_forged_item_is_rejected(self):
        cashier = self._user('cashier')
        section_model = self.env['baseer.basser.workspace.section'].with_user(cashier)
        batch_item = self.env.ref(
            'baseer_basser_workspace.workspace_item_cashier_purchase_batches'
        )
        with self.assertRaises(AccessError):
            section_model.check_access('create')
        with self.assertRaises(AccessError):
            self.env['baseer.basser.workspace.item'].with_user(cashier).check_access('write')
        with self.assertRaises(AccessError):
            batch_item.with_user(cashier).action_hide_from_basser()
        with self.assertRaises(AccessError):
            section_model.open_workspace_item(
                self.env.ref('baseer_basser_workspace.workspace_item_accountant_purchase_batches').id,
            )

    def test_basser_t03a_system_administrator_can_open_and_manage_workspace(self):
        administrator = self.env.ref('base.user_admin')
        self.assertTrue(administrator.has_group('base.group_system'))
        self.assertFalse(administrator.baseer_access_role)

        workspace = self.env['baseer.basser.workspace.section'].with_user(administrator).get_workspace()
        self.assertEqual(workspace['role'], 'owner')
        self.assertTrue(workspace['can_manage'])
        self.env['baseer.basser.workspace.section'].with_user(administrator).check_access('write')

    def test_basser_t03b_owner_can_hide_and_restore_a_workspace_item(self):
        owner = self._user('owner')
        cashier = self._user('cashier')
        item = self.env.ref('baseer_basser_workspace.workspace_item_cashier_purchase_batches')
        self.assertTrue(item.active)

        item.with_user(owner).action_hide_from_basser()
        self.assertFalse(item.active)
        hidden_ids = {
            entry['id']
            for section in self.env['baseer.basser.workspace.section'].with_user(cashier).get_workspace()['sections']
            for entry in section['items']
        }
        self.assertNotIn(item.id, hidden_ids)

        item.with_user(owner).action_show_in_basser()
        self.assertTrue(item.active)
        restored_ids = {
            entry['id']
            for section in self.env['baseer.basser.workspace.section'].with_user(cashier).get_workspace()['sections']
            for entry in section['items']
        }
        self.assertIn(item.id, restored_ids)

    def test_basser_t03c_owner_opens_only_the_selected_section_commands(self):
        owner = self._user('owner')
        cashier = self._user('cashier')
        section = self.env.ref('baseer_basser_workspace.workspace_section_cashier_operations')

        action = section.with_user(owner).action_open_workspace_items()
        self.assertEqual(action['res_model'], 'baseer.basser.workspace.item')
        self.assertEqual(action['domain'], [('section_id', '=', section.id)])
        with self.assertRaises(AccessError):
            section.with_user(cashier).action_open_workspace_items()

    def test_basser_t04_company_scope_uses_server_active_company_only(self):
        company_a = self.env.company
        company_b = self.env['res.company'].create({
            'name': 'BASSER company B',
            'currency_id': company_a.currency_id.id,
        })
        cashier = self._user('cashier', company_a)

        forged = self.env['baseer.basser.workspace.section'].with_user(cashier).with_context(
            allowed_company_ids=[company_b.id],
        )
        with self.assertRaises(AccessError):
            forged.get_workspace()

        owner = self._user('owner', company_a)
        owner.company_ids |= company_b
        with self.assertRaises(ValidationError):
            self.env['baseer.basser.workspace.section'].with_user(owner).with_context(
                allowed_company_ids=[company_a.id],
            ).create({
                'name': 'Forbidden company scope',
                'role': 'cashier',
                'company_id': company_b.id,
            })

    def test_basser_t05_native_visibility_changes_with_role_and_policy_stays_bounded(self):
        cashier = self._user('cashier')
        menu_model = self.env['ir.ui.menu'].with_user(cashier)
        native_visible = menu_model._baseer_native_visible_menu_ids()
        request_menu = self.env.ref('baseer_procurement_requests.menu_procurement_requests')
        self.assertIn(request_menu.id, native_visible)

        cashier.write({'baseer_access_role': False})
        changed_visible = self.env['ir.ui.menu'].with_user(cashier)._baseer_native_visible_menu_ids()
        self.assertNotIn(request_menu.id, changed_visible)

        owner = self._user('owner')
        section_model = self.env['baseer.basser.workspace.section'].with_user(owner)
        item_model = self.env['baseer.basser.workspace.item'].with_user(owner)
        company = self.env.company
        count_domain = [
            ('active', '=', True), ('section_id.active', '=', True),
            ('section_id.role', '=', 'cashier'),
            '|', ('section_id.company_id', '=', False),
            ('section_id.company_id', '=', company.id),
        ]
        existing = item_model.sudo().search_count(count_domain)
        self.assertLess(existing, MAX_WORKSPACE_ITEMS)
        for sequence in range(MAX_WORKSPACE_ITEMS - existing):
            section = section_model.create({
                'name': 'Bounded cashier section %s' % sequence,
                'role': 'cashier',
                'company_id': company.id,
                'sequence': 100 + sequence,
            })
            item_model.create({
                'section_id': section.id,
                'name': 'Bounded request %s' % sequence,
                'menu_id': request_menu.id,
            })
        self.assertEqual(item_model.sudo().search_count(count_domain), MAX_WORKSPACE_ITEMS)
        overflow_section = section_model.create({
            'name': 'Over-limit cashier section',
            'role': 'cashier',
            'company_id': company.id,
        })
        with self.assertRaises(ValidationError):
            item_model.create({
                'section_id': overflow_section.id,
                'name': 'Over-limit request',
                'menu_id': request_menu.id,
            })
