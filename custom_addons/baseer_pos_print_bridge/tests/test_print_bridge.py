import base64
import copy
import io
from urllib.parse import parse_qs, urlparse
from datetime import timedelta
from uuid import uuid4
from unittest.mock import patch
from PIL import Image

from odoo import Command, fields
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests.common import TransactionCase, tagged, new_test_user
from odoo.tools import format_amount


@tagged('post_install', '-at_install')
class TestBaseerPrintBridgeHybrid(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        cls.config = cls.env['pos.config'].create({'name': 'Hybrid print QA'})
        cls.agent = cls.env['baseer.print.agent'].create({
            'name': 'QA Windows', 'device_uid': 'hybrid-qa-windows-agent-0001',
            'allowed_company_ids': [Command.set([cls.company.id])],
        })
        cls.agent.with_context(baseer_print_internal=True).write({'state': 'online'})
        cls.receipt = cls._printer('QA Receipt', 'HYBRID-RECEIPT-01')
        cls.kitchen_a = cls._printer('QA Kitchen A', 'HYBRID-KITCHEN-A')
        cls.kitchen_b = cls._printer('QA Kitchen B', 'HYBRID-KITCHEN-B')

    @classmethod
    def _printer(cls, name, identifier):
        return cls.env['baseer.print.printer'].with_context(baseer_print_discovery=True).create({
            'name': name, 'agent_id': cls.agent.id, 'machine_identifier': identifier, 'active': True,
            'allowed_company_ids': [Command.set([cls.company.id])],
        })

    def _enable(self):
        self.config.write({'baseer_receipt_printer_id': self.receipt.id, 'baseer_receipt_copies': 2,
                           'baseer_direct_print_enabled': True})

    def setUp(self):
        super().setUp()
        self.agent.with_context(baseer_print_internal=True).write({
            'state': 'online',
            # A test may enable the native Odoo receipt path.  Keep its
            # shared Agent fixture compatible with that explicitly-tested
            # protocol instead of inheriting a version from another test.
            'agent_version': '1.4.6',
        })

    def _order(self, quantity=1):
        if not self.config.current_session_id:
            self.config.open_ui()
        product = self.env['product.template'].create({
            'name': 'Hybrid print product', 'available_in_pos': True, 'list_price': 10,
        }).product_variant_id
        return self.env['pos.order'].create({
            'company_id': self.company.id, 'session_id': self.config.current_session_id.id,
            'amount_tax': 0, 'amount_total': 10 * quantity, 'amount_paid': 0, 'amount_return': 0,
            'lines': [Command.create({'product_id': product.id, 'qty': quantity, 'price_unit': 10,
                                      'price_subtotal': 10 * quantity, 'price_subtotal_incl': 10 * quantity,
                                      'full_product_name': product.display_name})],
        })

    def test_session_sales_total_includes_refunds_and_excludes_unfinished_orders(self):
        sale = self._order(quantity=3)
        refund = self._order(quantity=-1)
        draft = self._order(quantity=5)
        cancelled = self._order(quantity=7)
        sale.write({'state': 'paid'})
        refund.write({'state': 'paid'})
        cancelled.write({'state': 'cancel'})
        session = sale.session_id
        self.assertEqual(session.baseer_session_sales_display, format_amount(self.env, 20, session.currency_id))
        draft.write({'state': 'paid'})
        self.assertEqual(session.baseer_session_sales_display, format_amount(self.env, 70, session.currency_id))
        cashier = new_test_user(self.env, login='session-sales-cashier',
                                groups='base.group_user,point_of_sale.group_pos_user')
        self.assertEqual(session.with_user(cashier).baseer_session_sales_display, format_amount(self.env, 70, session.currency_id))
        restricted_group = self.env['res.groups'].create({'name': 'Restricted session sales test'})
        cashier.write({'group_ids': [Command.link(restricted_group.id)]})
        self.env['ir.rule'].create({
            'name': 'Hide one session order for test',
            'model_id': self.env['ir.model']._get_id('pos.order'),
            'groups': [Command.link(restricted_group.id)],
            'domain_force': "[('id', '!=', %s)]" % sale.id,
        })
        session.invalidate_recordset(['baseer_session_sales_display'])
        self.assertEqual(session.baseer_session_sales_display, format_amount(self.env, 70, session.currency_id))
        self.assertEqual(session.with_user(cashier).baseer_session_sales_display, 'Unavailable')
        self.assertEqual(session.baseer_session_sales_display, format_amount(self.env, 70, session.currency_id))

        # Historical inconsistent rows must not enter another POS's total.
        other_config = self.env['pos.config'].create({'name': 'Other session sales POS'})
        self.env.cr.execute('UPDATE pos_order SET config_id = %s WHERE id = %s',
                            [other_config.id, sale.id])
        sale.invalidate_recordset(['config_id'])
        session.invalidate_recordset(['baseer_session_sales_display'])
        self.assertEqual(session.baseer_session_sales_display, format_amount(self.env, 40, session.currency_id))
        other_company = self.env['res.company'].create({'name': 'Other session sales company'})
        self.env.cr.execute('UPDATE pos_order SET config_id = %s, company_id = %s WHERE id = %s',
                            [self.config.id, other_company.id, sale.id])
        sale.invalidate_recordset(['config_id', 'company_id'])
        session.invalidate_recordset(['baseer_session_sales_display'])
        self.assertEqual(session.with_context(
            allowed_company_ids=[self.company.id, other_company.id],
        ).baseer_session_sales_display, format_amount(self.env, 40, session.currency_id))

    def test_shared_hardware_is_authorized_server_side(self):
        other_company = self.env['res.company'].create({'name': 'Unapproved print company'})
        other_payment_method = self.env['pos.payment.method'].with_company(other_company).create({
            'name': 'Other company test payment', 'company_id': other_company.id,
        })
        other_config = self.env['pos.config'].with_company(other_company).create({
            'name': 'Other POS',
            # Supplying an in-company method keeps this authorization test
            # independent from the chart-of-accounts demo fixture.
            'payment_method_ids': [Command.set(other_payment_method.ids)],
        })
        self.assertFalse(self.receipt._allows_company(other_company))
        with self.assertRaises(ValidationError):
            self.env['baseer.print.route'].with_company(other_company).create({
                'pos_config_id': other_config.id, 'pos_category_id': False, 'printer_id': self.kitchen_a.id,
            })

    def test_one_preparation_route_accepts_multiple_categories(self):
        first, second, third = self.env['pos.category'].create([
            {'name': 'Multi-route first'}, {'name': 'Multi-route second'}, {'name': 'Multi-route third'},
        ])
        route = self.env['baseer.print.route'].create({
            'pos_config_id': self.config.id, 'printer_id': self.kitchen_a.id,
            'pos_category_ids': [Command.set([first.id, second.id])],
        })
        self.assertEqual(route.pos_category_ids, first | second)
        self.assertEqual(self.env['baseer.print.route']._select_binding(self.config, first), route)
        self.assertEqual(self.env['baseer.print.route']._select_binding(self.config, second), route)
        self.assertFalse(self.env['baseer.print.route']._select_binding(self.config, third))

    def test_parent_category_does_not_implicitly_route_its_children(self):
        parent = self.env['pos.category'].create({'name': 'Parent kitchen category'})
        child = self.env['pos.category'].create({
            'name': 'Child kitchen category', 'parent_id': parent.id,
        })
        self.env['baseer.print.route'].create({
            'pos_config_id': self.config.id, 'printer_id': self.kitchen_a.id,
            'pos_category_ids': [Command.link(parent.id)],
        })
        self.assertFalse(self.env['baseer.print.route']._select_binding(self.config, child))

    def test_default_route_handles_only_categories_without_an_explicit_route(self):
        explicit = self.env['pos.category'].create({'name': 'Explicit kitchen category'})
        other = self.env['pos.category'].create({'name': 'Default kitchen category'})
        explicit_route = self.env['baseer.print.route'].create({
            'pos_config_id': self.config.id, 'printer_id': self.kitchen_a.id,
            'pos_category_ids': [Command.link(explicit.id)],
        })
        default_route = self.env['baseer.print.route'].create({
            'pos_config_id': self.config.id, 'printer_id': self.kitchen_b.id,
        })
        self.assertEqual(self.env['baseer.print.route']._select_binding(self.config, explicit), explicit_route)
        self.assertEqual(self.env['baseer.print.route']._select_binding(self.config, other), default_route)

    def test_preparation_category_can_belong_to_two_printers(self):
        category = self.env['pos.category'].create({'name': 'Shared preparation category'})
        first = self.env['baseer.print.route'].create({
            'pos_config_id': self.config.id, 'printer_id': self.kitchen_a.id,
            'pos_category_ids': [Command.link(category.id)],
        })
        second = self.env['baseer.print.route'].create({
            'pos_config_id': self.config.id, 'printer_id': self.kitchen_b.id,
            'pos_category_ids': [Command.link(category.id)],
        })
        self.assertEqual(set((first | second).mapped('printer_id').ids),
                         {self.kitchen_a.id, self.kitchen_b.id})

    def test_only_one_active_default_preparation_route_is_allowed(self):
        self.env['baseer.print.route'].create({
            'pos_config_id': self.config.id, 'printer_id': self.kitchen_a.id,
        })
        with self.assertRaises(ValidationError):
            self.env['baseer.print.route'].create({
                'pos_config_id': self.config.id, 'printer_id': self.kitchen_b.id,
            })

    def test_upgrade_backfills_a_legacy_single_category_route_idempotently(self):
        category = self.env['pos.category'].create({'name': 'Legacy kitchen category'})
        route = self.env['baseer.print.route'].create({
            'pos_config_id': self.config.id, 'printer_id': self.kitchen_a.id,
        })
        self.env.cr.execute(
            'UPDATE baseer_print_route SET pos_category_id = %s WHERE id = %s', [category.id, route.id],
        )
        route.invalidate_recordset(['pos_category_id', 'pos_category_ids'])
        self.assertFalse(route.pos_category_ids)

        self.env['baseer.print.route'].init()
        route.invalidate_recordset(['pos_category_id', 'pos_category_ids'])
        self.assertEqual(route.pos_category_ids, category)
        self.assertFalse(route.pos_category_id)

        self.env['baseer.print.route'].init()
        route.invalidate_recordset(['pos_category_id', 'pos_category_ids'])
        self.assertEqual(route.pos_category_ids, category)
        self.assertFalse(route.pos_category_id)

    def test_clearing_migrated_categories_makes_a_true_default_route(self):
        category = self.env['pos.category'].create({'name': 'Cleared historic category'})
        legacy_route = self.env['baseer.print.route'].create({
            'pos_config_id': self.config.id, 'printer_id': self.kitchen_a.id,
        })
        self.env.cr.execute(
            'UPDATE baseer_print_route SET pos_category_id = %s WHERE id = %s', [category.id, legacy_route.id],
        )
        self.env['baseer.print.route'].init()
        legacy_route.invalidate_recordset(['pos_category_id', 'pos_category_ids'])
        legacy_route.write({'pos_category_ids': [Command.clear()]})
        self.assertFalse(legacy_route._routing_categories())

        self.env['baseer.print.route'].init()
        legacy_route.invalidate_recordset(['pos_category_id', 'pos_category_ids'])
        self.assertFalse(legacy_route.pos_category_ids)
        self.assertFalse(legacy_route.pos_category_id)

        explicit_route = self.env['baseer.print.route'].create({
            'pos_config_id': self.config.id, 'printer_id': self.kitchen_b.id,
            'pos_category_ids': [Command.link(category.id)],
        })
        self.assertEqual(self.env['baseer.print.route']._select_binding(self.config, category), explicit_route)
        with self.assertRaises(ValidationError):
            self.env['baseer.print.route'].create({
                'pos_config_id': self.config.id, 'printer_id': self.kitchen_b.id,
            })

    def test_upgrade_preflight_accepts_category_on_distinct_printers(self):
        category = self.env['pos.category'].create({'name': 'Historic overlapping category'})
        self.env['baseer.print.route'].create({
            'pos_config_id': self.config.id, 'printer_id': self.kitchen_a.id,
            'pos_category_ids': [Command.link(category.id)],
        })
        duplicate = self.env['baseer.print.route'].create({
            'pos_config_id': self.config.id, 'printer_id': self.kitchen_b.id,
            'pos_category_ids': [Command.link(category.id)],
        })
        self.env['baseer.print.route'].init()
        duplicate.invalidate_recordset(['pos_category_ids'])
        self.assertIn(category, duplicate.pos_category_ids)

    def test_upgrade_preflight_rejects_historic_default_overlap(self):
        self.env['baseer.print.route'].create({
            'pos_config_id': self.config.id, 'printer_id': self.kitchen_a.id,
        })
        duplicate = self.env['baseer.print.route'].create({
            'pos_config_id': self.config.id, 'printer_id': self.kitchen_b.id, 'active': False,
        })
        self.env.cr.execute('UPDATE baseer_print_route SET active = TRUE WHERE id = %s', [duplicate.id])
        with self.assertRaises(ValidationError):
            self.env['baseer.print.route'].init()

    def test_pos_payload_flattens_multiple_route_categories(self):
        first, second = self.env['pos.category'].create([
            {'name': 'Payload category first'}, {'name': 'Payload category second'},
        ])
        self.env['baseer.print.route'].create({
            'pos_config_id': self.config.id, 'printer_id': self.kitchen_a.id,
            'pos_category_ids': [Command.set([first.id, second.id])],
        })
        payload = self.config._baseer_preparation_bindings_payload()
        self.assertEqual({row['category_id'] for row in payload}, {first.id, second.id})
        self.assertEqual({row['category_name'] for row in payload}, {first.display_name, second.display_name})
        self.assertTrue(all(set(row) == {'category_id', 'category_name'} for row in payload))

    def test_route_printer_test_creates_no_order_or_payment(self):
        route = self.env['baseer.print.route'].create({
            'pos_config_id': self.config.id, 'printer_id': self.kitchen_a.id,
        })
        before_orders = self.env['pos.order'].search_count([])
        before_payments = self.env['pos.payment'].search_count([])
        result = route.action_test_preparation_printer()
        job = self.env['baseer.print.job'].browse(result['res_id'])
        self.assertEqual(job.ticket_type, 'test')
        self.assertEqual(job.printer_id, self.kitchen_a)
        self.assertEqual(job.pos_config_id, self.config)
        self.assertEqual(self.env['pos.order'].search_count([]), before_orders)
        self.assertEqual(self.env['pos.payment'].search_count([]), before_payments)

    def test_route_printer_test_rejects_an_inactive_or_unauthorized_printer(self):
        route = self.env['baseer.print.route'].create({
            'pos_config_id': self.config.id, 'printer_id': self.kitchen_a.id,
        })
        self.kitchen_a.write({'active': False})
        with self.assertRaises(ValidationError):
            route.action_test_preparation_printer()

        other_company = self.env['res.company'].create({'name': 'Unauthorized test company'})
        self.agent.write({'allowed_company_ids': [Command.set([self.company.id, other_company.id])]})
        self.kitchen_a.write({
            'active': True, 'allowed_company_ids': [Command.set([other_company.id])],
        })
        with self.assertRaises(ValidationError):
            route.action_test_preparation_printer()

    def test_guided_setup_configures_one_printer_and_one_default_kitchen_route(self):
        self.company.country_id = self.env.ref('base.us')
        wizard = self.env['baseer.print.setup.wizard'].with_context(
            baseer_pos_config_id=self.config.id,
        ).create({
            'pos_config_id': self.config.id,
            'agent_id': self.agent.id,
            'receipt_printer_id': self.receipt.id,
            'create_default_kitchen_route': True,
        })
        result = wizard.action_apply_and_test()
        self.config.invalidate_recordset()
        self.assertTrue(self.config.baseer_direct_print_enabled)
        self.assertTrue(self.config.baseer_native_receipt_enabled)
        self.assertEqual(self.config.baseer_receipt_printer_id, self.receipt)
        route = self.env['baseer.print.route'].search([
            ('pos_config_id', '=', self.config.id), ('pos_category_id', '=', False), ('active', '=', True),
        ])
        self.assertEqual(len(route), 1)
        self.assertEqual(route.printer_id, self.receipt)
        self.assertEqual(result['res_model'], 'baseer.print.job')

    def test_guided_setup_keeps_a_multi_category_route_when_creating_default(self):
        self.company.country_id = self.env.ref('base.us')
        category = self.env['pos.category'].create({'name': 'Guided setup category'})
        category_route = self.env['baseer.print.route'].create({
            'pos_config_id': self.config.id, 'printer_id': self.kitchen_a.id,
            'copies': 3, 'priority': 17,
            'pos_category_ids': [Command.link(category.id)],
        })
        wizard = self.env['baseer.print.setup.wizard'].with_context(
            baseer_pos_config_id=self.config.id,
        ).create({
            'pos_config_id': self.config.id,
            'agent_id': self.agent.id,
            'receipt_printer_id': self.receipt.id,
            'create_default_kitchen_route': True,
        })
        wizard.action_apply_and_test()
        category_route.invalidate_recordset()
        self.assertEqual(category_route.printer_id, self.kitchen_a)
        self.assertEqual(category_route.copies, 3)
        self.assertEqual(category_route.priority, 17)
        default_route = self.env['baseer.print.route'].search([
            ('pos_config_id', '=', self.config.id), ('ticket_type', '=', 'preparation'),
            ('pos_category_ids', '=', False),
        ])
        self.assertEqual(len(default_route), 1)
        self.assertEqual(default_route.printer_id, self.receipt)

    def test_guided_setup_reuses_one_existing_computer_for_another_pos(self):
        self.company.country_id = self.env.ref('base.us')
        other_config = self.env['pos.config'].create({'name': 'Second cashier'})
        before_agents = self.env['baseer.print.agent'].search_count([])
        wizard = self.env['baseer.print.setup.wizard'].with_context(
            baseer_pos_config_id=other_config.id,
        ).create({
            'pos_config_id': other_config.id,
            'setup_mode': 'existing',
            'agent_id': self.agent.id,
            'receipt_printer_id': self.receipt.id,
            'create_default_kitchen_route': False,
        })
        result = wizard.action_apply_and_test()
        other_config.invalidate_recordset()
        self.assertEqual(self.env['baseer.print.agent'].search_count([]), before_agents)
        self.assertFalse(wizard.pairing_code)
        self.assertEqual(other_config.baseer_receipt_printer_id, self.receipt)
        self.assertEqual(result['res_model'], 'baseer.print.job')

    def test_company_primary_agent_is_the_only_pos_printer_source(self):
        self.company.write({'baseer_primary_print_agent_id': self.agent.id})
        self.config.invalidate_recordset()
        self.assertEqual(self.config.baseer_effective_print_agent_id, self.agent)
        self.config.write({
            'baseer_direct_print_enabled': True,
            'baseer_receipt_printer_id': self.receipt.id,
        })

        other_agent = self.env['baseer.print.agent'].create({
            'name': 'Other Windows', 'device_uid': 'hybrid-qa-other-windows-0001',
            'allowed_company_ids': [Command.set([self.company.id])],
        })
        other_agent.with_context(baseer_print_internal=True).write({'state': 'online'})
        other_printer = self.env['baseer.print.printer'].with_context(
            baseer_print_discovery=True,
        ).create({
            'name': 'Other receipt printer', 'agent_id': other_agent.id,
            'machine_identifier': 'HYBRID-OTHER-RECEIPT-01', 'paper_width': '80',
            'active': True, 'allowed_company_ids': [Command.set([self.company.id])],
        })
        with self.assertRaises(ValidationError):
            self.config.write({'baseer_receipt_printer_id': other_printer.id})

    def test_print_configuration_is_a_native_full_width_tab(self):
        view = self.env.ref('baseer_pos_print_bridge.view_pos_config_form_direct_print')
        self.assertIn('name="baseer_printing"', view.arch_db)
        self.assertIn('Printer settings', view.arch_db)
        self.assertIn('Copies and receipt layout', view.arch_db)
        self.assertIn('Print customization', view.arch_db)
        self.assertIn('name="pos_category_ids"', view.arch_db)
        self.assertIn('action_test_preparation_printer', view.arch_db)
        self.assertNotIn('name="pos_category_id"', view.arch_db)
        self.assertNotIn('action_baseer_open_guided_print_setup', view.arch_db)

    def test_guided_setup_selects_the_only_safe_receipt_printer(self):
        agent = self.env['baseer.print.agent'].create({
            'name': 'Single-printer Windows',
            'device_uid': 'hybrid-qa-single-printer-agent-0001',
            'allowed_company_ids': [Command.set([self.company.id])],
        })
        agent.with_context(baseer_print_internal=True).write({'state': 'online'})
        printer = self.env['baseer.print.printer'].with_context(
            baseer_print_discovery=True,
        ).create({
            'name': 'Single receipt printer',
            'agent_id': agent.id,
            'machine_identifier': 'HYBRID-SINGLE-RECEIPT-01',
            'paper_width': '80',
            'active': True,
            'allowed_company_ids': [Command.set([self.company.id])],
        })
        wizard = self.env['baseer.print.setup.wizard'].new({
            'pos_config_id': self.config.id,
            'agent_id': agent.id,
        })

        wizard._onchange_agent_id()

        self.assertEqual(wizard.receipt_printer_id, printer)

    def test_guided_setup_does_not_guess_between_multiple_receipt_printers(self):
        wizard = self.env['baseer.print.setup.wizard'].new({
            'pos_config_id': self.config.id,
            'agent_id': self.agent.id,
        })

        wizard._onchange_agent_id()

        self.assertFalse(wizard.receipt_printer_id)

    def test_guided_setup_rejects_missing_saudi_vat_before_applying(self):
        self.company.write({'country_id': self.env.ref('base.sa').id, 'vat': False})
        wizard = self.env['baseer.print.setup.wizard'].create({
            'pos_config_id': self.config.id, 'agent_id': self.agent.id,
            'receipt_printer_id': self.receipt.id,
        })
        with self.assertRaisesRegex(ValidationError, 'VAT'):
            wizard.action_apply_and_test()
        self.assertFalse(self.config.baseer_direct_print_enabled)

    def test_simple_setup_pairs_with_the_windows_identity_without_manual_device_entry(self):
        self.env['ir.config_parameter'].sudo().set_param('web.base.url', 'https://qa.example.test')
        wizard = self.env['baseer.print.setup.wizard'].with_context(
            baseer_pos_config_id=self.config.id,
        ).create({'pos_config_id': self.config.id, 'setup_mode': 'new'})
        wizard.action_start_pairing()
        pending_agent = wizard.agent_id
        self.assertTrue(pending_agent.device_uid.startswith('PENDING-'))
        self.assertTrue(wizard.pairing_code)

        paired, _token = self.env['baseer.print.agent']._pair_device(
            wizard.pairing_code, 'BASEER-SIMPLE-SETUP-01', '1.5.10',
        )
        self.assertEqual(paired, pending_agent)
        self.assertEqual(pending_agent.device_uid, 'BASEER-SIMPLE-SETUP-01')
        self.assertEqual(pending_agent.name, 'BASEER-SIMPLE-SETUP-01')
        self.assertEqual(pending_agent.state, 'online')

    def test_simple_setup_rejects_a_windows_identity_that_is_already_registered(self):
        self.env['ir.config_parameter'].sudo().set_param('web.base.url', 'https://qa.example.test')
        wizard = self.env['baseer.print.setup.wizard'].with_context(
            baseer_pos_config_id=self.config.id,
        ).create({'pos_config_id': self.config.id, 'setup_mode': 'new'})
        wizard.action_start_pairing()
        result = self.env['baseer.print.agent']._pair_device(
            wizard.pairing_code, self.agent.device_uid, '1.5.10',
        )
        wizard.agent_id.invalidate_recordset()
        self.assertFalse(result)
        self.assertTrue(wizard.agent_id.device_uid.startswith('PENDING-'))

    def test_existing_computer_choice_cannot_create_a_pairing_code(self):
        self.env['ir.config_parameter'].sudo().set_param('web.base.url', 'https://qa.example.test')
        wizard = self.env['baseer.print.setup.wizard'].create({
            'pos_config_id': self.config.id,
            'setup_mode': 'existing',
            'agent_id': self.agent.id,
        })
        with self.assertRaises(UserError):
            wizard.action_start_pairing()
        self.assertFalse(wizard.pairing_code)

    def test_native_bootstrap_keeps_all_fields_semantics(self):
        requested = self.config._load_pos_data_fields(self.config)
        data = self.config.read(requested)[0]
        for name in ('currency_id', 'company_id', 'pricelist_id', 'baseer_direct_print_enabled'):
            self.assertIn(name, data)

    def test_pos_user_bootstrap_never_reads_admin_kitchen_routes(self):
        """A POS-only cashier gets category metadata, never print routes."""
        category = self.env['pos.category'].create({'name': 'Cashier kitchen category'})
        self.env['baseer.print.route'].create({
            'pos_config_id': self.config.id,
            'printer_id': self.kitchen_a.id,
            'pos_category_id': category.id,
        })
        cashier = self.env['res.users'].with_context(no_reset_password=True).create({
            'name': 'POS bootstrap cashier',
            'login': 'pos-bootstrap-cashier-%s' % uuid4().hex,
            'company_id': self.company.id,
            'company_ids': [Command.set(self.company.ids)],
            'group_ids': [Command.set([
                self.env.ref('base.group_user').id,
                self.env.ref('point_of_sale.group_pos_user').id,
            ])],
        })
        config = self.config.with_user(cashier)
        requested = config._load_pos_data_fields(config)
        for field_name in (
            'baseer_effective_print_agent_id',
            'baseer_print_hardware_status',
            'baseer_receipt_printer_id',
            'baseer_receipt_copies',
            'baseer_print_session_close_report',
            'baseer_preparation_binding_ids',
            'minimal_employee_ids',
            'basic_employee_ids',
            'advanced_employee_ids',
        ):
            self.assertNotIn(field_name, requested)
        if not self.config.current_session_id:
            self.config.open_ui()
        payload = self.config.current_session_id.with_user(cashier).load_data([])
        self.assertTrue(payload['pos.config'])
        self.assertEqual(payload['pos.config'][0]['baseer_preparation_bindings'], [{
            'category_id': category.id,
            'category_name': category.display_name,
        }])

    def test_payment_never_invokes_legacy_receipt_generator(self):
        self._enable()
        # Historical false values may remain in the DB, but cannot opt out of
        # the original Odoo receipt image or re-enable agent-side templates.
        self.config.baseer_native_receipt_enabled = False
        order = self._order()
        order.amount_paid = order.amount_total
        Job = type(self.env['baseer.print.job'])
        with patch.object(Job, '_enqueue_receipt', side_effect=AssertionError('Legacy generator called')) as legacy:
            order.action_pos_order_paid()
            legacy.assert_not_called()
        self.assertEqual(order.state, 'paid')
        self.assertFalse(self.env['baseer.print.job'].search([
            ('source_order_id', '=', order.id), ('ticket_type', '=', 'receipt'),
        ]))

    def test_native_receipt_accepts_native_paid_posted_and_refund_orders(self):
        self._enable()
        self.config.baseer_native_receipt_enabled = True
        self.company.country_id = self.env.ref('base.us')
        image = self._native_receipt_sample()
        # Odoo 19 invoices are represented by account_move, never by an
        # 'invoiced' order state. Native final states remain paid / done.
        for state, refund in [('paid', False), ('done', False), ('paid', True), ('done', True)]:
            order = self._order(-1 if refund else 1)
            order.write({'state': state, 'is_refund': refund})
            result = order.baseer_enqueue_native_receipt(image)
            self.assertTrue(result['job_id'])
            self.assertEqual(order.state, state)

    def test_end_of_day_uses_existing_agent_raster_without_pos_order(self):
        jobs = self.env['baseer.print.job']
        image = self._native_receipt_sample()
        raw, width, height, digest = jobs._validated_native_receipt_image(image)
        job = jobs._create_once({
            'company_id': self.company.id,
            'agent_id': self.agent.id,
            'printer_id': self.receipt.id,
            'ticket_type': 'end_of_day',
            'available_at': fields.Datetime.now() - timedelta(hours=1),
            'payload': {
                'schema': 4,
                'document_kind': 'end_of_day_item',
                'printer': {'machine_identifier': self.receipt.machine_identifier, 'paper_width': '80', 'copies': 1},
                'receipt_image': {'sha256': digest, 'width': width, 'height': height, 'format': 'jpeg'},
                'end_day_report_id': 123,
                'end_day_line_id': 456,
            },
            'receipt_image': base64.b64encode(raw),
            'receipt_image_sha256': digest,
            'idempotency_key': jobs._canonical_key('end-of-day-test', 123, 456),
        })
        self.agent.with_context(baseer_print_internal=True).write({'agent_version': '1.3.9'})
        self.assertFalse(jobs._claim_for_agent(self.agent))
        self.agent.with_context(baseer_print_internal=True).write({'agent_version': '1.4.0'})
        claim = jobs._claim_for_agent(self.agent)
        self.assertEqual(claim['id'], job.id)
        self.assertEqual(claim['payload']['ticket_type'], 'receipt')
        self.assertEqual(claim['payload']['schema'], 4)
        self.assertEqual(claim['payload']['document_kind'], 'end_of_day_item')
        self.assertEqual(base64.b64decode(claim['payload']['receipt_image']['base64']), raw)
        self.assertNotIn('end_day_report_id', claim['payload'])
        job._complete_for_agent(self.agent, claim['lease_token'])
        self.assertEqual(job.state, 'done')
        self.assertFalse(job.source_order_id or job.source_session_id or job.paper_confirmed_at)

    def test_native_receipt_missing_vat_keeps_paid_order(self):
        self._enable()
        self.config.baseer_native_receipt_enabled = True
        self.company.write({'country_id': self.env.ref('base.sa').id, 'vat': False})
        order = self._order()
        order.state = 'paid'
        with self.assertRaisesRegex(ValidationError, 'VAT'):
            order.baseer_enqueue_native_receipt(self._native_receipt_sample())
        self.assertEqual(order.state, 'paid')
        self.assertFalse(order.nb_print)

    def test_kitchen_quantity_excludes_only_accepted_silent_allowance(self):
        self._enable()
        order = self._order(1)
        State = self.env['baseer.print.preparation.state']
        # Unit seam does not require the optional substitution addon installed.
        class SilentLine:
            _fields = {'baseer_substitution_silent_quantity': True}
            baseer_substitution_silent_quantity = 1
            qty = 1
        line = SilentLine()
        line.order_id = order
        line.product_id = order.lines.product_id
        self.assertEqual(State._kitchen_quantity(line), 0)
        line.qty = 3
        self.assertEqual(State._kitchen_quantity(line), 2)
        self.assertEqual(State._kitchen_quantity(order.lines), 1)

    def test_silent_allowance_never_creates_ticket_but_later_increment_does(self):
        self._enable()
        self.env['baseer.print.route'].create({
            'pos_config_id': self.config.id, 'printer_id': self.kitchen_a.id,
            'pos_category_id': False,
        })
        order = self._order(1)
        State = self.env['baseer.print.preparation.state']
        with patch.object(type(State), '_kitchen_quantity', lambda model, line: max(0, line.qty - 1)):
            silent = State._enqueue_order(order, str(uuid4()))
            self.assertFalse(silent['job_ids'])
            self.assertFalse(silent['event_ids'])
            self.assertFalse(State.search([('order_id', '=', order.id)]))
            order.lines.qty = 3
            action = State._normalize_action({
                'action_uuid': str(uuid4()), 'action_type': 'send', 'lines': [{
                    'line_uuid': order.lines.uuid, 'expected_quantity': 0,
                    'new_quantity': 2, 'reason_code': '', 'reason_note': '',
                }],
            })
            added = State._apply_action(order, action)
            self.assertTrue(added['job_ids'])
            self.assertEqual(State.search([('order_id', '=', order.id)]).quantity, 2)

    def test_discount_lines_never_reach_kitchen_even_with_a_route(self):
        if 'baseer_global_discount_line' not in self.env['pos.order.line']._fields:
            self.skipTest('Global discount addon is not installed')
        self._enable()
        category = self.env['pos.category'].create({'name': 'Discount route QA'})
        self.env['baseer.print.route'].create({
            'pos_config_id': self.config.id, 'printer_id': self.kitchen_a.id,
            'pos_category_ids': [Command.set(category.ids)],
        })
        order = self._order(1)
        normal = order.lines
        normal.product_id.product_tmpl_id.pos_categ_ids = [Command.set(category.ids)]
        discount = self.env['pos.order.line'].create({
            'order_id': order.id, 'product_id': normal.product_id.id, 'qty': 1,
            'price_unit': -2, 'price_subtotal': -2, 'price_subtotal_incl': -2,
        })
        # Set the server-owned marker without depending on the optional addon's private token.
        self.env.cr.execute('UPDATE pos_order_line SET baseer_global_discount_line = TRUE WHERE id = %s', [discount.id])
        discount.invalidate_recordset(['baseer_global_discount_line'])
        State = self.env['baseer.print.preparation.state']
        self.assertEqual(State._kitchen_quantity(discount), 0)
        self.assertEqual(State._kitchen_quantity(normal), 1)
        action = State._normalize_action({
            'action_uuid': str(uuid4()), 'action_type': 'send_before_payment', 'lines': [
                {'line_uuid': line.uuid, 'expected_quantity': 0, 'new_quantity': 1}
                for line in (normal | discount)
            ],
        })
        result = State._apply_action(order, action)
        states = State.search([('order_id', '=', order.id)])
        self.assertTrue(result['job_ids'])
        self.assertEqual(states.mapped('line_uuid'), [normal.uuid])
        self.assertIn(discount, order.lines)

    def test_native_discount_product_never_reaches_kitchen(self):
        if 'discount_product_id' not in self.config._fields:
            self.skipTest('Native POS discount addon is not installed')
        self._enable()
        category = self.env['pos.category'].create({'name': 'Native discount route QA'})
        self.env['baseer.print.route'].create({
            'pos_config_id': self.config.id, 'printer_id': self.kitchen_a.id,
            'pos_category_ids': [Command.set(category.ids)],
        })
        order = self._order(1)
        normal = order.lines
        normal.product_id.product_tmpl_id.pos_categ_ids = [Command.set(category.ids)]
        product = self.env['product.product'].create({
            'name': 'Native discount QA', 'type': 'service', 'available_in_pos': True,
            'pos_categ_ids': [Command.set(category.ids)],
        })
        self.config.discount_product_id = product
        discount = self.env['pos.order.line'].create({
            'order_id': order.id, 'product_id': product.id, 'qty': 1,
            'price_unit': -2, 'price_subtotal': -2, 'price_subtotal_incl': -2,
        })
        State = self.env['baseer.print.preparation.state']
        self.assertEqual(State._kitchen_quantity(discount), 0)
        action = State._normalize_action({
            'action_uuid': str(uuid4()), 'action_type': 'send_before_payment', 'lines': [
                {'line_uuid': line.uuid, 'expected_quantity': 0, 'new_quantity': 1}
                for line in (normal | discount)
            ],
        })
        self.assertTrue(State._apply_action(order, action)['job_ids'])
        self.assertEqual(State.search([('order_id', '=', order.id)]).mapped('line_uuid'), [normal.uuid])

    def test_receipt_is_config_owned_not_a_route(self):
        self._enable()
        self.company.country_id = self.env.ref('base.us')
        order = self._order(); order.write({'state': 'paid'})
        result = order.baseer_enqueue_native_receipt(self._native_receipt_sample())
        job = self.env['baseer.print.job'].browse(result['job_id'])
        self.assertEqual(job.printer_id, self.receipt)
        self.assertEqual(job.pos_config_id, self.config)
        self.assertEqual(job.payload['printer']['copies'], 2)
        self.assertEqual(job.payload['schema'], 4)
        self.assertTrue(job.receipt_image_sha256)
        self.assertNotIn('receipt', job.payload)
        self.assertFalse(job.route_id)

    def test_customer_receipt_image_never_recomputes_discount_tax_payment_or_change(self):
        self._enable()
        self.company.country_id = self.env.ref('base.us')
        self.config.baseer_native_receipt_enabled = False
        order = self._order(2)
        order.lines.write({
            'discount': 25,
            'price_subtotal': 15,
            'price_subtotal_incl': 17.25,
        })
        order.write({
            'state': 'paid', 'amount_total': 17.25, 'amount_tax': 2.25,
            'amount_paid': 20, 'amount_return': 2.75,
        })
        method = self.config.payment_method_ids[:1]
        self.assertTrue(method)
        self.env['pos.payment'].create({
            'pos_order_id': order.id, 'payment_method_id': method.id, 'amount': 20,
        })
        self.env['pos.payment'].create({
            'pos_order_id': order.id, 'payment_method_id': method.id,
            'amount': -2.75, 'is_change': True,
        })
        Job = self.env['baseer.print.job']
        image = self._native_receipt_sample()
        first = order.baseer_enqueue_native_receipt(image)
        self.assertEqual(first, order.baseer_enqueue_native_receipt(image))
        job = Job.browse(first['job_id'])
        self.assertEqual(job.ticket_type, 'receipt')
        self.assertEqual(job.payload['schema'], 4)
        self.assertEqual(job.receipt_image, image.encode())
        self.assertNotIn('receipt', job.payload)
        self.assertFalse(job.payload.get('lines'))
        self.assertEqual(order.lines.discount, 25)
        self.assertEqual(order.lines.price_subtotal, 15)
        self.assertEqual(order.lines.price_subtotal_incl, 17.25)
        self.assertEqual((order.amount_total, order.amount_tax, order.amount_paid, order.amount_return),
                         (17.25, 2.25, 20, 2.75))
        self.assertEqual(sorted(order.payment_ids.mapped('amount')), [-2.75, 20])
        with self.assertRaises(ValidationError):
            Job._enqueue_receipt(order)

    def test_original_receipt_keeps_rounding_inside_odoo_for_both_directions(self):
        self._enable()
        self.company.country_id = self.env.ref('base.us')
        for total in (23.05, 22.95):
            with self.subTest(total=total):
                order = self._order(2)
                order.write({'state': 'paid', 'amount_tax': 3, 'amount_total': total})
                result = order.baseer_enqueue_native_receipt(self._native_receipt_sample())
                job = self.env['baseer.print.job'].browse(result['job_id'])
                self.assertEqual(job.payload['schema'], 4)
                self.assertNotIn('receipt', job.payload)
                self.assertEqual(order.amount_total, total)
                self.assertEqual(order.amount_tax, 3)
                self.assertEqual(order.lines.price_subtotal, 20)
                with self.assertRaises(ValidationError):
                    self.env['baseer.print.job']._enqueue_receipt(order)

    def _native_receipt_sample(self, color='white', size=(300, 400)):
        output = io.BytesIO()
        Image.new('RGB', size, color).save(output, format='JPEG')
        return base64.b64encode(output.getvalue()).decode('ascii')

    def _native_receipt_cashier(self):
        values = {
            'name': 'Receipt access cashier', 'login': 'receipt-cashier-%s' % uuid4().hex,
            'company_id': self.company.id, 'company_ids': [Command.set(self.company.ids)],
        }
        if 'baseer_access_role' in self.env['res.users']._fields:
            values['baseer_access_role'] = 'pos_cashier'
            values['baseer_restrict_pos_history'] = True
        else:
            values['group_ids'] = [Command.set([
                self.env.ref('base.group_user').id,
                self.env.ref('point_of_sale.group_pos_user').id,
            ])]
        return self.env['res.users'].with_context(no_reset_password=True).create(values)

    def _cashier_native_receipt_order(self, state='paid'):
        self.company.country_id = self.env.ref('base.us')
        self._enable()
        self.config.baseer_native_receipt_enabled = True
        cashier = self._native_receipt_cashier()
        order = self._order()
        order.write({'state': state, 'user_id': cashier.id, 'amount_paid': order.amount_total})
        return cashier, order

    def test_unpaid_bill_uses_cashier_queue_and_keeps_draft_editable(self):
        self.config.module_pos_restaurant = True
        self._enable()
        order = self._order()
        cashier = self._native_receipt_cashier()
        order.user_id = cashier
        order.session_id.write({'state': 'opened', 'user_id': cashier.id})
        session = order.session_id.with_user(cashier)
        image = self._native_receipt_sample()
        first = session.baseer_enqueue_draft_bill(order.uuid, str(uuid4()), image)
        self.assertEqual(session.baseer_enqueue_draft_bill(order.uuid, str(uuid4()), image)['job_id'], first['job_id'])
        Job = self.env['baseer.print.job']
        job = Job.browse(first['job_id'])
        self.assertEqual(job.ticket_type, 'draft_bill')
        self.assertEqual(job.printer_id, self.receipt)
        self.assertEqual(job.payload['printer']['copies'], 1)
        job.available_at = fields.Datetime.now() - timedelta(minutes=5)
        claim = Job._claim_for_agent(self.agent)
        self.assertEqual(claim['id'], job.id)
        self.assertEqual(claim['payload']['ticket_type'], 'receipt')
        self.assertEqual(claim['payload']['document_kind'], 'draft_bill')
        self.assertEqual(claim['payload']['receipt_image']['base64'], image)
        self.assertNotIn('order', claim['payload'])
        self.assertNotIn('lines', claim['payload'])
        job._complete_for_agent(self.agent, claim['lease_token'])
        self.assertEqual(order.state, 'draft')
        self.assertFalse(order.nb_print)
        self.assertFalse(order.payment_ids)
        self.assertFalse(Job.search([('source_order_id', '=', order.id), ('ticket_type', '=', 'preparation')]))

        updated = session.baseer_enqueue_draft_bill(order.uuid, str(uuid4()), self._native_receipt_sample('black'))
        self.assertNotEqual(updated['job_id'], job.id)
        updated_job = Job.browse(updated['job_id'])
        updated_job.available_at = fields.Datetime.now() - timedelta(minutes=5)
        order.state = 'paid'
        self.assertFalse(Job._claim_for_agent(self.agent))
        self.assertEqual(updated_job.state, 'cancelled')
        with self.assertRaises(ValidationError):
            session.baseer_enqueue_draft_bill(order.uuid, str(uuid4()), image)

    def test_local_unpaid_bill_expires_without_creating_an_order(self):
        self.config.module_pos_restaurant = True
        self._enable()
        self.config.open_ui()
        session = self.config.current_session_id
        session.state = 'opened'
        order_uuid = str(uuid4())
        result = session.baseer_enqueue_draft_bill(order_uuid, str(uuid4()), self._native_receipt_sample())
        Job = self.env['baseer.print.job']
        job = Job.browse(result['job_id'])
        self.assertFalse(job.source_order_id)
        job.available_at = fields.Datetime.now() - timedelta(minutes=5)
        job.flush_recordset()
        self.env.cr.execute(
            'UPDATE baseer_print_job SET create_date = %s WHERE id = %s',
            [fields.Datetime.now() - timedelta(minutes=3), job.id],
        )
        job.invalidate_recordset(['create_date'])
        self.assertFalse(Job._claim_for_agent(self.agent))
        self.assertEqual(job.error_code, 'stale_draft_bill')
        self.assertFalse(job.receipt_image)
        self.assertFalse(Job._draft_bill_order(order_uuid))

    def test_shared_draft_bill_requires_current_discount_revision(self):
        if 'baseer_offline_draft_revision' not in self.env['pos.order']._fields:
            self.skipTest('Shared discount module is not installed')
        self.config.module_pos_restaurant = True
        self._enable()
        order = self._order()
        order.session_id.state = 'opened'
        session = order.session_id
        image = self._native_receipt_sample()
        # Seed a shared draft revision without depending on discount fixture
        # setup; the real discount module owns and protects this field.
        self.env.cr.execute('UPDATE pos_order SET baseer_offline_draft_revision = 2 WHERE id = %s', [order.id])
        order.invalidate_recordset(['baseer_offline_draft_revision'])
        Job = self.env['baseer.print.job'].sudo()
        before = Job.search_count([('draft_order_uuid', '=', order.uuid)])
        for expected in (None, 0, 1, 3, True, '2'):
            with self.subTest(expected=expected), self.assertRaises(ValidationError), self.env.cr.savepoint():
                session.baseer_enqueue_draft_bill(order.uuid, str(uuid4()), image, expected)
        self.assertEqual(Job.search_count([('draft_order_uuid', '=', order.uuid)]), before)
        request_uuid = str(uuid4())
        first = session.baseer_enqueue_draft_bill(order.uuid, request_uuid, image, 2)
        self.assertEqual(session.baseer_enqueue_draft_bill(order.uuid, request_uuid, image, 2)['job_id'], first['job_id'])
        job = Job.browse(first['job_id'])
        self.assertTrue(job._is_current_draft_bill())
        self.env.cr.execute('UPDATE pos_order SET baseer_offline_draft_revision = 3 WHERE id = %s', [order.id])
        order.invalidate_recordset(['baseer_offline_draft_revision'])
        self.assertFalse(job._is_current_draft_bill())
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            session.baseer_enqueue_draft_bill(order.uuid, request_uuid, image, 2)
        self.assertEqual(Job.search_count([('draft_order_uuid', '=', order.uuid)]), before + 1)

    def test_unsaved_bill_rejects_nonzero_shared_revision(self):
        self.config.module_pos_restaurant = True
        self._enable()
        self.config.open_ui()
        session = self.config.current_session_id
        session.state = 'opened'
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            session.baseer_enqueue_draft_bill(str(uuid4()), str(uuid4()), self._native_receipt_sample(), 1)

    def test_native_cashier_receipt_without_hardware_access_is_idempotent(self):
        cashier, order = self._cashier_native_receipt_order()
        self.assertFalse(cashier.has_group('base.group_system'))
        self.assertFalse(self.receipt.with_user(cashier).has_access('read'))
        financial = order.read(['state', 'amount_paid', 'amount_total', 'amount_tax',
                                'amount_return', 'payment_ids', 'account_move'])[0]
        image = self._native_receipt_sample()
        scoped = order.with_user(cashier).with_context(allowed_company_ids=self.company.ids)
        first = scoped.baseer_enqueue_native_receipt(image)
        second = scoped.baseer_enqueue_native_receipt(image)
        self.assertEqual(first['job_id'], second['job_id'])
        job = self.env['baseer.print.job'].browse(first['job_id'])
        self.assertEqual(job.printer_id, self.receipt)
        self.assertEqual(job.create_uid, cashier)
        self.assertEqual(job.payload['schema'], 4)
        self.assertEqual(job.state, 'pending')
        self.assertEqual(order.nb_print, 1)
        self.assertEqual(order.read(list(financial.keys() - {'id'}))[0], financial)
        self.assertFalse(self.receipt.with_user(cashier).has_access('read'))
        self.assertFalse(self.agent.with_user(cashier).has_access('read'))
        with self.assertRaises(ValidationError):
            scoped.baseer_enqueue_native_receipt(self._native_receipt_sample('black'))

    def test_native_cashier_receipt_cannot_use_another_company(self):
        cashier, order = self._cashier_native_receipt_order()
        other = self.env['res.company'].create({'name': 'Receipt foreign active company'})
        cashier.company_ids = [Command.set((self.company | other).ids)]
        with self.assertRaises(AccessError):
            order.with_user(cashier).with_context(allowed_company_ids=other.ids).baseer_enqueue_native_receipt(
                self._native_receipt_sample())
        self.assertFalse(order.nb_print)
        self.assertFalse(self.env['baseer.print.job'].search([('source_order_id', '=', order.id)]))

    def test_native_cashier_receipt_rejects_unapproved_hardware(self):
        cashier, order = self._cashier_native_receipt_order()
        other = self.env['res.company'].create({'name': 'Receipt hardware foreign company'})
        self.agent.allowed_company_ids = [Command.set((self.company | other).ids)]
        self.receipt.allowed_company_ids = [Command.set(other.ids)]
        with self.assertRaisesRegex(ValidationError, 'not available'):
            order.with_user(cashier).baseer_enqueue_native_receipt(self._native_receipt_sample())
        self.assertFalse(order.nb_print)

    def test_native_cashier_receipt_rejects_non_pos_and_draft(self):
        cashier, order = self._cashier_native_receipt_order(state='draft')
        with self.assertRaises(ValidationError):
            order.with_user(cashier).baseer_enqueue_native_receipt(self._native_receipt_sample())
        user = self.env['res.users'].with_context(no_reset_password=True).create({
            'name': 'Receipt non POS user', 'login': 'receipt-non-pos-%s' % uuid4().hex,
            'company_id': self.company.id, 'company_ids': [Command.set(self.company.ids)],
            'group_ids': [Command.set(self.env.ref('base.group_user').ids)],
        })
        order.state = 'paid'
        with self.assertRaises(AccessError):
            order.with_user(user).baseer_enqueue_native_receipt(self._native_receipt_sample())
        self.assertFalse(order.nb_print)

    def test_native_cashier_receipt_cannot_recapture_or_reprint(self):
        cashier, order = self._cashier_native_receipt_order()
        image = self._native_receipt_sample()
        result = order.with_user(cashier).baseer_enqueue_native_receipt(image)
        job = self.env['baseer.print.job'].browse(result['job_id'])
        with self.assertRaises(AccessError):
            job.with_user(cashier).action_reprint()
        job.write({'state': 'done', 'receipt_image': False,
                   'receipt_image_purged_at': fields.Datetime.now()})
        with self.assertRaisesRegex(AccessError, 'manager'):
            order.with_user(cashier).baseer_enqueue_native_receipt(image)
        self.assertEqual(self.env['baseer.print.job'].search_count([('source_order_id', '=', order.id)]), 1)

    def test_tall_native_receipt_survives_attachment_storage_and_fresh_claim(self):
        self._enable()
        self.config.baseer_native_receipt_enabled = True
        self.company.country_id = self.env.ref('base.us')
        # Native attachment processing would shrink this height to 1920 and
        # invalidate the already recorded receipt digest in a later RPC.
        self.env['ir.config_parameter'].sudo().set_param('base.image_autoresize_max_px', '1920x1920')
        image = self._native_receipt_sample(size=(576, 2600))
        order = self._order()
        order.state = 'paid'
        receipt = order.baseer_enqueue_native_receipt(image)
        job = self.env['baseer.print.job'].browse(receipt['job_id'])
        job.available_at = fields.Datetime.now() - timedelta(minutes=1)
        self.env.flush_all()
        self.env.invalidate_all()
        self.assertEqual(base64.b64decode(job.receipt_image), base64.b64decode(image))
        with Image.open(io.BytesIO(base64.b64decode(job.receipt_image))) as stored:
            self.assertEqual(stored.size, (576, 2600))
        claim = self.env['baseer.print.job']._claim_for_agent(self.agent)
        self.assertEqual(claim['id'], job.id)
        self.assertEqual(claim['payload']['receipt_image']['base64'], image)

    def test_native_odoo_receipt_is_versioned_bounded_and_idempotent(self):
        self._enable()
        self.agent.with_context(baseer_print_internal=True).write({'agent_version': '1.4.0'})
        self.receipt.paper_width = '80'
        self.config.baseer_native_receipt_enabled = True
        order = self._order()
        order.state = 'paid'
        # This test exercises the print transport independently of Saudi EDI;
        # Phase 1 and Phase 2 fiscal rules have separate server guards.
        self.company.country_id = self.env.ref('base.us')
        image = self._native_receipt_sample()
        first = order.baseer_enqueue_native_receipt(image)
        self.assertEqual(order.nb_print, 1)
        second = order.baseer_enqueue_native_receipt(image)
        self.assertEqual(order.nb_print, 1)
        self.assertEqual(first['job_id'], second['job_id'])
        job = self.env['baseer.print.job'].browse(first['job_id'])
        self.assertEqual(job.payload['schema'], 4)
        self.assertEqual(job.payload['receipt_image']['width'], 300)
        self.assertNotIn('base64', job.payload['receipt_image'])
        self.assertTrue(job.receipt_image)
        self.assertNotEqual(job.idempotency_key, job._canonical_key('receipt', order.uuid))
        with self.assertRaises(ValidationError):
            order.baseer_enqueue_native_receipt(self._native_receipt_sample('black'))
        with self.assertRaises(ValidationError):
            order.baseer_enqueue_native_receipt('not-a-jpeg')
        job.sudo().write({'state': 'failed'})
        with self.assertRaises(ValidationError):
            order.baseer_enqueue_native_receipt(image)
        job.sudo().write({'state': 'pending'})
        # Agent polling is a later transaction in production. Make this
        # same-transaction unit claim eligible despite PostgreSQL NOW().
        job.sudo().write({'available_at': fields.Datetime.now() - timedelta(minutes=1)})
        claim = self.env['baseer.print.job']._claim_for_agent(self.agent)
        self.assertTrue(claim)
        self.assertEqual(claim['id'], job.id)
        self.assertEqual(claim['payload']['receipt_image']['base64'], image)
        job._complete_for_agent(self.agent, claim['lease_token'])
        self.assertEqual(order.nb_print, 1)
        job.sudo().write({'completed_at': fields.Datetime.now() - timedelta(hours=25)})
        self.env['baseer.print.job']._purge_accepted_native_receipt_images()
        self.assertFalse(job.receipt_image)
        self.assertTrue(job.receipt_image_purged_at)
        recaptured = order.baseer_enqueue_native_receipt(image)
        self.assertNotEqual(recaptured['job_id'], job.id)
        self.assertEqual(self.env['baseer.print.job'].browse(recaptured['job_id']).reprint_of_id, job)

    def test_cashier_reprints_archived_receipt_on_current_printer(self):
        self._enable()
        self.agent.with_context(baseer_print_internal=True).write({'agent_version': '1.4.0'})
        self.receipt.paper_width = '80'
        self.config.baseer_native_receipt_enabled = True
        self.company.country_id = self.env.ref('base.us')
        cashier, order = self._cashier_native_receipt_order()
        order = order.with_user(cashier).with_context(allowed_company_ids=self.company.ids)
        request_uuid = str(uuid4())
        self.assertFalse(order.baseer_reprint_native_receipt(request_uuid))
        image = self._native_receipt_sample()
        first = order.baseer_enqueue_native_receipt(image)
        Job = self.env['baseer.print.job'].sudo()
        original = Job.browse(first['job_id'])
        with self.assertRaisesRegex(ValidationError, 'still in the print queue'):
            order.baseer_reprint_native_receipt(request_uuid)
        original.write({'state': 'done'})

        replacement = self.receipt.with_context(baseer_print_discovery=True).copy({
            'name': 'Replacement receipt printer',
            'machine_identifier': 'REPLACEMENT-RECEIPT',
        })
        self.config.baseer_receipt_printer_id = replacement
        result = order.baseer_reprint_native_receipt(request_uuid)
        reprint = Job.browse(result['job_id'])
        self.assertNotEqual(reprint, original)
        self.assertEqual(reprint.state, 'pending')
        self.assertEqual(reprint.reprint_of_id, original)
        self.assertEqual(reprint.receipt_image, original.receipt_image)
        self.assertEqual(reprint.receipt_image_sha256, original.receipt_image_sha256)
        self.assertEqual(reprint.printer_id, replacement)
        self.assertEqual(reprint.payload['printer']['machine_identifier'], replacement.machine_identifier)
        self.assertEqual(original.payload['printer']['machine_identifier'], self.receipt.machine_identifier)
        self.assertEqual(order.baseer_reprint_native_receipt(request_uuid), result)
        self.assertNotEqual(order.baseer_reprint_native_receipt(str(uuid4()))['job_id'], reprint.id)

        original.write({'receipt_image': False, 'receipt_image_purged_at': fields.Datetime.now()})
        with self.assertRaisesRegex(ValidationError, 'image has expired'):
            order.baseer_reprint_native_receipt(str(uuid4()))

    def test_sa_native_receipt_does_not_require_edi_when_phase_two_is_disabled(self):
        self._enable()
        self.agent.with_context(baseer_print_internal=True).write({'agent_version': '1.4.0'})
        self.receipt.paper_width = '80'
        self.config.baseer_native_receipt_enabled = True
        self.company.write({
            'country_id': self.env.ref('base.sa').id,
            # This test isolates the Phase 2 scope.  Native receipts still
            # require the ordinary Saudi seller identity needed for their QR.
            'vat': '300000000000003',
        })
        order = self._order()
        order.state = 'paid'

        # The Saudi EDI module can be installed for other POS configurations.
        # A configuration without the explicit Phase 2 flag must still print.
        with patch.object(type(self.env['ir.module.module']), 'search_count', return_value=1):
            result = order.baseer_enqueue_native_receipt(self._native_receipt_sample())

        self.assertTrue(result['job_id'])

    def test_native_receipt_rejects_draft_and_missing_jpeg(self):
        self._enable()
        self.agent.with_context(baseer_print_internal=True).write({'agent_version': '1.4.0'})
        self.receipt.paper_width = '80'
        self.config.baseer_native_receipt_enabled = True
        self.company.country_id = self.env.ref('base.us')
        order = self._order()
        with self.assertRaises(ValidationError):
            order.baseer_enqueue_native_receipt(self._native_receipt_sample())
        order.state = 'paid'
        with self.assertRaises(ValidationError):
            order.baseer_enqueue_native_receipt('')

    def test_offline_agent_keeps_preparation_job_pending(self):
        self._enable()
        binding = self.env['baseer.print.route'].create({
            'pos_config_id': self.config.id, 'printer_id': self.kitchen_a.id, 'pos_category_id': False, 'copies': 2,
        })
        self.agent.with_context(baseer_print_internal=True).write({'state': 'offline'})
        order = self._order()
        self.env['baseer.print.preparation.state']._enqueue_order(order, 'offline-accepted')
        job = self.env['baseer.print.job'].search([('source_order_id', '=', order.id), ('ticket_type', '=', 'preparation')])
        self.assertEqual(job.state, 'pending')
        self.assertEqual(job.route_id, binding)

    def test_pos_load_exposes_only_display_binding_metadata(self):
        category = self.env['pos.category'].create({'name': 'QA Kitchen Category'})
        self.env['baseer.print.route'].create({
            'pos_config_id': self.config.id, 'printer_id': self.kitchen_a.id,
            'pos_category_id': category.id, 'copies': 2,
        })
        payload = self.config._baseer_preparation_bindings_payload()
        self.assertEqual(payload, [{
            'category_id': category.id, 'category_name': category.display_name,
        }])
        self.assertNotIn('machine_identifier', payload[0])
        self.assertNotIn('agent_id', payload[0])

    def test_snapshot_keeps_original_kitchen_after_mapping_change(self):
        self._enable()
        binding = self.env['baseer.print.route'].create({
            'pos_config_id': self.config.id, 'printer_id': self.kitchen_a.id, 'pos_category_id': False, 'copies': 2,
        })
        order = self._order()
        State = self.env['baseer.print.preparation.state']
        State._enqueue_order(order, 'first')
        binding.write({'printer_id': self.kitchen_b.id, 'copies': 3})
        order.lines.write({'qty': 2})
        State._enqueue_order(order, 'after-remap')
        jobs = self.env['baseer.print.job'].search([
            ('source_order_id', '=', order.id), ('ticket_type', '=', 'preparation')], order='id')
        self.assertTrue(all(job.printer_id == self.kitchen_a for job in jobs))
        self.assertTrue(all(job.payload['printer']['copies'] == 2 for job in jobs))

    def test_regenerated_line_uuid_does_not_print_false_new_and_cancel(self):
        order = self._kitchen_order()
        original = order.lines
        original.ensure_one()
        product_id = original.product_id.id
        full_product_name = original.full_product_name
        before = self.env['baseer.print.job'].search_count([
            ('source_order_id', '=', order.id), ('ticket_type', '=', 'preparation')])
        original.unlink()
        replacement = self.env['pos.order.line'].create({
            'order_id': order.id,
            'product_id': product_id,
            'uuid': str(uuid4()),
            'qty': 1,
            'price_unit': 10,
            'price_subtotal': 10,
            'price_subtotal_incl': 10,
            'full_product_name': full_product_name,
        })
        self.env['baseer.print.preparation.state']._enqueue_order(order, 'regenerated-line')
        jobs = self.env['baseer.print.job'].search([
            ('source_order_id', '=', order.id), ('ticket_type', '=', 'preparation')])
        state = self.env['baseer.print.preparation.state'].search([('order_id', '=', order.id)])
        self.assertEqual(len(jobs), before)
        self.assertEqual(state.line_uuid, replacement.uuid)
        self.assertEqual(state.order_line_id, replacement)

    def test_zero_quantity_kitchen_line_requires_reason_then_prints_cancel(self):
        order = self._kitchen_order()
        order.lines.write({'qty': 0})
        order.write({'amount_total': 0, 'amount_tax': 0})
        with self.assertRaises(ValidationError):
            self.env['baseer.print.preparation.state']._enqueue_order(order, 'zero-quantity-cancel')
        self.env['baseer.print.preparation.state']._enqueue_order(
            order, 'zero-quantity-cancel', 'staff_error', False,
        )
        jobs = self.env['baseer.print.job'].search([
            ('source_order_id', '=', order.id), ('ticket_type', '=', 'preparation')], order='id')
        self.assertEqual(jobs[-1].payload['lines'][0]['action'], 'cancel')
        self.assertEqual(jobs[-1].payload['lines'][0]['delta_quantity'], -1)
        self.assertFalse(self.env['baseer.print.preparation.state'].search([('order_id', '=', order.id)]))
        self.assertFalse(order.lines)
        self.assertEqual(order.state, 'cancel')

    def test_restaurant_merge_closes_sent_source_without_kitchen_cancellation(self):
        source = self._kitchen_order()
        source_line = source.lines.ensure_one()
        destination = self.env['pos.order'].create({
            'company_id': self.company.id,
            'session_id': source.session_id.id,
            'amount_tax': 0,
            'amount_total': source.amount_total,
            'amount_paid': 0,
            'amount_return': 0,
            'lines': [Command.create({
                'product_id': source_line.product_id.id,
                'qty': source_line.qty,
                'price_unit': source_line.price_unit,
                'price_subtotal': source_line.price_subtotal,
                'price_subtotal_incl': source_line.price_subtotal_incl,
                'full_product_name': source_line.full_product_name,
            })],
        })

        with self.assertRaises(AccessError):
            source.action_pos_order_cancel()
        with self.assertRaises(AccessError):
            source.write({'baseer_merged_into_order_id': destination.id})
        merge = source.baseer_begin_restaurant_merge(destination.id)
        destination.lines.write({'qty': source_line.qty * 2})
        destination.write({'amount_total': source.amount_total + destination.amount_total})
        source.baseer_finalize_restaurant_merge(destination.id, {
            merge['preparation_line_uuids'][0]: destination.lines.ensure_one().uuid,
        })

        self.assertEqual(source.state, 'cancel')
        self.assertEqual(source.baseer_merged_into_order_id, destination)
        self.assertFalse(self.env['baseer.print.cancellation'].search([
            ('order_id', '=', source.id),
        ]))
        state = self.env['baseer.print.preparation.state'].search([('order_id', '=', destination.id)])
        self.assertEqual(state.order_line_id, destination.lines)
        self.assertEqual(state.line_uuid, destination.lines.uuid)
        self.assertEqual(state.quantity, source_line.qty)

    def _restaurant_merge_shared_printer_orders(self, matching_destinations):
        self._enable()
        category = self.env['pos.category'].create({'name': 'Merge printer test category'})
        routes = self.env['baseer.print.route'].create([
            {'pos_config_id': self.config.id, 'printer_id': printer.id,
             'pos_category_ids': [Command.link(category.id)], 'copies': 1}
            for printer in (self.kitchen_a, self.kitchen_b)
        ])
        source = self._order()
        source_line = source.lines.ensure_one()
        source_line.product_id.product_tmpl_id.write({'pos_categ_ids': [Command.link(category.id)]})
        State = self.env['baseer.print.preparation.state']
        State._apply_action(source, self._preparation_action(source, 0, 1))
        if not matching_destinations:
            routes.filtered(lambda route: route.printer_id == self.kitchen_b).write({'active': False})
        destination = self.env['pos.order'].create({
            'company_id': self.company.id, 'session_id': source.session_id.id,
            'amount_tax': 0, 'amount_total': 10, 'amount_paid': 0, 'amount_return': 0,
            'lines': [Command.create({
                'product_id': source_line.product_id.id, 'qty': 1, 'price_unit': 10,
                'price_subtotal': 10, 'price_subtotal_incl': 10,
                'full_product_name': source_line.full_product_name,
            })],
        })
        State._apply_action(destination, self._preparation_action(destination, 0, 1))
        return source, destination

    def test_restaurant_merge_rejects_different_kitchen_printer_sets(self):
        source, destination = self._restaurant_merge_shared_printer_orders(False)
        State = self.env['baseer.print.preparation.state']
        before = State._states_for_orders(source | destination)
        with self.assertRaises(ValidationError):
            source._baseer_transfer_restaurant_merge_states(
                destination, {source.lines.uuid: destination.lines.uuid},
            )
        self.assertEqual(State._states_for_orders(source | destination), before)
        self.assertEqual(len(State._states_for_orders(source)), 2)
        self.assertEqual(len(State._states_for_orders(destination)), 1)

    def test_restaurant_merge_accepts_matching_kitchen_printer_sets(self):
        source, destination = self._restaurant_merge_shared_printer_orders(True)
        State = self.env['baseer.print.preparation.state']
        destination.lines.write({'qty': 2})
        source._baseer_transfer_restaurant_merge_states(
            destination, {source.lines.uuid: destination.lines.uuid},
        )
        states = State._states_for_orders(destination)
        self.assertEqual(set(states.mapped('printer_id').ids), {self.kitchen_a.id, self.kitchen_b.id})
        self.assertEqual(len(states), 2)
        self.assertTrue(all(state.quantity == 2 for state in states))
        self.assertFalse(State._states_for_orders(source))

    def test_restaurant_merge_rejects_a_destination_missing_source_lines(self):
        source = self._kitchen_order()
        destination = self._order()
        source.baseer_begin_restaurant_merge(destination.id)
        with self.assertRaises(ValidationError):
            source.baseer_finalize_restaurant_merge(destination.id, {})
        self.assertEqual(source.state, 'draft')
        self.assertFalse(source.baseer_merged_into_order_id)

    def test_discovery_does_not_disable_a_configured_printer(self):
        self.env['baseer.print.printer']._sync_from_agent(self.agent, [])
        self.assertTrue(self.receipt.active)

    def test_done_is_spooler_acceptance_and_paper_confirmation_is_audit(self):
        self._enable()
        job = self.env['baseer.print.job']._enqueue_test(self.receipt, self.config)
        job.write({'available_at': fields.Datetime.now() - timedelta(minutes=5)})
        claimed = self.env['baseer.print.job']._claim_for_agent(self.agent)
        self.assertEqual(claimed['id'], job.id)
        job._complete_for_agent(self.agent, claimed['lease_token'])
        self.assertEqual(job.state, 'done')
        self.assertGreaterEqual(job.queue_latency_seconds, 0)
        self.assertGreaterEqual(job.agent_latency_seconds, 0)
        self.assertGreaterEqual(job.acceptance_latency_seconds, 0)
        self.assertFalse(job.paper_confirmed_at)
        job.action_confirm_paper_output()
        self.assertTrue(job.paper_confirmed_at)

    def test_expired_lease_never_requeues_possible_output(self):
        self._enable()
        self.agent.invalidate_recordset(['state'])
        self.agent.with_context(baseer_print_internal=True).write({'state': 'online'})
        job = self.env['baseer.print.job']._enqueue_test(self.receipt, self.config)
        job.write({'available_at': fields.Datetime.now() - timedelta(minutes=5)})
        claimed = self.env['baseer.print.job']._claim_for_agent(self.agent)
        self.assertEqual(claimed['id'], job.id)
        job.lease_expires_at = fields.Datetime.now() - timedelta(seconds=1)
        self.env['baseer.print.job']._release_expired_leases()
        self.assertEqual(job.state, 'failed')
        self.assertEqual(job.error_code, 'outcome_unknown')

    def _kitchen_order(self, copies=2, quantity=1):
        self._enable()
        self.env['baseer.print.route'].create({
            'pos_config_id': self.config.id, 'printer_id': self.kitchen_a.id,
            'pos_category_id': False, 'copies': copies,
        })
        order = self._order(quantity)
        order.session_id.write({'state': 'opened'})
        self.env['baseer.print.preparation.state']._enqueue_order(order, 'kitchen-first-send')
        return order

    def _preparation_action(self, order, expected, target, reason_code=False, reason_note=''):
        line = order.lines.ensure_one()
        return {
            'action_uuid': str(uuid4()),
            'action_type': 'line_change',
            'lines': [{
                'line_uuid': line.uuid,
                'expected_quantity': expected,
                'new_quantity': target,
                'reason_code': reason_code or '',
                'reason_note': reason_note,
            }],
        }

    def _recovery_payload(self, order, action):
        return {
            'uuid': order.uuid, 'state': 'draft', 'session_id': order.session_id.id,
            'company_id': order.company_id.id, 'amount_tax': order.amount_tax,
            'amount_total': order.amount_total, 'amount_paid': 0, 'amount_return': 0,
            'baseer_preparation_action': copy.deepcopy(action),
        }

    def _recovery_order(self, quantity=1):
        order = self._order(quantity)
        if order.session_id.state == 'opening_control':
            order.session_id.set_opening_control(0, 'Kitchen recovery QA')
        return order

    def test_recovery_skip_retains_order_and_retires_late_payload(self):
        self._enable()
        order = self._recovery_order(5)
        action = self._preparation_action(order, 0, 5)
        before = (order.lines.qty, order.amount_total, order.state, order.write_date)
        job_count = self.env['baseer.print.job'].search_count([])
        result = order.baseer_resolve_preparation_action(action)
        self.assertTrue(result['accepted'])
        self.assertTrue(result['skipped'])
        payload = self._recovery_payload(order, action)
        payload['amount_total'] = 999
        payload['lines'] = [Command.update(order.lines.id, {'qty': 99})]
        self.assertEqual(self.env['pos.order']._process_order(payload, order), order.id)
        self.assertEqual((order.lines.qty, order.amount_total, order.state, order.write_date), before)
        self.assertEqual(self.env['baseer.print.job'].search_count([]), job_count)
        self.assertFalse(self.env['baseer.print.preparation.event'].search([('action_uuid', '=', action['action_uuid'])]))

    def test_recovery_tombstone_survives_draft_deletion_and_prevents_ghost_order(self):
        self._enable()
        order = self._recovery_order()
        action = self._preparation_action(order, 0, 1)
        payload = self._recovery_payload(order, action)
        order.baseer_resolve_preparation_action(action)
        receipt = self.env['baseer.print.preparation.attempt']._for_action(action['action_uuid'])
        uuid = order.uuid
        order.unlink()
        receipt.invalidate_recordset()
        self.assertFalse(receipt.order_id)
        self.assertEqual(receipt.order_uuid, uuid)
        with self.assertRaises(UserError):
            self.env['pos.order']._process_order(payload, False)
        self.assertFalse(self.env['pos.order'].search([('uuid', '=', uuid)]))

    def test_recovery_accepted_without_routes_has_receipt_and_idempotent_replay(self):
        self._enable()
        order = self._recovery_order(5)
        action = self._preparation_action(order, 0, 5)
        result = self.env['pos.order']._process_order(self._recovery_payload(order, action), order)
        self.assertEqual(result, order.id)
        status = self.env['baseer.print.preparation.event'].baseer_action_status(action['action_uuid'], order.uuid)
        self.assertTrue(status['accepted'])
        self.assertFalse(status['pending'])
        self.assertFalse(self.env['baseer.print.preparation.event'].search([('action_uuid', '=', action['action_uuid'])]))
        receipt = self.env['baseer.print.preparation.attempt']._for_action(action['action_uuid'])
        self.assertEqual(receipt.outcome, 'accepted')
        payload = self._recovery_payload(order, action)
        payload['amount_total'] = 999
        self.env['pos.order']._process_order(payload, order)
        self.assertEqual(order.amount_total, 50)

    def test_send_before_payment_requires_an_available_kitchen_route(self):
        self._enable()
        order = self._recovery_order(5)
        action = self._preparation_action(order, 0, 5)
        action['action_type'] = 'send_before_payment'
        attempt = self.env['baseer.print.preparation.attempt']
        order_model = self.env['pos.order']
        baseline = order.last_order_preparation_change
        products = {order.lines.uuid: order.lines.product_id.id}
        self.assertFalse(self.config.baseer_kitchen_payment_lines(self.config.id, order.uuid, products))
        with self.assertRaisesRegex(ValidationError, 'no available printer'), self.env.cr.savepoint():
            order_model._process_order(self._recovery_payload(order, action), order)
        self.assertEqual(order.last_order_preparation_change, baseline)
        self.assertFalse(attempt._for_action(action['action_uuid']))

        category = self.env['pos.category'].create({'name': 'Kitchen payment QA'})
        order.lines.product_id.product_tmpl_id.pos_categ_ids = [Command.link(category.id)]
        route = self.env['baseer.print.route'].create({
            'pos_config_id': self.config.id, 'printer_id': self.kitchen_a.id,
            'pos_category_ids': [Command.link(category.id)],
        })
        self.assertEqual(self.config.baseer_kitchen_payment_lines(self.config.id, order.uuid, products), list(products))
        self.assertEqual(order_model._process_order(self._recovery_payload(order, action), order), order.id)
        events = self.env['baseer.print.preparation.event']._retry_events(action)
        self.assertEqual(len(events.job_ids), 1)
        self.assertEqual(order_model._process_order(self._recovery_payload(order, action), order), order.id)
        self.assertEqual(len(events.job_ids), 1)
        route.active = False
        self.assertEqual(self.config.baseer_kitchen_payment_lines(self.config.id, order.uuid, products), list(products))

    def test_payment_send_rechecks_omitted_routing_in_its_transaction(self):
        self._enable()
        order = self._recovery_order()
        food = order.lines
        category = self.env['pos.category'].create({'name': 'Payment route change QA'})
        food.product_id.product_tmpl_id.pos_categ_ids = [Command.link(category.id)]
        self.env['baseer.print.route'].create({
            'pos_config_id': self.config.id, 'printer_id': self.kitchen_a.id,
            'pos_category_ids': [Command.link(category.id)],
        })
        action = self._preparation_action(order, 0, 1)
        action['action_type'] = 'send_before_payment'
        retail_product = self.env['product.template'].create({
            'name': 'Initially non-kitchen item', 'available_in_pos': True, 'list_price': 10,
        }).product_variant_id
        retail = food.copy({'order_id': order.id, 'uuid': str(uuid4()), 'product_id': retail_product.id})
        candidates = {food.uuid: food.product_id.id, retail.uuid: retail.product_id.id}
        self.assertEqual(self.config.baseer_kitchen_payment_lines(self.config.id, order.uuid, candidates), [food.uuid])
        retail_product.product_tmpl_id.pos_categ_ids = [Command.link(category.id)]
        with self.assertRaisesRegex(ValidationError, 'Kitchen routing changed'), self.env.cr.savepoint():
            self.env['pos.order']._process_order(self._recovery_payload(order, action), order)
        self.assertFalse(self.env['baseer.print.preparation.attempt']._for_action(action['action_uuid']))
        self.assertFalse(self.env['baseer.print.preparation.event']._retry_events(action))
        # Unchanged non-kitchen items may remain outside the action.
        retail_product.product_tmpl_id.pos_categ_ids = [Command.clear()]
        self.env['pos.order']._process_order(self._recovery_payload(order, action), order)
        self.assertEqual(len(self.env['baseer.print.preparation.event']._retry_events(action).job_ids), 1)
        # A previously sent, unchanged food line must not block another send.
        retail_product.product_tmpl_id.pos_categ_ids = [Command.link(category.id)]
        second = dict(action, action_uuid=str(uuid4()), lines=[dict(action['lines'][0], line_uuid=retail.uuid)])
        self.env['pos.order']._process_order(self._recovery_payload(order, second), order)
        self.assertEqual(len(self.env['baseer.print.preparation.event']._retry_events(second).job_ids), 1)

    def test_recovery_of_accepted_legacy_event_never_reprints(self):
        self._enable()
        self.env['baseer.print.route'].create({'pos_config_id': self.config.id, 'printer_id': self.kitchen_a.id})
        order = self._recovery_order(5)
        action = self._preparation_action(order, 0, 5)
        self.env['baseer.print.preparation.state']._apply_action(order, action)
        jobs = self.env['baseer.print.preparation.event']._retry_events(action).job_ids
        result = order.baseer_resolve_preparation_action(action)
        self.assertTrue(result['accepted'])
        self.assertFalse(result.get('skipped'))
        self.assertEqual(self.env['baseer.print.preparation.event']._retry_events(action).job_ids, jobs)

    def test_recovery_receipt_rejects_fingerprint_order_and_company_reuse(self):
        self._enable()
        order = self._recovery_order()
        action = self._preparation_action(order, 0, 1)
        order.baseer_resolve_preparation_action(action)
        changed = copy.deepcopy(action)
        changed['lines'][0]['new_quantity'] = 2
        with self.assertRaises(ValidationError):
            order.baseer_resolve_preparation_action(changed)
        other = self._recovery_order()
        with self.assertRaises(AccessError):
            other.baseer_resolve_preparation_action(action)
        other_company = self.env['res.company'].create({'name': 'Recovery forbidden company'})
        with self.assertRaises(AccessError):
            self.env['baseer.print.preparation.event'].with_context(allowed_company_ids=[other_company.id]).baseer_action_status(action['action_uuid'], order.uuid)

    def test_recovery_receipts_are_service_only_and_immutable(self):
        self._enable()
        order = self._recovery_order()
        action = self._preparation_action(order, 0, 1)
        order.baseer_resolve_preparation_action(action)
        receipt = self.env['baseer.print.preparation.attempt']._for_action(action['action_uuid'])
        with self.assertRaises(AccessError):
            receipt.sudo().write({'outcome': 'accepted'})
        with self.assertRaises(AccessError):
            receipt.sudo().unlink()
        with self.assertRaises(AccessError):
            receipt.sudo().with_context(baseer_preparation_attempt_create=True).create({})

    def test_recovery_rejects_paid_order_and_non_pos_user(self):
        self._enable()
        order = self._recovery_order()
        action = self._preparation_action(order, 0, 1)
        with self.assertRaises(AccessError):
            order.with_user(self.env.ref('base.public_user')).baseer_resolve_preparation_action(action)
        order.state = 'paid'
        with self.assertRaises(AccessError):
            order.baseer_resolve_preparation_action(action)

    def test_recovery_legacy_status_respects_order_record_rules(self):
        self._enable()
        self.env['baseer.print.route'].create({'pos_config_id': self.config.id, 'printer_id': self.kitchen_a.id})
        order = self._recovery_order()
        action = self._preparation_action(order, 0, 1)
        self.env['baseer.print.preparation.state']._apply_action(order, action)
        cashier = self.env['res.users'].create({
            'name': 'Recovery record rule cashier', 'login': 'recovery-rule-cashier',
            'group_ids': [Command.set([self.env.ref('point_of_sale.group_pos_user').id])],
            'company_id': self.company.id, 'company_ids': [Command.set(self.company.ids)],
        })
        self.env['ir.rule'].create({
            'name': 'Recovery QA deny order reading', 'model_id': self.env.ref('point_of_sale.model_pos_order').id,
            'domain_force': "[('id', '=', -1)]", 'perm_read': True,
            'perm_write': False, 'perm_create': False, 'perm_unlink': False,
        })
        with self.assertRaises(AccessError):
            self.env['baseer.print.preparation.event'].with_user(cashier).baseer_action_status(action['action_uuid'], order.uuid)

    def test_preparation_event_records_new_quantity_five(self):
        self._enable()
        self.env['baseer.print.route'].create({
            'pos_config_id': self.config.id, 'printer_id': self.kitchen_a.id,
            'pos_category_id': False, 'copies': 2,
        })
        order = self._order(5)
        action = self._preparation_action(order, 0, 5)
        result = self.env['baseer.print.preparation.state']._apply_action(order, action)
        event = self.env['baseer.print.preparation.event'].sudo().browse(result['event_ids'])
        self.assertEqual(event.action, 'new')
        self.assertEqual(event.previous_quantity, 0)
        self.assertEqual(event.delta_quantity, 5)
        self.assertEqual(event.new_quantity, 5)
        self.assertEqual(event.job_ids.payload['lines'][0]['new_quantity'], 5)

    def test_send_intent_ignores_unrouted_lines_server_side(self):
        self._enable()
        category = self.env['pos.category'].create({'name': 'Routed kitchen items'})
        self.env['baseer.print.route'].create({
            'pos_config_id': self.config.id, 'printer_id': self.kitchen_a.id,
            'pos_category_id': category.id, 'copies': 1,
        })
        order = self._order(1)
        routed_line = order.lines.ensure_one()
        routed_line.product_id.product_tmpl_id.write({
            'pos_categ_ids': [Command.set([category.id])],
        })
        other_product = self.env['product.template'].create({
            'name': 'Not sent to kitchen', 'available_in_pos': True, 'list_price': 3,
        }).product_variant_id
        other_line = self.env['pos.order.line'].create({
            'order_id': order.id,
            'product_id': other_product.id,
            'qty': 1,
            'price_unit': 3,
            'price_subtotal': 3,
            'price_subtotal_incl': 3,
            'full_product_name': other_product.display_name,
        })
        action = {
            'action_uuid': str(uuid4()),
            'action_type': 'send',
            'lines': [{
                'line_uuid': line.uuid,
                'expected_quantity': 0,
                'new_quantity': 1,
                'reason_code': '',
                'reason_note': '',
            } for line in (routed_line | other_line)],
        }
        result = self.env['baseer.print.preparation.state']._apply_action(order, action)
        events = self.env['baseer.print.preparation.event'].sudo().browse(result['event_ids'])
        states = self.env['baseer.print.preparation.state'].sudo().search([('order_id', '=', order.id)])
        self.assertEqual(events.product_id, routed_line.product_id)
        self.assertEqual(states.product_id, routed_line.product_id)
        self.assertEqual(len(events.job_ids), 1)
        retry = self.env['baseer.print.preparation.event']._retry_events(action)
        self.assertEqual(retry, events)
        changed_retry = {
            **action,
            'lines': [dict(line) for line in action['lines']],
        }
        changed_retry['lines'][1]['new_quantity'] = 2
        with self.assertRaises(ValidationError):
            self.env['baseer.print.preparation.event']._retry_events(changed_retry)

    def test_send_groups_multiple_routed_lines_on_one_printer(self):
        self._enable()
        self.env['baseer.print.route'].create({
            'pos_config_id': self.config.id, 'printer_id': self.kitchen_a.id,
            'pos_category_id': False, 'copies': 1,
        })
        order = self._order(2)
        second_product = self.env['product.template'].create({
            'name': 'Second kitchen item', 'available_in_pos': True, 'list_price': 4,
        }).product_variant_id
        second_line = self.env['pos.order.line'].create({
            'order_id': order.id, 'product_id': second_product.id, 'qty': 3,
            'price_unit': 4, 'price_subtotal': 12, 'price_subtotal_incl': 12,
            'full_product_name': second_product.display_name,
        })
        action = {
            'action_uuid': str(uuid4()),
            'action_type': 'send',
            'lines': [{
                'line_uuid': line.uuid, 'expected_quantity': 0,
                'new_quantity': line.qty, 'reason_code': '', 'reason_note': '',
            } for line in order.lines],
        }
        result = self.env['baseer.print.preparation.state']._apply_action(order, action)
        events = self.env['baseer.print.preparation.event'].sudo().browse(result['event_ids'])
        jobs = self.env['baseer.print.job'].sudo().browse(result['job_ids'])
        self.assertEqual(len(events), 2)
        self.assertEqual(len(jobs), 1)
        self.assertEqual(set(jobs.preparation_event_ids.ids), set(events.ids))
        self.assertEqual(len(jobs.payload['lines']), 2)
        self.assertEqual(
            {line['name'] for line in jobs.payload['lines']},
            {order.lines[0].product_id.display_name, second_line.product_id.display_name},
        )
        jobs.write({'state': 'done'})
        jobs.action_reprint()
        jobs.action_reprint()
        reprints = self.env['baseer.print.job'].sudo().search([
            ('reprint_of_id', '=', jobs.id),
        ], order='reprint_sequence')
        self.assertEqual(reprints.mapped('reprint_sequence'), [1, 2])
        self.assertTrue(all(set(reprint.preparation_event_ids.ids) == set(events.ids) for reprint in reprints))

    def test_preparation_event_records_reduce_five_to_one_without_reason(self):
        order = self._kitchen_order(quantity=5)
        order.lines.write({'qty': 1})
        action = self._preparation_action(order, 5, 1)
        result = self.env['baseer.print.preparation.state']._apply_action(order, action)
        event = self.env['baseer.print.preparation.event'].sudo().browse(result['event_ids'])
        self.assertEqual(event.action, 'reduce')
        self.assertEqual(event.previous_quantity, 5)
        self.assertEqual(event.delta_quantity, -4)
        self.assertEqual(event.new_quantity, 1)
        self.assertFalse(event.reason_code)
        self.assertEqual(event.job_ids.payload['lines'][0]['action'], 'reduce')

    def test_preparation_event_records_cancel_five_with_reason(self):
        order = self._kitchen_order(quantity=5)
        line_uuid = order.lines.uuid
        order.lines.write({'qty': 0})
        order.write({'amount_total': 0, 'amount_tax': 0})
        action = self._preparation_action(order, 5, 0, 'customer_cancelled')
        result = self.env['baseer.print.preparation.state']._apply_action(order, action)
        event = self.env['baseer.print.preparation.event'].sudo().browse(result['event_ids'])
        self.assertEqual(event.line_uuid, line_uuid)
        self.assertEqual(event.action, 'cancel')
        self.assertEqual(event.delta_quantity, -5)
        self.assertEqual(event.reason_code, 'customer_cancelled')
        self.assertFalse(order.lines)
        self.assertEqual(order.state, 'cancel')

    def test_regular_pos_user_can_confirm_own_company_kitchen_status(self):
        order = self._kitchen_order()
        event = self.env['baseer.print.preparation.event'].sudo().search([
            ('order_id', '=', order.id),
        ], limit=1)
        self.assertTrue(event)
        cashier = self.env['res.users'].create({
            'name': 'Kitchen status cashier',
            'login': 'kitchen-status-cashier',
            'company_id': self.company.id,
            'company_ids': [Command.set([self.company.id])],
            'group_ids': [Command.set([
                self.env.ref('base.group_user').id,
                self.env.ref('point_of_sale.group_pos_user').id,
            ])],
        })
        status = self.env['baseer.print.preparation.event'].with_user(cashier).baseer_action_status(
            event.action_uuid, order.uuid,
        )
        self.assertTrue(status['accepted'])

    def test_last_kitchen_line_cancel_retains_draft_with_payment(self):
        order = self._kitchen_order()
        payment = self.env['pos.payment'].create({
            'pos_order_id': order.id, 'amount': 0,
            'payment_method_id': self.config.payment_method_ids[:1].id,
        })
        action = self._preparation_action(order, 1, 0, 'customer_cancelled')
        order.lines.qty = 0
        order.write({'amount_total': 0, 'amount_tax': 0})
        result = self.env['baseer.print.preparation.state']._apply_action(order, action)
        self.assertTrue(result['accepted'])
        self.assertTrue(result['event_ids'])
        self.assertFalse(order.lines)
        self.assertEqual(order.state, 'draft')
        self.assertEqual(order.payment_ids, payment)

    def test_last_kitchen_line_cancel_retains_nonzero_financial_balance(self):
        order = self._kitchen_order()
        order.lines.qty = 0
        # Deliberately stale financial total is not a safe empty order.
        self.assertNotEqual(order.amount_total, 0)
        self.env['baseer.print.preparation.state']._enqueue_order(
            order, str(uuid4()), 'customer_cancelled', '',
        )
        self.assertFalse(order.lines)
        self.assertEqual(order.state, 'draft')

    def test_cancel_five_then_add_one_has_complete_timeline(self):
        order = self._kitchen_order(quantity=5)
        original = order.lines.ensure_one()
        product = original.product_id
        keeper_product = self.env['product.template'].create({
            'name': 'Timeline keeper', 'available_in_pos': True, 'list_price': 1,
        }).product_variant_id
        self.env['pos.order.line'].create({
            'order_id': order.id,
            'product_id': keeper_product.id,
            'qty': 1,
            'price_unit': 1,
            'price_subtotal': 1,
            'price_subtotal_incl': 1,
            'full_product_name': keeper_product.display_name,
        })
        original.write({'qty': 0})
        cancel = {
            'action_uuid': str(uuid4()),
            'action_type': 'line_change',
            'lines': [{
                'line_uuid': original.uuid,
                'expected_quantity': 5,
                'new_quantity': 0,
                'reason_code': 'wrong_order',
                'reason_note': '',
            }],
        }
        State = self.env['baseer.print.preparation.state']
        State._apply_action(order, cancel)
        replacement = self.env['pos.order.line'].create({
            'order_id': order.id,
            'product_id': product.id,
            'uuid': str(uuid4()),
            'qty': 1,
            'price_unit': 10,
            'price_subtotal': 10,
            'price_subtotal_incl': 10,
            'full_product_name': product.display_name,
        })
        add_again = {
            'action_uuid': str(uuid4()),
            'action_type': 'line_change',
            'lines': [{
                'line_uuid': replacement.uuid,
                'expected_quantity': 0,
                'new_quantity': 1,
                'reason_code': '',
                'reason_note': '',
            }],
        }
        State._apply_action(order, add_again)
        timeline = self.env['baseer.print.preparation.event'].sudo().search([
            ('order_id', '=', order.id), ('product_id', '=', product.id),
        ], order='id')
        self.assertEqual(timeline.mapped('action'), ['new', 'cancel', 'new'])
        self.assertEqual(timeline.mapped('new_quantity'), [5, 0, 1])

    def test_shared_category_prints_to_both_and_keeps_original_destinations(self):
        self._enable()
        self.agent.with_context(baseer_print_internal=True).write({'agent_version': '1.5.16'})
        category, extra_category = self.env['pos.category'].create([
            {'name': 'Shared salad category'}, {'name': 'Additional matching category'},
        ])
        routes = self.env['baseer.print.route'].create([
            {'pos_config_id': self.config.id, 'printer_id': self.kitchen_a.id,
             'pos_category_ids': [Command.set([category.id, extra_category.id])], 'copies': 1},
            {'pos_config_id': self.config.id, 'printer_id': self.kitchen_b.id,
             'pos_category_ids': [Command.link(category.id)], 'copies': 2},
        ])
        order = self._order(2)
        order.tracking_number = '1011'
        order.lines.product_id.product_tmpl_id.write({
            'pos_categ_ids': [Command.set([category.id, extra_category.id])],
        })
        State = self.env['baseer.print.preparation.state']
        Event = self.env['baseer.print.preparation.event']
        Job = self.env['baseer.print.job']
        action = self._preparation_action(order, 0, 2)
        result = State._apply_action(order, action)
        events = Event.sudo().browse(result['event_ids'])
        jobs = Job.sudo().browse(result['job_ids'])
        self.assertEqual(len(events), 1)
        self.assertEqual(len(jobs), 2)
        self.assertEqual(set(jobs.mapped('printer_id').ids), {self.kitchen_a.id, self.kitchen_b.id})
        self.assertEqual({j.printer_id.id: j.payload['printer']['copies'] for j in jobs},
                         {self.kitchen_a.id: 1, self.kitchen_b.id: 2})
        self.assertTrue(all(len(j.payload['lines']) == 1 for j in jobs))
        self.assertEqual({job.payload['order']['reference'] for job in jobs},
                         {order.pos_reference or order.name})
        self.assertEqual({job.payload['order']['tracking_number'] for job in jobs}, {f'{order.session_id.id}-1'})
        self.assertEqual(set(Event._retry_events(action).job_ids.ids), set(jobs.ids))
        self.assertEqual(len(Job.sudo().search([('source_order_id', '=', order.id),
                                                 ('ticket_type', '=', 'preparation')])), 2)
        self.assertEqual(len(State.sudo().search([('order_id', '=', order.id)])), 2)

        # Later configuration changes cannot redirect updates or cancellations.
        routes.write({'active': False})
        order.lines.write({'qty': 3})
        change = State._apply_action(order, self._preparation_action(order, 2, 3))
        changed_jobs = Job.sudo().browse(change['job_ids'])
        self.assertEqual(set(changed_jobs.mapped('printer_id').ids), {self.kitchen_a.id, self.kitchen_b.id})
        self.assertTrue(all(j.payload['lines'][0]['action'] == 'add' for j in changed_jobs))
        order.lines.write({'qty': 0})
        order.write({'amount_total': 0, 'amount_tax': 0})
        cancel = State._apply_action(order, self._preparation_action(order, 3, 0, 'customer_cancelled'))
        cancel_jobs = Job.sudo().browse(cancel['job_ids'])
        self.assertEqual(set(cancel_jobs.mapped('printer_id').ids), {self.kitchen_a.id, self.kitchen_b.id})
        self.assertTrue(all(j.payload['lines'][0]['action'] == 'cancel' for j in cancel_jobs))
        self.assertFalse(State.sudo().search([('order_id', '=', order.id)]))

    def test_kitchen_order_type_compatibility(self):
        order = self._order(1)
        order.write({
            'tracking_number': '1011',
            'pos_reference': 'POS/QA/000011',
            'preset_id': self.env['pos.preset'].create({'name': 'هنقرستيشن'}).id,
        })
        Job = self.env['baseer.print.job']
        for version in ('1.5.12', '', '1.5.15', '1.5.18', '1.5.21'):
            with self.subTest(version=version):
                self.agent.with_context(baseer_print_internal=True).write({'agent_version': version})
                payload = Job._job_payload('preparation', order, self.kitchen_a)['order']
                self.assertEqual(payload['tracking_number'], f'{order.session_id.id}-1')
                self.assertEqual(payload['reference'], 'POS/QA/000011')
                self.assertEqual(payload.get('order_type'), 'هنقرستيشن')
        receipt = Job._job_payload('receipt', order, self.kitchen_a)['order']
        self.assertEqual(receipt['reference'], 'POS/QA/000011')
        self.assertNotIn('order_type', receipt)

    def test_kitchen_tracking_number_in_both_modes_and_every_change(self):
        self.agent.with_context(baseer_print_internal=True).write({'agent_version': '1.5.16'})
        State = self.env['baseer.print.preparation.state']
        Job = self.env['baseer.print.job']
        for restaurant in (False, True):
            with self.subTest(restaurant=restaurant):
                self.config = self.env['pos.config'].create({
                    'name': f'Kitchen number mode {restaurant}',
                    'module_pos_restaurant': restaurant,
                })
                self._enable()
                self.env['baseer.print.route'].create({
                    'pos_config_id': self.config.id, 'printer_id': self.kitchen_a.id,
                })
                order = self._order(3)
                order.write({'tracking_number': '1011', 'pos_reference': 'POS/QA/000011'})
                first_job = Job.browse()
                for previous, target, expected_action in (
                    (0, 3, 'new'), (3, 4, 'add'), (4, 2, 'reduce'), (2, 0, 'cancel'),
                ):
                    order.lines.write({'qty': target})
                    order.write({'amount_total': target * 10, 'amount_tax': 0})
                    action = self._preparation_action(
                        order, previous, target, 'customer_cancelled' if not target else False,
                    )
                    result = State._apply_action(order, action)
                    job = Job.browse(result['job_ids']).ensure_one()
                    self.assertEqual(job.payload['order']['tracking_number'], f'{order.session_id.id}-1')
                    self.assertEqual(job.payload['order']['reference'], 'POS/QA/000011')
                    self.assertEqual(job.payload['lines'][0]['action'], expected_action)
                    self.assertEqual(job.payload['lines'][0]['new_quantity'], target)
                    self.assertEqual(
                        self.env['baseer.print.preparation.event']._retry_events(action).job_ids.ids,
                        result['job_ids'],
                    )
                    if not first_job:
                        first_job = job
                frozen = copy.deepcopy(first_job.payload)
                order.tracking_number = '2022'
                first_job.write({'state': 'done', 'completed_at': fields.Datetime.now()})
                first_job.action_reprint()
                reprint = Job.search([('reprint_of_id', '=', first_job.id)])
                self.assertEqual(reprint.payload, frozen)
                self.assertEqual(reprint.payload['order']['tracking_number'], f'{order.session_id.id}-1')

    def test_whole_kitchen_cancellation_keeps_number_in_both_modes(self):
        self.agent.with_context(baseer_print_internal=True).write({'agent_version': '1.5.16'})
        Job = self.env['baseer.print.job']
        for restaurant in (False, True):
            with self.subTest(restaurant=restaurant):
                self.config = self.env['pos.config'].create({
                    'name': f'Cancelled kitchen number mode {restaurant}',
                    'module_pos_restaurant': restaurant,
                })
                order = self._kitchen_order(quantity=2)
                order.write({'tracking_number': '2008', 'pos_reference': 'POS/QA/000008'})
                order.baseer_cancel_with_preparation(
                    self.config.current_session_id.id, 'wrong_order', False,
                )
                job = Job.search([
                    ('source_order_id', '=', order.id), ('cancellation_id', '!=', False),
                ]).ensure_one()
                self.assertEqual(job.payload['order']['tracking_number'], f'{order.session_id.id}-1')
                self.assertEqual(job.payload['order']['reference'], 'POS/QA/000008')
                self.assertEqual(job.payload['lines'][0]['action'], 'cancel')
                self.assertEqual(order.state, 'cancel')

    def test_kitchen_missing_number_does_not_infer_one_from_reference(self):
        # An open session at module upgrade keeps the native ticket forever.
        self.config.open_ui()
        session = self.config.current_session_id
        self.env.cr.execute("UPDATE pos_session SET baseer_ticket_enabled = FALSE WHERE id = %s", (session.id,))
        session.invalidate_recordset(['baseer_ticket_enabled'])
        order = self._order()
        order.write({'tracking_number': False, 'pos_reference': '261-39-001011'})
        payload = self.env['baseer.print.job']._job_payload('preparation', order, self.kitchen_a)
        self.assertNotIn('tracking_number', payload['order'])
        self.assertEqual(payload['order']['reference'], '261-39-001011')
        test_payload = self.env['baseer.print.job']._job_payload('test', False, self.kitchen_a)
        self.assertNotIn('tracking_number', test_payload['order'])
        order.tracking_number = '1011'
        legacy = self.env['baseer.print.job']._job_payload('preparation', order, self.kitchen_a)
        self.assertEqual(legacy['order']['tracking_number'], '1011')

    def test_kitchen_metadata_is_independent_of_agent_layout_version(self):
        order = self._order()
        order.write({'tracking_number': '1011', 'pos_reference': 'POS/QA/000011'})
        for version in ('1.4.6', '', 'invalid'):
            self.agent.with_context(baseer_print_internal=True).write({'agent_version': version})
            payload = self.env['baseer.print.job']._job_payload('preparation', order, self.kitchen_a)
            self.assertEqual(payload['order']['reference'], 'POS/QA/000011')
            self.assertEqual(payload['order']['tracking_number'], f'{order.session_id.id}-1')

    def test_legacy_enqueue_keeps_both_kitchens_on_update(self):
        self._enable()
        category = self.env['pos.category'].create({'name': 'Legacy shared destination'})
        routes = self.env['baseer.print.route'].create([
            {'pos_config_id': self.config.id, 'printer_id': printer.id,
             'pos_category_ids': [Command.link(category.id)]}
            for printer in (self.kitchen_a, self.kitchen_b)
        ])
        order = self._order(1)
        order.lines.product_id.product_tmpl_id.write({'pos_categ_ids': [Command.link(category.id)]})
        State = self.env['baseer.print.preparation.state']
        Job = self.env['baseer.print.job']
        State._enqueue_order(order, str(uuid4()))
        states = State.sudo().search([('order_id', '=', order.id)])
        self.assertEqual(set(states.mapped('printer_id').ids), {self.kitchen_a.id, self.kitchen_b.id})
        routes.write({'active': False})
        order.lines.write({'qty': 2})
        State._enqueue_order(order, str(uuid4()))
        jobs = Job.sudo().search([('source_order_id', '=', order.id), ('ticket_type', '=', 'preparation')])
        self.assertEqual(len(jobs), 4)
        for printer in (self.kitchen_a, self.kitchen_b):
            self.assertEqual(len(jobs.filtered(lambda j: j.printer_id == printer)), 2)

    def test_shared_kitchen_order_cancellation_notifies_both_printers(self):
        self._enable()
        category = self.env['pos.category'].create({'name': 'Shared cancellation category'})
        self.env['baseer.print.route'].create([
            {'pos_config_id': self.config.id, 'printer_id': printer.id,
             'pos_category_ids': [Command.link(category.id)]}
            for printer in (self.kitchen_a, self.kitchen_b)
        ])
        order = self._order(1)
        order.session_id.write({'state': 'opened'})
        order.lines.product_id.product_tmpl_id.write({'pos_categ_ids': [Command.link(category.id)]})
        State = self.env['baseer.print.preparation.state']
        State._apply_action(order, self._preparation_action(order, 0, 1))
        order.baseer_cancel_with_preparation(order.session_id.id, 'wrong_order', False)
        cancellation = self.env['baseer.print.cancellation'].search([('order_id', '=', order.id)])
        self.assertEqual(len(cancellation), 1)
        self.assertEqual(set(cancellation.job_ids.mapped('printer_id').ids),
                         {self.kitchen_a.id, self.kitchen_b.id})
        destinations = cancellation.snapshot['destinations']
        self.assertEqual(len(destinations), 2)
        self.assertTrue(all(len(destination['lines']) == 1 for destination in destinations))

    def test_preparation_action_is_idempotent_and_rejects_stale_quantity(self):
        self._enable()
        self.env['baseer.print.route'].create({
            'pos_config_id': self.config.id, 'printer_id': self.kitchen_a.id,
            'pos_category_id': False, 'copies': 1,
        })
        order = self._order(5)
        State = self.env['baseer.print.preparation.state']
        action = self._preparation_action(order, 0, 5)
        State._apply_action(order, action)
        retry = self.env['baseer.print.preparation.event']._retry_events(action)
        self.assertEqual(len(retry), 1)
        self.assertEqual(len(retry.job_ids), 1)
        stale = self._preparation_action(order, 4, 1)
        order.lines.write({'qty': 1})
        with self.assertRaises(ValidationError):
            State._apply_action(order, stale)

    def test_preparation_event_is_immutable_and_free_product_is_allowed(self):
        self._enable()
        self.env['baseer.print.route'].create({
            'pos_config_id': self.config.id, 'printer_id': self.kitchen_a.id,
            'pos_category_id': False, 'copies': 1,
        })
        order = self._order(1)
        order.lines.write({
            'price_unit': 0, 'price_subtotal': 0, 'price_subtotal_incl': 0,
        })
        action = self._preparation_action(order, 0, 1)
        result = self.env['baseer.print.preparation.state']._apply_action(order, action)
        event = self.env['baseer.print.preparation.event'].sudo().browse(result['event_ids'])
        self.assertEqual(event.action, 'new')
        with self.assertRaises(AccessError):
            event.write({'reason_note': 'changed'})
        with self.assertRaises(AccessError):
            event.unlink()
        with self.assertRaises(AccessError):
            self.env['baseer.print.preparation.event'].sudo().create({})

    def test_paid_and_refund_orders_reject_preparation_actions(self):
        self._enable()
        paid = self._order(1)
        paid.write({'state': 'paid'})
        with self.assertRaises(AccessError):
            self.env['baseer.print.preparation.state']._apply_action(
                paid, self._preparation_action(paid, 0, 1),
            )
        refund = self._order(1)
        refund.write({'is_refund': True})
        with self.assertRaises(AccessError):
            self.env['baseer.print.preparation.state']._apply_action(
                refund, self._preparation_action(refund, 0, 1),
            )

    def test_printed_kitchen_order_requires_atomic_cancellation(self):
        order = self._kitchen_order()
        with self.assertRaises(AccessError):
            order.action_pos_order_cancel()

        result = order.baseer_cancel_with_preparation(
            self.config.current_session_id.id, 'wrong_order', False)
        event = self.env['baseer.print.cancellation'].search([('order_id', '=', order.id)])
        jobs = self.env['baseer.print.job'].search([('cancellation_id', '=', event.id)])
        self.assertEqual(order.state, 'cancel')
        self.assertEqual(event.reason_code, 'wrong_order')
        self.assertEqual(len(jobs), 1)
        self.assertEqual(result['cancellation_ids'], [event.id])
        self.assertEqual(jobs.payload['cancellation']['reason_code'], 'wrong_order')
        self.assertEqual(jobs.payload['lines'][0]['action'], 'cancel')
        with self.assertRaises(AccessError):
            event.write({'reason_code': 'staff_error'})

    def test_batch_cancellation_keeps_each_order_reason(self):
        first = self._kitchen_order()
        second = self._order(1)
        second.session_id.write({'state': 'opened'})
        self.env['baseer.print.preparation.state']._enqueue_order(second, 'kitchen-second-send')
        (first | second).baseer_cancel_with_preparation_reasons(
            self.config.current_session_id.id,
            {
                str(first.id): {'reason_code': 'wrong_order', 'reason_note': ''},
                str(second.id): {'reason_code': 'staff_error', 'reason_note': ''},
            },
        )
        events = self.env['baseer.print.cancellation'].search([
            ('order_id', 'in', (first | second).ids),
        ])
        self.assertEqual(first.state, 'cancel')
        self.assertEqual(second.state, 'cancel')
        self.assertEqual(
            {event.order_id.id: event.reason_code for event in events},
            {first.id: 'wrong_order', second.id: 'staff_error'},
        )

    def test_batch_kitchen_cancel_rejects_payment_without_partial_cancellation(self):
        first = self._kitchen_order()
        second = self._order(1)
        self.env['baseer.print.preparation.state']._enqueue_order(second, str(uuid4()))
        payment = self.env['pos.payment'].create({
            'pos_order_id': second.id, 'amount': 0,
            'payment_method_id': self.config.payment_method_ids[:1].id,
        })
        with self.assertRaisesRegex(ValidationError, 'payments'):
            (first | second).baseer_cancel_with_preparation_reasons(
                first.session_id.id, {str(order.id): {'reason_code': 'wrong_order', 'reason_note': ''}
                                      for order in first | second},
            )
        self.assertEqual(first.state, 'draft')
        self.assertEqual(second.state, 'draft')
        self.assertEqual(second.payment_ids, payment)
        self.assertFalse(self.env['baseer.print.cancellation'].search([
            ('order_id', 'in', (first | second).ids),
        ]))

    def test_kitchen_cancel_rejects_refund_paid_balance_and_linked_move(self):
        order = self._kitchen_order()
        for vals in ({'amount_paid': 1}, {'amount_return': 1}, {'is_refund': True}):
            order.write(vals)
            with self.assertRaisesRegex(ValidationError, 'payments'):
                order.baseer_cancel_with_preparation(order.session_id.id, 'wrong_order', '')
            self.assertEqual(order.state, 'draft')
            order.write({'amount_paid': 0, 'amount_return': 0, 'is_refund': False})
        move = self.env['account.move'].create({
            'journal_id': self.config.invoice_journal_id.id, 'company_id': self.company.id,
        })
        order.account_move = move
        with self.assertRaisesRegex(ValidationError, 'invoice'):
            order.baseer_cancel_with_preparation(order.session_id.id, 'wrong_order', '')
        self.assertEqual(order.state, 'draft')
        self.assertFalse(self.env['baseer.print.cancellation'].search([('order_id', '=', order.id)]))

    def test_printed_kitchen_order_cannot_be_cancelled_by_direct_state_write(self):
        order = self._kitchen_order()
        with self.assertRaises(AccessError):
            order.write({'state': 'cancel'})
        self.assertEqual(order.state, 'draft')
        self.assertFalse(self.env['baseer.print.cancellation'].search([('order_id', '=', order.id)]))

    def test_printed_kitchen_order_cannot_be_deleted_without_cancellation_event(self):
        order = self._kitchen_order()
        with self.assertRaises(AccessError):
            order.unlink()
        self.assertTrue(order.exists())
        self.assertFalse(self.env['baseer.print.cancellation'].search([('order_id', '=', order.id)]))

    def test_other_cancellation_reason_requires_description(self):
        order = self._kitchen_order()
        with self.assertRaises(ValidationError):
            order.baseer_cancel_with_preparation(self.config.current_session_id.id, 'other', '')
        self.assertEqual(order.state, 'draft')
        self.assertFalse(self.env['baseer.print.cancellation'].search([('order_id', '=', order.id)]))

    def test_atomic_cancellation_rolls_back_when_native_cancel_fails(self):
        order = self._kitchen_order()
        with self.env.cr.savepoint(), patch.object(type(order), '_baseer_native_action_pos_order_cancel', side_effect=AccessError('native failure')):
            with self.assertRaises(AccessError):
                order.baseer_cancel_with_preparation(self.config.current_session_id.id, 'staff_error', False)
        self.assertEqual(order.state, 'draft')
        self.assertFalse(self.env['baseer.print.cancellation'].search([('order_id', '=', order.id)]))
        self.assertFalse(self.env['baseer.print.job'].search([('source_order_id', '=', order.id), ('cancellation_id', '!=', False)]))

    def test_cancellation_requires_the_matching_open_session(self):
        order = self._kitchen_order()
        other_config = self.env['pos.config'].create({'name': 'Cancellation other POS'})
        other_config.open_ui()
        with self.assertRaises(AccessError):
            order.baseer_cancel_with_preparation(other_config.current_session_id.id, 'staff_error', False)
        self.assertEqual(order.state, 'draft')

    def test_offline_agent_keeps_cancellation_job_pending(self):
        order = self._kitchen_order()
        self.agent.with_context(baseer_print_internal=True).write({'state': 'offline'})
        order.baseer_cancel_with_preparation(self.config.current_session_id.id, 'customer_cancelled', False)
        job = self.env['baseer.print.job'].search([('source_order_id', '=', order.id), ('cancellation_id', '!=', False)])
        self.assertEqual(job.state, 'pending')

    def _closed_session_with_report(self):
        self._enable()
        self.config.baseer_print_session_close_report = True
        order = self._order(3)
        payment_method = self.config.payment_method_ids[:1]
        self.assertTrue(payment_method)
        self.env['pos.payment'].create({
            'pos_order_id': order.id,
            'payment_method_id': payment_method.id,
            'amount': 30,
        })
        order.write({'state': 'done', 'amount_paid': 30})
        cancelled = self._order(1)
        cancelled.write({'state': 'cancel'})
        session = order.session_id
        session.write({
            'start_at': fields.Datetime.now() - timedelta(hours=2, minutes=15),
            'stop_at': fields.Datetime.now(),
            'state': 'closed',
        })
        return session, payment_method

    def test_session_closing_report_is_aggregate_idempotent_and_complete(self):
        session, payment_method = self._closed_session_with_report()
        Job = self.env['baseer.print.job']
        with patch.object(type(session), '_get_closed_orders', side_effect=AssertionError('must not load orders')):
            first = Job._enqueue_session_close(session)
            second = Job._enqueue_session_close(session)
        self.assertEqual(first, second)
        self.assertEqual(first.ticket_type, 'session_close')
        self.assertEqual(first.source_session_id, session)
        self.assertEqual(first.payload['printer']['copies'], 1)
        self.assertEqual(first.payload['summary']['invoice_count'], 1)
        self.assertEqual(first.payload['summary']['refund_count'], 0)
        self.assertEqual(first.payload['summary']['payment_total'], '30.00')
        self.assertEqual(first.payload['summary']['total_amount'], '30.00')
        self.assertEqual(first.payload['summary']['average_invoice'], '30.00')
        self.assertEqual(first.payload['summary']['cancelled_orders'], 1)
        self.assertEqual(first.payload['summary']['cancellation_count'], 1)
        self.assertEqual(first.payload['session']['duration_label'], '02:15')
        self.assertEqual(first.payload['payments'], [{
            'method': payment_method.display_name,
            'amount': '30.00',
        }])

    def test_whatsapp_closing_report_shows_invoice_and_guest_averages(self):
        session, _payment_method = self._closed_session_with_report()
        session.order_ids.filtered(lambda order: order.state != 'cancel').write({'customer_count': 3})

        action = session.action_baseer_open_whatsapp_closing_report()
        report = parse_qs(urlparse(action['url']).query)['text'][0]

        self.assertIn('معدل الفاتورة: 30.00', report)
        self.assertIn('إجمالي الضيوف: 3', report)
        self.assertIn('متوسط إنفاق الضيف: 10.00', report)

    def test_session_closing_report_can_be_enqueued_by_regular_pos_user(self):
        session, _payment_method = self._closed_session_with_report()
        pos_user = self.env['res.users'].create({
            'name': 'Closing report cashier',
            'login': 'closing-report-cashier',
            'company_id': self.company.id,
            'company_ids': [Command.set([self.company.id])],
            'group_ids': [Command.set([
                self.env.ref('base.group_user').id,
                self.env.ref('point_of_sale.group_pos_user').id,
            ])],
        })
        job = self.env['baseer.print.job'].with_user(pos_user)._enqueue_session_close(
            session.with_user(pos_user)
        )
        self.assertEqual(job.source_session_id, session)
        self.assertEqual(job.payload['summary']['invoice_count'], 1)

    def test_session_closing_report_original_is_unique_when_printer_changes(self):
        session, _payment_method = self._closed_session_with_report()
        Job = self.env['baseer.print.job']
        original = Job._enqueue_session_close(session)
        original.idempotency_key = Job._canonical_key('session-close', session.id, self.receipt.id)
        self.config.baseer_receipt_printer_id = self.kitchen_b
        repeated = Job._enqueue_session_close(session)
        self.assertEqual(repeated, original)
        self.assertEqual(repeated.printer_id, self.receipt)

    def test_session_closing_report_is_not_created_before_successful_close(self):
        self._enable()
        self.config.baseer_print_session_close_report = True
        session = self._order().session_id
        self.assertNotEqual(session.state, 'closed')
        self.assertFalse(self.env['baseer.print.job']._enqueue_session_close(session))

    def test_session_closing_report_counts_authoritative_refund_flag(self):
        self._enable()
        self.config.baseer_print_session_close_report = True
        refund = self._order(1)
        refund.write({'state': 'done', 'amount_total': 0, 'is_refund': True})
        session = refund.session_id
        session.write({'state': 'closed', 'stop_at': fields.Datetime.now()})
        payload = self.env['baseer.print.job']._session_close_payload(session, self.receipt)
        self.assertEqual(payload['summary']['invoice_count'], 1)
        self.assertEqual(payload['summary']['refund_count'], 1)

    def test_manager_recovery_reprints_a_terminal_session_report_once(self):
        session, _payment_method = self._closed_session_with_report()
        original = self.env['baseer.print.job']._enqueue_session_close(session)
        original.write({'state': 'done', 'completed_at': fields.Datetime.now()})
        action = session.action_baseer_print_closing_report()
        reprint = self.env['baseer.print.job'].browse(action['res_id'])
        self.assertEqual(reprint.reprint_of_id, original)
        self.assertEqual(reprint.source_session_id, session)
        self.assertEqual(reprint.payload, original.payload)

    def _current_report_session(self, state='paid'):
        cashier, order = self._cashier_native_receipt_order(state=state)
        session = order.session_id
        session.write({'state': 'opened', 'user_id': cashier.id, 'start_at': fields.Datetime.now() - timedelta(hours=1)})
        return cashier, order, session.with_user(cashier)

    def test_current_report_cashier_snapshot_is_immutable_and_idempotent(self):
        cashier, order, session = self._current_report_session()
        before = order.read(['state', 'amount_total', 'nb_print', 'account_move', 'write_date'])
        before_session = session.read(['state', 'stop_at', 'write_date'])
        snapshot = session.baseer_prepare_current_report()
        self.assertFalse(snapshot['report']['session']['closed_at'])
        self.assertTrue(snapshot['report']['session']['as_of'])
        self.assertEqual(snapshot['report']['summary']['total_amount'], '10.00')
        # A later committed-equivalent sale in this transaction must not replace
        # the values the cashier rendered from the first signed snapshot.
        later = self._order(2)
        later.write({'state': 'paid', 'amount_paid': 20})
        image = self._native_receipt_sample()
        first = session.baseer_enqueue_current_report(snapshot['token'], image)
        second = session.baseer_enqueue_current_report(snapshot['token'], image)
        self.assertEqual(first['job_id'], second['job_id'])
        job = self.env['baseer.print.job'].browse(first['job_id'])
        self.assertEqual(job.ticket_type, 'session_report')
        self.assertFalse(job.source_order_id)
        self.assertEqual(job.source_session_id, session)
        self.assertEqual(job.payload['report_snapshot']['summary']['total_amount'], '10.00')
        self.assertEqual(job.payload['requested_by'], cashier.id)
        self.assertEqual(before, order.read(['state', 'amount_total', 'nb_print', 'account_move', 'write_date']))
        self.assertEqual(before_session, session.read(['state', 'stop_at', 'write_date']))
        fresh = session.baseer_prepare_current_report()
        self.assertEqual(fresh['report']['summary']['total_amount'], '30.00')
        self.assertNotEqual(first['job_id'], session.baseer_enqueue_current_report(fresh['token'], image)['job_id'])

    def test_current_report_matches_closing_engine_with_split_payment_and_refund(self):
        second_method = self.env['pos.payment.method'].create({'name': 'Report bank', 'company_id': self.company.id})
        self.config.write({'payment_method_ids': [Command.link(second_method.id)]})
        _cashier, order, session = self._current_report_session()
        first_method = self.config.payment_method_ids.filtered(lambda method: method != second_method)[:1]
        self.env['pos.payment'].create([
            {'pos_order_id': order.id, 'payment_method_id': first_method.id, 'amount': 6},
            {'pos_order_id': order.id, 'payment_method_id': second_method.id, 'amount': 4},
        ])
        refund = self._order(-1)
        refund.write({'state': 'paid', 'amount_paid': -10, 'is_refund': True})
        self.env['pos.payment'].create({'pos_order_id': refund.id, 'payment_method_id': first_method.id, 'amount': -10})
        self._order(100)  # Draft is excluded.
        cancelled = self._order(100)
        cancelled.state = 'cancel'
        report = session.baseer_prepare_current_report()['report']
        original = self.env['baseer.print.job']._session_close_payload(session)
        self.assertEqual(report['summary'], original['summary'])
        self.assertEqual(report['payments'], original['payments'])
        self.assertEqual(report['summary']['total_amount'], '0.00')
        self.assertEqual(report['summary']['payment_total'], '0.00')
        self.assertEqual(report['summary']['invoice_count'], 2)
        self.assertEqual(report['summary']['refund_count'], 1)
        self.assertEqual(report['summary']['cancelled_orders'], 1)
        self.assertEqual({row['amount'] for row in report['payments']}, {'-4.00', '4.00'})

    def test_current_report_empty_session_is_zero(self):
        _cashier, _order, session = self._current_report_session(state='draft')
        report = session.baseer_prepare_current_report()['report']
        self.assertEqual(report['summary']['invoice_count'], 0)
        self.assertEqual(report['summary']['total_amount'], '0.00')
        self.assertEqual(report['payments'], [])

    def test_current_report_rejects_other_cashier_and_closed_session(self):
        _cashier, _order, session = self._current_report_session()
        other = self._native_receipt_cashier()
        with self.assertRaises(AccessError):
            session.with_user(other).baseer_prepare_current_report()
        session.sudo().write({'state': 'closed', 'stop_at': fields.Datetime.now()})
        with self.assertRaises(ValidationError):
            session.baseer_prepare_current_report()

    def test_current_report_rejects_inactive_company_and_non_pos_user(self):
        _cashier, _order, session = self._current_report_session()
        other_company = self.env['res.company'].create({'name': 'Current report isolated company'})
        manager = self.env.user
        with self.assertRaises(AccessError):
            session.with_user(manager).with_context(allowed_company_ids=other_company.ids).baseer_prepare_current_report()
        outsider = self.env['res.users'].with_context(no_reset_password=True).create({
            'name': 'Report outsider', 'login': 'report-outsider',
            'company_id': self.company.id, 'company_ids': [Command.set(self.company.ids)],
            'group_ids': [Command.set([self.env.ref('base.group_user').id])],
        })
        with self.assertRaises(AccessError):
            session.with_user(outsider).baseer_prepare_current_report()

    def test_current_report_rejects_tampered_expired_and_transferred_tokens(self):
        _cashier, _order, session = self._current_report_session()
        snapshot = session.baseer_prepare_current_report()
        image = self._native_receipt_sample()
        encoded, signature = snapshot['token'].rsplit('.', 1)
        with self.assertRaises(AccessError):
            session.baseer_enqueue_current_report(encoded + '.' + '0' * len(signature), image)
        with patch('odoo.addons.baseer_pos_print_bridge.models.pos_session.time.time', return_value=snapshot['expires_at'] + 1):
            with self.assertRaises(AccessError):
                session.baseer_enqueue_current_report(snapshot['token'], image)
        # Even a manager able to read this session cannot reuse another user's token.
        with self.assertRaises(AccessError):
            session.with_user(self.env.user).baseer_enqueue_current_report(snapshot['token'], image)

    def test_current_report_rejects_unsupported_or_unauthorized_printer(self):
        _cashier, _order, session = self._current_report_session()
        self.agent.with_context(baseer_print_internal=True).write({'agent_version': '1.3.0'})
        snapshot = session.baseer_prepare_current_report()
        self.assertFalse(snapshot['print_available'])
        with self.assertRaises(ValidationError):
            session.baseer_enqueue_current_report(snapshot['token'], self._native_receipt_sample())
        self.agent.with_context(baseer_print_internal=True).write({'agent_version': '1.4.6'})
        self.receipt.active = False
        snapshot = session.baseer_prepare_current_report()
        self.assertFalse(snapshot['print_available'])
        with self.assertRaises(ValidationError):
            session.baseer_enqueue_current_report(snapshot['token'], self._native_receipt_sample())

    def test_current_report_preview_without_printing_does_not_mutate_operations(self):
        _cashier, order, session = self._current_report_session()
        self.config.baseer_direct_print_enabled = False
        before_order = order.read(['state', 'amount_total', 'nb_print', 'account_move', 'write_date'])
        before_session = session.read(['state', 'stop_at', 'write_date'])
        Job = self.env['baseer.print.job']
        before_jobs = Job.search_count([('source_session_id', '=', session.id)])
        snapshot = session.baseer_prepare_current_report()
        self.assertFalse(snapshot['print_available'])
        self.assertEqual(snapshot['report']['summary']['total_amount'], '10.00')
        self.assertEqual(before_jobs, Job.search_count([('source_session_id', '=', session.id)]))
        self.assertEqual(before_order, order.read(['state', 'amount_total', 'nb_print', 'account_move', 'write_date']))
        self.assertEqual(before_session, session.read(['state', 'stop_at', 'write_date']))
        with self.assertRaises(ValidationError):
            session.baseer_enqueue_current_report(snapshot['token'], self._native_receipt_sample())

    def test_current_report_raster_claim_reprint_and_purge_leave_orders_untouched(self):
        _cashier, order, session = self._current_report_session()
        image = self._native_receipt_sample()
        snapshot = session.baseer_prepare_current_report()
        result = session.baseer_enqueue_current_report(snapshot['token'], image)
        Job = self.env['baseer.print.job']
        job = Job.browse(result['job_id'])
        with self.assertRaises(ValidationError):
            session.baseer_enqueue_current_report(snapshot['token'], self._native_receipt_sample(color='black'))
        # Real polling happens in a later transaction. Here PostgreSQL NOW()
        # remains the TransactionCase start time while Python's clock advances.
        job.available_at = fields.Datetime.now() - timedelta(minutes=5)
        claimed = Job._claim_for_agent(self.agent)
        self.assertEqual(claimed['id'], job.id)
        self.assertEqual(claimed['payload']['schema'], 4)
        self.assertEqual(claimed['payload']['ticket_type'], 'receipt')
        self.assertEqual(claimed['payload']['receipt_image']['base64'], image)
        job._complete_for_agent(self.agent, claimed['lease_token'])
        self.assertFalse(order.nb_print)
        job.action_reprint()
        reprint = Job.search([('reprint_of_id', '=', job.id)])
        self.assertEqual(reprint.receipt_image_sha256, job.receipt_image_sha256)
        self.assertEqual(reprint.receipt_image, job.receipt_image)
        job.completed_at = fields.Datetime.now() - timedelta(days=2)
        Job._purge_accepted_native_receipt_images()
        self.assertFalse(job.receipt_image)
        self.assertTrue(job.receipt_image_purged_at)
        self.assertTrue(reprint.receipt_image)  # Pending job remains printable.
        with self.assertRaises(ValidationError):
            job.action_reprint()
