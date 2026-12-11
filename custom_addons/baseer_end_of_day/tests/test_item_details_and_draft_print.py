import hashlib
import io
from datetime import date, datetime, time, timedelta
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

from PIL import Image

from odoo import Command, fields
from odoo.exceptions import AccessError, ValidationError
from odoo.tests.common import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestEndDayItemDetailsAndDraftPrint(TransactionCase):
    business_date = date(2026, 9, 15)

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        cls.other_company = cls.env['res.company'].create({'name': 'Other end-day expense company'})
        cls.cashier, cls.accountant, cls.other_user = cls.env['res.users'].create([
            {
                'name': f'End-day item {role}',
                'login': f'end-day-item-details-{role}',
                'company_id': cls.company.id,
                'company_ids': [Command.set((cls.company | cls.other_company).ids)],
                'group_ids': [Command.set([cls.env.ref(group).id for group in groups])],
            }
            for role, groups in (
                ('cashier', ('base.group_user', 'point_of_sale.group_pos_user')),
                ('accountant', ('base.group_user', 'account.group_account_invoice')),
                ('internal-user', ('base.group_user',)),
            )
        ])
        cls.supplier, cls.override_supplier, cls.foreign_supplier = cls.env['res.partner'].create([
            {'name': name, 'company_id': company.id, 'supplier_rank': 1}
            for name, company in (
                ('Default supplier for end-day tests', cls.company),
                ('Other same-company supplier', cls.company),
                ('Supplier of a foreign company', cls.other_company),
            )
        ])
        cls.item, cls.plain_item = cls.env['baseer.end.day.item'].create([
            {'name': 'Weighted item test', 'english_name': 'Weighted', 'track_weight_kg': True,
             'default_supplier_id': cls.supplier.id},
            {'name': 'Plain item test'},
        ])

    def _as_cashier(self, record):
        return record.with_user(self.cashier).with_context(
            allowed_company_ids=[self.company.id, self.other_company.id],
        )

    def _new_report(self):
        return self._as_cashier(self.env['baseer.end.day.report']).create({
            'business_date': self.business_date,
        })

    def _line_values(self, **values):
        return dict(type='cash', item_id=self.item.id, amount=5.25, **values)

    def _register_printer(self):
        agent = self.env['baseer.print.agent'].create({
            'name': 'QA end-day draft receipt agent',
            'device_uid': 'end-day-draft-item-test-agent',
            'allowed_company_ids': [Command.set(self.company.ids)],
        })
        agent.with_context(baseer_print_internal=True).write({
            'state': 'online', 'last_seen_at': fields.Datetime.now(), 'agent_version': '1.4.6',
        })
        printer = self.env['baseer.print.printer'].with_context(baseer_print_discovery=True).create({
            'name': 'QA end-day receipt 80 mm',
            'agent_id': agent.id,
            'machine_identifier': 'QA-END-DAY-RECEIPT-80',
            'paper_width': '80',
            'active': True,
            'allowed_company_ids': [Command.set(self.company.ids)],
        })
        config = self.env['pos.config'].create({
            'name': 'End-day draft receipt POS', 'baseer_receipt_printer_id': printer.id,
        })
        config.open_ui()
        session = config.current_session_id.ensure_one()
        session.start_at = datetime.combine(self.business_date, time(12))
        return session, printer

    @staticmethod
    def _raster():
        width, height = 576, 80
        with Image.new('RGB', (width, height), 'white') as image, io.BytesIO() as stream:
            image.save(stream, format='JPEG')
            data = stream.getvalue()
        return data, width, height, hashlib.sha256(data).hexdigest()

    def test_item_supplier_defaults_without_overwriting_explicit_choices(self):
        line_model = self._as_cashier(self.env['baseer.end.day.line'])
        report = self._new_report()
        default_line, override_line, explicit_empty_line = line_model.create([
            self._line_values(report_id=report.id, weight_kg=1.25),
            self._line_values(report_id=report.id, supplier_id=self.override_supplier.id),
            self._line_values(report_id=report.id, supplier_id=False),
        ])
        self.assertEqual(self._as_cashier(self.item).default_supplier_id, self.supplier)
        self.assertEqual(default_line.supplier_id, self.supplier)
        self.assertEqual(override_line.supplier_id, self.override_supplier)
        self.assertFalse(explicit_empty_line.supplier_id)
        override_line.write({'amount': 6.25})
        explicit_empty_line.write({'note': 'Will provide the receipt later'})
        self.assertEqual(override_line.supplier_id, self.override_supplier)
        self.assertFalse(explicit_empty_line.supplier_id)
        self.assertEqual(default_line.weight_kg, 1.25)

    def test_cashier_cannot_configure_the_item_supplier_and_catalog_checks_company(self):
        items = self._as_cashier(self.env['baseer.end.day.item'])
        with self.assertRaises(AccessError):
            items.create({'name': 'Unauthorized catalog default', 'default_supplier_id': self.supplier.id})
        with self.assertRaises(AccessError):
            self._as_cashier(self.item).write({'default_supplier_id': self.override_supplier.id})

        accountant_items = items.with_user(self.accountant)
        with TestCase().assertRaises((AccessError, ValidationError)), self.env.cr.savepoint():
            accountant_items.create({'name': 'Foreign catalog default', 'default_supplier_id': self.foreign_supplier.id})
        with self.assertRaises(ValidationError):
            accountant_items.create({
                'name': 'Invalid advance default', 'is_advance': True, 'default_supplier_id': self.supplier.id,
            })
        self.item.with_user(self.accountant).write({'default_supplier_id': self.override_supplier.id})
        self.assertEqual(self._as_cashier(self.item).default_supplier_id, self.override_supplier)

    def test_weight_is_optional_validated_and_preserves_historical_value(self):
        report = self._new_report()
        line_model = self._as_cashier(self.env['baseer.end.day.line'])
        weighted, without_weight = line_model.create([
            self._line_values(report_id=report.id, weight_kg=1.25),
            self._line_values(report_id=report.id),
        ])
        self.assertTrue(weighted.track_weight_kg)
        self.assertFalse(without_weight.weight_kg)
        for weight in (-1, 1.234):
            with self.assertRaises(ValidationError):
                line_model.create(self._line_values(report_id=report.id, weight_kg=weight))
        with self.assertRaises(ValidationError):
            weighted.write({'weight_kg': 1.235})
        with self.assertRaises(ValidationError):
            line_model.create(dict(self._line_values(report_id=report.id, weight_kg=1), item_id=self.plain_item.id))

        self.item.track_weight_kg = False
        weighted.write({'note': 'Historical weight retained'})
        self.assertEqual(weighted.weight_kg, 1.25)

    def test_unsaved_draft_print_uses_native_queue_and_deduplicates_request(self):
        session, printer = self._register_printer()
        reports = self._as_cashier(self.env['baseer.end.day.report']).with_context(
            default_state='done', default_public=True,
        )
        jobs = self.env['baseer.print.job'].sudo()
        job_domain = [('ticket_type', '=', 'end_of_day'), ('printer_id', '=', printer.id)]
        original_reports = reports.search_count([])
        original_lines = self._as_cashier(self.env['baseer.end.day.line']).search_count([])
        key = str(uuid4())
        values = self._line_values(supplier_id=self.supplier.id, weight_kg=1.25, note='Test receipt')
        with patch.object(type(reports), '_end_day_image', return_value=self._raster()) as render:
            result = reports.action_print_draft_item(self.business_date.isoformat(), session.ids, values, key)
            duplicate = reports.action_print_draft_item(self.business_date.isoformat(), session.ids, values, key)
            render.assert_called_once()
            document = render.call_args.args[0]
            self.assertTrue(document['draft_item'])
            self.assertEqual(document['line']['weight_kg'], '1.25')
        self.assertEqual(result['tag'], 'display_notification')
        self.assertEqual(duplicate['tag'], 'display_notification')
        job = jobs.search(job_domain).ensure_one()
        self.assertEqual(job.company_id, self.company)
        self.assertEqual(job.agent_id, printer.agent_id)
        self.assertTrue(job.receipt_image_sha256)
        self.assertFalse(job.source_order_id)
        self.assertEqual(job.state, 'pending')
        # Claim uses transaction start time; make this test receipt already available.
        job.available_at = fields.Datetime.now() - timedelta(hours=1)
        claim = jobs._claim_for_agent(printer.agent_id)
        self.assertEqual(claim['id'], job.id)
        self.assertEqual(claim['payload']['schema'], 4)
        self.assertEqual(claim['payload']['document_kind'], 'end_of_day_item')
        self.assertEqual(reports.search_count([]), original_reports)
        self.assertEqual(self._as_cashier(self.env['baseer.end.day.line']).search_count([]), original_lines)

    def test_draft_print_rejects_foreign_inputs_and_users_without_reporting_access(self):
        session, printer = self._register_printer()
        reports = self._as_cashier(self.env['baseer.end.day.report'])
        foreign_reports = reports.with_context(allowed_company_ids=[self.other_company.id, self.company.id])
        values = self._line_values(supplier_id=self.supplier.id, weight_kg=1.25)
        foreign_supplier = dict(values, supplier_id=self.foreign_supplier.id)
        with patch.object(type(reports), '_end_day_image', return_value=self._raster()) as render:
            with self.assertRaises(AccessError):
                foreign_reports.action_print_draft_item(self.business_date.isoformat(), session.ids, values, str(uuid4()))
            with self.assertRaises(AccessError):
                reports.with_user(self.other_user).action_print_draft_item(
                    self.business_date.isoformat(), session.ids, values, str(uuid4()),
                )
            with TestCase().assertRaises((AccessError, ValidationError)), self.env.cr.savepoint():
                reports.action_print_draft_item(
                    self.business_date.isoformat(), session.ids, foreign_supplier, str(uuid4()),
                )
            render.assert_not_called()
        self.assertFalse(self.env['baseer.print.job'].sudo().search([
            ('ticket_type', '=', 'end_of_day'), ('printer_id', '=', printer.id),
        ]))
