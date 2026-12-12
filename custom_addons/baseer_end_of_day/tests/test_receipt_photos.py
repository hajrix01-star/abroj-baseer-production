import base64
import io
from datetime import date, datetime, time
from unittest import TestCase
from uuid import uuid4

from PIL import Image

from odoo import Command
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests.common import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestEndDayReceiptPhotos(TransactionCase):
    business_date = date(2026, 6, 10)

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        cls.other_company = cls.env['res.company'].create({'name': 'Other receipt test company'})
        (cls.company | cls.other_company).baseer_eod_auto_vendor_bill = False
        staff_companies = Command.set((cls.company | cls.other_company).ids)
        cls.cashier, cls.accountant = cls.env['res.users'].create([
            {
                'name': name,
                'login': login,
                'company_id': cls.company.id,
                'company_ids': [staff_companies],
                'group_ids': [Command.set([cls.env.ref('base.group_user').id, cls.env.ref(group).id])],
            }
            for name, login, group in (
                ('Receipt test cashier', 'eod-receipt-cashier-test', 'point_of_sale.group_pos_user'),
                ('Receipt test accountant', 'eod-receipt-accountant-test', 'account.group_account_invoice'),
            )
        ])
        cls.item = cls.env['baseer.end.day.item'].create({'name': 'Receipt expense fixture'})
        cls.advance = cls.env['baseer.end.day.item'].create({'name': 'Receipt advance fixture', 'is_advance': True})
        cls.employee = cls.env['hr.employee'].create({'name': 'Receipt employee fixture', 'company_id': cls.company.id})

    def _reports(self, company=None, user=None):
        company = company or self.company
        other = self.other_company if company == self.company else self.company
        return self.env['baseer.end.day.report'].with_user(user or self.cashier).with_context(
            allowed_company_ids=[company.id, other.id],
        )

    @staticmethod
    def _image(color='white', image_format='PNG'):
        with Image.new('RGB', (32, 24), color) as image, io.BytesIO() as stream:
            image.save(stream, format=image_format)
            return base64.b64encode(stream.getvalue()).decode('ascii')

    def _expense(self, amount=25, images=None, key=None):
        values = {'item_id': self.item.id, 'amount': amount, 'invoice_reference': 'POS-TEST-1'}
        if images is not None:
            values['receipt_uploads'] = [{'image': image} for image in images]
        if key:
            values['client_entry_key'] = key
        return values

    def _save(self, reports=None, field='cash_line_ids', amount=25, images=None):
        if reports is None:
            reports = self._reports()
        report_id = reports.save_reconciliation_report({
            'business_date': self.business_date.isoformat(),
            field: [Command.create(self._expense(amount, images))],
        }, confirm=False)
        return reports.browse(report_id)

    def _attachments(self, photos):
        return self.env['ir.attachment'].sudo().search([
            ('res_model', '=', photos._name), ('res_id', 'in', photos.ids), ('res_field', '=', 'image'),
        ])

    def test_draft_accepts_receipts_for_cash_and_custody_and_exempts_advances(self):
        reports = self._reports()
        report_id = reports.save_reconciliation_report({
            'business_date': self.business_date.isoformat(),
            'cash_line_ids': [
                Command.create(self._expense(40, [self._image()])),
                Command.create({
                    'item_id': self.advance.id, 'employee_id': self.employee.id, 'amount': 10,
                }),
            ],
            'custody_line_ids': [
                Command.create(self._expense(20, [self._image('black', 'JPEG')])),
            ],
        }, confirm=False)
        report = reports.browse(report_id)
        cash, advance = report.cash_line_ids
        self.assertTrue(advance.is_advance)
        self.assertFalse(advance.receipt_photo_ids)
        self.assertEqual((report.cash_total, report.custody_total, report.purchases_total), (50, 20, 60))
        for line in (cash, report.custody_line_ids):
            photo = line.receipt_photo_ids.ensure_one()
            self.assertEqual(photo.line_id, line)
            self.assertEqual(photo.company_id, self.company)
            with Image.open(io.BytesIO(base64.b64decode(photo.get_image()))) as image:
                self.assertEqual((image.format, image.size), ('JPEG', (32, 24)))
            self.assertTrue(photo.with_user(self.accountant).get_image())

    def test_cannot_remove_last_receipt_but_can_replace_it_in_same_save(self):
        reports = self._reports()
        report = self._save(reports, field='custody_line_ids', images=[self._image()])
        line = report.custody_line_ids.ensure_one()
        photo = line.receipt_photo_ids.ensure_one()
        attachment = self._attachments(photo).ensure_one()
        removal = {'receipt_remove_ids': photo.ids}
        with self.assertRaises(ValidationError):
            reports.save_reconciliation_report({
                'custody_line_ids': [Command.update(line.id, {**removal, 'amount': 99})],
            }, report.id, confirm=False)
        self.assertEqual(line.amount, 25)
        self.assertEqual(line.receipt_photo_ids, photo)
        self.assertTrue(attachment.exists())

        reports.save_reconciliation_report({
            'custody_line_ids': [Command.update(line.id, {
                **removal, 'receipt_uploads': [{'image': self._image('blue')}],
            })],
        }, report.id, confirm=False)
        self.assertNotEqual(line.receipt_photo_ids.ensure_one(), photo)
        self.assertFalse(attachment.exists())

    def test_legacy_draft_needs_receipt_on_edit_and_confirm(self):
        reports = self._reports()
        report = self._save(reports, images=[self._image()])
        line = report.cash_line_ids.ensure_one()
        reports.save_reconciliation_report({
            'cash_line_ids': [Command.create({
                'item_id': self.advance.id, 'employee_id': self.employee.id, 'amount': 5,
            })],
        }, report.id, confirm=False)
        config = self.env['pos.config'].create({'name': 'Legacy receipt fixture register'})
        config.open_ui()
        session = config.current_session_id
        session.start_at = datetime.combine(self.business_date, time(12))
        report.sudo().session_ids = [Command.set(session.ids)]

        # Simulate a report saved before a receipt was required.
        line._remove_receipt_photos()
        self.assertFalse(line.receipt_photo_ids)
        with self.assertRaises(ValidationError):
            reports.save_reconciliation_report({
                'cash_line_ids': [Command.update(line.id, {'amount': 50})],
            }, report.id, confirm=False)
        with self.assertRaises(ValidationError):
            reports.save_reconciliation_report({}, report.id, confirm=True)
        self.assertEqual((report.state, line.amount), ('draft', 25))

        reports.save_reconciliation_report({
            'cash_line_ids': [Command.update(line.id, {'receipt_uploads': [{'image': self._image()}]})],
        }, report.id, confirm=True)
        self.assertEqual(report.state, 'confirmed')

        # Historical confirmed reports remain readable even if predating the rule.
        line._remove_receipt_photos()
        self.assertFalse(line.receipt_photo_ids)
        self.assertEqual((report.state, report.cash_total), ('confirmed', 30))
        self.assertIsNotNone(report.get_saved_reconciliation())

    def test_failed_upload_rolls_back_amount_and_valid_upload_in_same_request(self):
        reports = self._reports()
        report = self._save(reports, images=[self._image()])
        line = report.cash_line_ids.ensure_one()
        original = line.receipt_photo_ids
        invalid_image = base64.b64encode(b'not an image').decode('ascii')
        with TestCase.assertRaises(self, ValidationError):
            reports.save_reconciliation_report({
                'cash_line_ids': [Command.update(line.id, {
                    'amount': 70,
                    'receipt_remove_ids': original.ids,
                    'receipt_uploads': [{'image': self._image('black')}, {'image': invalid_image}],
                })],
            }, report.id, confirm=False)
        self.assertEqual(line.amount, 25)
        self.assertEqual(line.receipt_photo_ids, original)
        self.assertEqual(len(self._attachments(original)), 1)

    def test_draft_limits_photos_per_expense_and_allows_replacement(self):
        reports = self._reports()
        report = self._save(reports, images=[self._image(color) for color in ('red', 'green', 'blue')])
        line = report.cash_line_ids.ensure_one()
        original = line.receipt_photo_ids
        self.assertEqual(len(original), 3)
        addition = {'receipt_uploads': [{'image': self._image('black')}]}
        with self.assertRaises(ValidationError):
            reports.save_reconciliation_report({
                'cash_line_ids': [Command.update(line.id, addition)],
            }, report.id, confirm=False)
        reports.save_reconciliation_report({
            'cash_line_ids': [Command.update(line.id, {**addition, 'receipt_remove_ids': original[:1].ids})],
        }, report.id, confirm=False)
        self.assertEqual(len(line.receipt_photo_ids), 3)
        self.assertEqual(line.receipt_photo_ids & original, original[1:])

    def test_retry_after_first_save_reuses_the_line_and_photo(self):
        reports = self._reports()
        key = str(uuid4())
        image = self._image()

        def save(report_id=False):
            return reports.save_reconciliation_report({
                'business_date': self.business_date.isoformat(),
                'cash_line_ids': [Command.create(self._expense(images=[image], key=key))],
            }, report_id, confirm=False)

        report = reports.browse(save())
        line = report.cash_line_ids.ensure_one()
        photo = line.receipt_photo_ids.ensure_one()
        self.assertEqual(save(), report.id)
        self.assertEqual(save(report.id), report.id)
        self.assertEqual(report.cash_line_ids, line)
        self.assertEqual(line.receipt_photo_ids, photo)
        self.assertEqual(report.cash_total, 25)

    def test_private_photo_uses_active_company_and_native_attachment_guards(self):
        reports = self._reports().with_context(default_public=True, default_access_token='test-token')
        report = self._save(reports, images=[self._image()])
        photo = report.cash_line_ids.receipt_photo_ids.ensure_one()
        attachment = self._attachments(photo).ensure_one()
        self.assertFalse(attachment.public)
        self.assertFalse(attachment.access_token)

        photos_in_other_company = self._reports(self.other_company).env[photo._name]
        self.assertFalse(photos_in_other_company.search([('id', '=', photo.id)]))
        with self.assertRaises(AccessError):
            photos_in_other_company.browse(photo.id).get_image()
        with self.assertRaises(AccessError):
            attachment.with_env(photos_in_other_company.env).check_access('read')
        with self.assertRaises(AccessError):
            attachment.with_env(photo.env).write({'public': True})
        with self.assertRaises(AccessError):
            photo.unlink()

    def test_confirmed_report_keeps_photo_readable_and_prevents_removal(self):
        reports = self._reports()
        report = self._save(reports, images=[self._image()])
        line = report.cash_line_ids.ensure_one()
        photo = line.receipt_photo_ids.ensure_one()
        config = self.env['pos.config'].create({'name': 'Receipt photo test cashier register'})
        config.open_ui()
        session = config.current_session_id
        session.start_at = datetime.combine(self.business_date, time(12))
        report.sudo().session_ids = [Command.set(session.ids)]
        report.sudo().action_confirm()
        self.assertEqual(report.state, 'confirmed')
        self.assertTrue(photo.get_image())
        with self.assertRaises(UserError):
            reports.save_reconciliation_report({
                'cash_line_ids': [Command.update(line.id, {'receipt_remove_ids': photo.ids})],
            }, report.id, confirm=False)
        self.assertEqual(line.receipt_photo_ids, photo)

    def test_draft_deletion_cleans_only_attached_photos(self):
        reports = self._reports()
        report = self._save(reports, images=[self._image()])
        cash_line = report.cash_line_ids.ensure_one()
        cash_photo = cash_line.receipt_photo_ids.ensure_one()
        cash_attachment = self._attachments(cash_photo).ensure_one()
        reports.save_reconciliation_report({
            'custody_line_ids': [Command.create(self._expense(images=[self._image('black')]))],
        }, report.id, confirm=False)
        custody_photo = report.custody_line_ids.receipt_photo_ids.ensure_one()
        custody_attachment = self._attachments(custody_photo).ensure_one()
        with self.assertRaises(AccessError):
            reports.save_reconciliation_report({
                'cash_line_ids': [Command.update(cash_line.id, {'receipt_remove_ids': custody_photo.ids})],
            }, report.id, confirm=False)
        cash_line.unlink()
        self.assertFalse(cash_photo.exists())
        self.assertFalse(cash_attachment.exists())
        self.assertTrue(custody_photo.exists())
        self.assertTrue(custody_attachment.exists())
        report.sudo().unlink()
        self.assertFalse(custody_photo.exists())
        self.assertFalse(custody_attachment.exists())
