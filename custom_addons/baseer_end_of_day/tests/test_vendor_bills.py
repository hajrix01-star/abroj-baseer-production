import base64
import io
from datetime import date, datetime, time
from unittest.mock import patch
from uuid import uuid4

from PIL import Image

from odoo import Command
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests.common import TransactionCase, tagged

from .receipt_fixture import receipt_uploads


@tagged('post_install', '-at_install')
class TestEndDayVendorBills(TransactionCase):
    business_date = date(2026, 6, 19)

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        cls.other_company = cls.env['res.company'].create({'name': 'Other end-day bill company'})
        cls.cashier, cls.accountant = cls.env['res.users'].create([
            {
                'name': f'End-day bill {role}',
                'login': f'eod-vendor-bill-test-{role}',
                'company_id': cls.company.id,
                'company_ids': [Command.set((cls.company | cls.other_company).ids)],
                'group_ids': [Command.set([cls.env.ref('base.group_user').id, cls.env.ref(group).id])],
            }
            for role, group in (
                ('cashier', 'point_of_sale.group_pos_user'),
                ('accountant', 'account.group_account_invoice'),
            )
        ])
        cls.expense, payable = cls.env['account.account'].create([
            {
                'name': name,
                'code': code,
                'account_type': account_type,
                'company_ids': [Command.set(cls.company.ids)],
                'reconcile': account_type == 'liability_payable',
            }
            for name, code, account_type in (
                ('End-day bill expense', '979841', 'expense'),
                ('End-day bill payable', '979842', 'liability_payable'),
            )
        ])
        cls.journal = cls.env['account.journal'].create({
            'name': 'End-day test purchases',
            'code': 'EDVBT',
            'type': 'purchase',
            'company_id': cls.company.id,
        })
        cls.supplier = cls.env['res.partner'].create({
            'name': 'End-day bill supplier',
            'company_id': cls.company.id,
            'supplier_rank': 1,
            'property_account_payable_id': payable.id,
        })
        cls.foreign_supplier = cls.env['res.partner'].create({
            'name': 'End-day bill foreign supplier',
            'company_id': cls.other_company.id,
            'supplier_rank': 1,
        })
        cls.item = cls.env['baseer.end.day.item'].create({
            'name': 'End-day bill expense item',
        })

    def _as_user(self, record, user, company=None):
        company = company or self.company
        other = self.other_company if company == self.company else self.company
        return record.with_user(user).with_context(allowed_company_ids=[company.id, other.id])

    def _report_model(self, company=None):
        return self._as_user(self.env['baseer.end.day.report'], self.cashier, company)

    @staticmethod
    def _upload(color):
        with Image.new('RGB', (32, 24), color) as image, io.BytesIO() as buffer:
            image.save(buffer, format='PNG')
            return {'image': base64.b64encode(buffer.getvalue()).decode('ascii')}

    def _line_values(self, **overrides):
        return {
            'item_id': self.item.id,
            'supplier_id': self.supplier.id,
            'amount': 57.50,
            'invoice_reference': 'EOD-TEST-SUP-57',
            'receipt_uploads': receipt_uploads(),
            **overrides,
        }

    def _save(self, line_values, report_id=False, relation='cash_line_ids', *, reports=None):
        if reports is None:
            reports = self._report_model()
        return reports.save_reconciliation_report({
            'business_date': self.business_date.isoformat(),
            relation: [Command.create(line_values)],
        }, report_id, confirm=False)

    def _bills(self, lines):
        return self.env['account.move'].sudo().search([('baseer_eod_line_id', 'in', lines.ids)])

    def _confirm(self, report):
        config = self.env['pos.config'].with_company(report.company_id).create({'name': 'End-day bill test POS'})
        config.open_ui()
        session = config.current_session_id.ensure_one()
        session.start_at = datetime.combine(report.business_date, time(12))
        return report.env[report._name].save_reconciliation_report({
            'session_ids': [Command.set(session.ids)],
        }, report.id, confirm=True)

    def _bill_images(self, bill):
        return self._as_user(self.env['ir.attachment'], self.accountant).search([
            ('res_model', '=', 'account.move'), ('res_id', '=', bill.id),
        ])

    def _assert_bill_photos(self, line, bill):
        attachments = self._bill_images(bill)
        self.assertEqual(len(attachments), len(line.receipt_photo_ids))
        self.assertFalse(any(attachments.mapped('public')))
        self.assertFalse(any(attachments.mapped('access_token')))
        self.assertCountEqual(
            attachments.with_context(bin_size=False).mapped('datas'),
            [photo.get_image() for photo in line.receipt_photo_ids],
        )

    def test_missing_receipt_never_creates_report_expense_or_bill(self):
        self.company.sudo().baseer_eod_auto_vendor_bill = True
        reports = self._report_model()
        lines = reports.env['baseer.end.day.line']
        moves = self.env['account.move'].sudo()
        bills = [
            ('company_id', '=', self.company.id), ('move_type', '=', 'in_invoice'),
            ('partner_id', '=', self.supplier.id), ('ref', '=', 'EOD-TEST-SUP-57'),
        ]
        counts = (reports.search_count([]), lines.search_count([]), moves.search_count(bills))
        for source in ('cash_line_ids', 'custody_line_ids'):
            with self.subTest(source=source), self.assertRaises(ValidationError):
                self._save(self._line_values(receipt_uploads=[]), relation=source)
            self.assertEqual((reports.search_count([]), lines.search_count([]), moves.search_count(bills)), counts)

    def test_cashier_receipt_is_indexed_without_granting_bill_access(self):
        if 'dms_bill_root_id' not in self.company._fields:
            self.skipTest('The vendor bill document bridge is not installed.')
        # Match ordinary Documents access while keeping the fixture transaction isolated.
        for suffix in ('storage', 'directory', 'file', 'group', 'share', 'attachment'):
            rule = self.env.ref(f'baseer_dms_trial.private_{suffix}', raise_if_not_found=False)
            if rule:
                rule.active = False
        self.company.baseer_eod_auto_vendor_bill = True
        storage = self.env['dms.storage'].create({
            'name': 'End-day receipt test storage',
            'company_id': self.company.id,
            'save_type': 'database',
            'inherit_access_from_parent_record': False,
        })
        documents_group = self.env['dms.access.group'].create({
            'name': 'End-day receipt test accountants',
            'explicit_user_ids': [Command.set(self.accountant.ids)],
        })
        root = self.env['dms.directory'].create({
            'name': 'End-day receipt test bills',
            'storage_id': storage.id,
            'is_root_directory': True,
            'group_ids': [Command.set(documents_group.ids)],
        })
        self.company.dms_bill_root_id = root

        reports = self._report_model()
        report = reports.browse(self._save(self._line_values(), reports=reports))
        line = report.cash_line_ids.ensure_one()
        previous_photo = line.receipt_photo_ids.ensure_one()
        reports.save_reconciliation_report({
            'cash_line_ids': [Command.update(line.id, {
                'receipt_remove_ids': previous_photo.ids,
                'receipt_uploads': [self._upload('green')],
            })],
        }, report.id, confirm=False)
        self.assertFalse(previous_photo.exists())
        self._save(self._line_values(supplier_id=False, invoice_reference='EOD-NO-SUPPLIER'), report.id)
        supplierless = (report.cash_line_ids - line).ensure_one()
        self.assertFalse(self._bills(line | supplierless))
        self._confirm(report)
        bill = self._bills(line).ensure_one()
        self.assertEqual(bill.state, 'draft')
        self.assertFalse(bill.line_ids)
        self.assertEqual(line.create_uid, self.cashier)
        self._assert_bill_photos(line, bill)
        attachment = self._bill_images(bill).ensure_one()
        documents = self.env['dms.file'].sudo().search([('bill_attachment_id', '=', attachment.id)])
        self.assertEqual(documents.ensure_one().directory_id, root)
        self.assertEqual(self._as_user(documents, self.accountant).content, line.receipt_photo_ids.get_image())
        with self.assertRaises(AccessError):
            attachment.with_user(self.cashier).check_access('read')
        with self.assertRaises(AccessError):
            documents.with_user(self.cashier).check_access('read')
        with self.assertRaises(AccessError):
            documents.with_user(self.accountant).with_context(
                allowed_company_ids=self.other_company.ids,
            ).check_access('read')

        supplierless_bill = self._bills(supplierless).ensure_one()
        self.assertFalse(supplierless_bill.partner_id)
        self.assertEqual(supplierless_bill.ref, 'EOD-NO-SUPPLIER')
        self.assertEqual(supplierless_bill.state, 'draft')
        self._assert_bill_photos(supplierless, supplierless_bill)
        supplierless_attachment = self._bill_images(supplierless_bill).ensure_one()
        indexed_photo = self.env['dms.file'].sudo().search([
            ('bill_attachment_id', '=', supplierless_attachment.id),
        ]).ensure_one()
        self.assertEqual(indexed_photo.directory_id, root)

        unrelated_bill = self.env['account.move'].sudo().create({
            'move_type': 'in_invoice', 'journal_id': self.journal.id, 'partner_id': self.supplier.id,
        })
        photos = (line | supplierless).receipt_photo_ids
        session = report.session_ids
        with self.assertRaises(AccessError):
            self._as_user(report, self.cashier, self.other_company).action_delete_confirmed('Wrong company')
        self.assertTrue(report.action_delete_confirmed('Replace the end-of-day report'))
        self.assertFalse(report.exists())
        self.assertFalse((bill | supplierless_bill).exists())
        self.assertFalse((attachment | supplierless_attachment).exists())
        self.assertFalse((documents | indexed_photo).exists())
        self.assertFalse(photos.exists())
        self.assertTrue(unrelated_bill.exists())
        self.assertTrue(session.exists())

    def test_cashier_saves_one_draft_and_two_private_photos_on_retry(self):
        values = self._line_values(
            create_vendor_bill=False,
            client_entry_key=str(uuid4()),
            receipt_uploads=[self._upload('red'), self._upload('blue')],
        )
        payments = self.env['account.payment'].sudo()
        initial_payments = payments.search_count([('company_id', '=', self.company.id)])
        report = self._report_model().browse(self._save(values))
        line = report.cash_line_ids.ensure_one()

        self.assertEqual(self._save(values), report.id)
        self.assertEqual(self._save(values, report.id), report.id)
        self.assertEqual(report.cash_line_ids, line)
        self.assertFalse(self._bills(line))
        self.assertFalse(line.vendor_bill_can_prepare)
        with self.assertRaisesRegex(UserError, 'Confirm the end-of-day report'):
            self._as_user(line, self.accountant).action_prepare_vendor_bill()
        line.write({'amount': 60, 'invoice_reference': 'EOD-EDITED-BEFORE-CONFIRM'})
        self._save(self._line_values(invoice_reference='EOD-REMOVED-BEFORE-CONFIRM'), report.id)
        removed = (report.cash_line_ids - line).ensure_one()
        removed.unlink()
        self.assertFalse(removed.exists())
        self.assertFalse(self._bills(line))
        self.assertEqual(self._confirm(report), report.id)
        bill = self._bills(line).ensure_one()
        with self.assertRaises(UserError):
            report.action_confirm()
        self.assertEqual(self._bills(line), bill)
        self.assertEqual(line.vendor_bill_status, 'draft')
        self.assertEqual(bill.move_type, 'in_invoice')
        self.assertEqual(bill.state, 'draft')
        self.assertEqual(bill.auto_post, 'no')
        self.assertEqual(bill.company_id, self.company)
        self.assertEqual(bill.partner_id, self.supplier)
        self.assertEqual(bill.baseer_eod_report_id, report)
        self.assertEqual(bill.baseer_eod_expense_type, 'cash')
        self.assertFalse(bill.invoice_date)
        self.assertEqual(bill.ref, 'EOD-EDITED-BEFORE-CONFIRM')
        self.assertEqual(line.amount, 60)
        self.assertEqual(bill.amount_total, 0)
        self.assertFalse(bill.invoice_line_ids)
        self.assertFalse(bill.line_ids)
        self.assertEqual(payments.search_count([('company_id', '=', self.company.id)]), initial_payments)
        self.assertEqual(len(line.receipt_photo_ids), 2)
        self._assert_bill_photos(line, bill)

        accountant_line = self._as_user(line, self.accountant)
        action = accountant_line.action_open_vendor_bill()
        self.assertEqual((action['res_model'], action['res_id']), ('account.move', bill.id))
        report_action = self._as_user(bill, self.accountant).action_open_baseer_eod_report()
        self.assertEqual((report_action['res_model'], report_action['res_id']), (report._name, report.id))
        with self.assertRaises(AccessError):
            line.action_open_vendor_bill()

    def test_cashier_confirms_with_pos_sales_and_keeps_vendor_bill_as_draft(self):
        config = self.env['pos.config'].create({'name': 'End-day vendor bill test POS'})
        config.open_ui()
        session = config.current_session_id.ensure_one()
        session.start_at = datetime.combine(self.business_date, time(12))
        method = config.payment_method_ids[:1].ensure_one()
        product = self.env['product.product'].create({'name': 'End-day fixture sale'})
        sale = self.env['pos.order'].create({
            'company_id': self.company.id, 'session_id': session.id,
            'amount_tax': 0, 'amount_total': 125, 'amount_paid': 0, 'amount_return': 0,
            'lines': [Command.create({
                'product_id': product.id, 'qty': 1, 'price_unit': 125,
                'price_subtotal': 125, 'price_subtotal_incl': 125, 'full_product_name': product.display_name,
            })],
        })
        payment = self.env['pos.payment'].create({
            'pos_order_id': sale.id, 'payment_method_id': method.id, 'amount': 125,
        })
        sale.write({'state': 'done', 'amount_paid': 125})
        initial_session_state = session.read(['state', 'stop_at'])

        reports = self._report_model()
        report = reports.browse(reports.save_reconciliation_report({
            'business_date': self.business_date.isoformat(),
            'session_ids': [Command.set(session.ids)],
            'card_method_ids': [Command.set(method.ids)],
            'terminal_ids': [Command.create({'name': 'Terminal 1', 'amount': 120})],
            'cash_line_ids': [Command.create(self._line_values())],
        }, confirm=True))
        line = report.cash_line_ids.ensure_one()
        bill = self._bills(line).ensure_one()

        self.assertEqual(report.state, 'confirmed')
        self.assertEqual(report.session_labels, session.name)
        self.assertEqual((report.sales_total, report.card_total, report.card_difference), (125, 125, -5))
        self.assertEqual(report.payment_line_ids.ensure_one().amount, 125)
        self.assertEqual(session.read(['state', 'stop_at']), initial_session_state)
        self.assertEqual(payment.amount, 125)
        self.assertEqual(line.vendor_bill_status, 'draft')
        self.assertEqual((bill.state, bill.amount_total), ('draft', 0))
        self.assertFalse(bill.invoice_line_ids)
        self.assertEqual(bill.baseer_eod_sessions, session.name)

        correction = self._as_user(report, self.accountant)
        terminal = report.terminal_ids.ensure_one()
        recorded_payment = report.payment_line_ids.ensure_one()
        with patch.object(type(report), '_read_pos_totals', side_effect=AssertionError('POS snapshot was refreshed')):
            correction.save_confirmed_correction({
                'terminal_ids': [Command.update(terminal.id, {'amount': 123, 'method_choice_id': method.id})],
            }, 0, [{'id': terminal.id, 'amount': '120', 'method_id': False}])
        self.assertEqual(report.payment_line_ids, recorded_payment)
        self.assertEqual((report.sales_total, report.card_total, report.card_difference), (125, 125, -2))
        self.assertEqual(session.read(['state', 'stop_at']), initial_session_state)

    def test_custody_has_empty_draft_until_accountant_enters_invoice_details(self):
        values = self._line_values(
            supplier_id=False, invoice_reference=False,
            receipt_uploads=[self._upload('red')], client_entry_key=str(uuid4()),
        )
        report = self._report_model().browse(self._save(
            values, relation='custody_line_ids',
        ))
        line = report.custody_line_ids.ensure_one()
        self.assertFalse(self._bills(line))
        self.assertEqual(self._save(values, report.id, relation='custody_line_ids'), report.id)
        self._confirm(report)
        bill = self._bills(line).ensure_one()
        self.assertEqual(report.custody_total, values['amount'])
        self.assertEqual(line.vendor_bill_status, 'draft')
        self.assertEqual(bill.baseer_eod_expense_type, 'custody')
        self.assertFalse(bill.partner_id)
        self.assertFalse(bill.ref)
        self.assertFalse(bill.invoice_date)
        self.assertFalse(bill.line_ids)
        self.assertEqual(bill.amount_total, 0)
        self._assert_bill_photos(line, bill)
        self.assertEqual(self._bills(line), bill)
        with self.assertRaises(AccessError):
            line.action_prepare_vendor_bill()

        accountant_bill = self._as_user(bill, self.accountant).with_context(lang='en_US')
        invoice_date = date(2026, 6, 18)
        accountant_bill.invoice_date = invoice_date
        payments = self.env['account.payment'].sudo()
        company_payments = [('company_id', '=', self.company.id)]
        initial_payments = payments.search_count(company_payments)
        with self.assertRaisesRegex(UserError, "can't post nothing"):
            accountant_bill.action_post()
        self.assertEqual(bill.state, 'draft')
        self.assertEqual(payments.search_count(company_payments), initial_payments)

        accountant_bill.invoice_line_ids = [Command.create({
            'name': 'Entered from the original invoice',
            'account_id': self.expense.id, 'quantity': 1, 'price_unit': 62.75, 'tax_ids': [Command.clear()],
        })]
        with self.assertRaisesRegex(UserError, "Vendor.*required"):
            accountant_bill.action_post()
        self.assertEqual(bill.state, 'draft')
        self.assertFalse(bill.partner_id)
        accountant_bill.partner_id = self.supplier
        self.assertEqual(self._bills(line), bill)
        self.assertEqual(bill.partner_id, self.supplier)
        self.assertEqual((bill.invoice_date, bill.amount_total), (invoice_date, 62.75))
        self.assertEqual(bill.invoice_line_ids.ensure_one().account_id, self.expense)
        self.assertEqual(report.custody_total, values['amount'])
        self.assertEqual(line.vendor_bill_status, 'draft')
        self._assert_bill_photos(line, bill)

    def test_native_invoice_error_saves_the_expense_and_photos_for_retry(self):
        values = self._line_values(receipt_uploads=[self._upload('red'), self._upload('blue')])
        report = self._report_model().browse(self._save(values))
        move_model = type(self.env['account.move'])
        with patch.object(move_model, 'create', side_effect=UserError('Test invoice creation error')) as create:
            self._confirm(report)
        create.assert_called_once()

        line = report.cash_line_ids.ensure_one()
        self.assertEqual(report.state, 'confirmed')
        self.assertEqual(report.cash_total, values['amount'])
        self.assertEqual(line.vendor_bill_status, 'pending')
        self.assertFalse(self._bills(line))
        original_photos = line.receipt_photo_ids
        self.assertEqual(len(original_photos), 2)

        accountant_line = self._as_user(line, self.accountant)
        self.company.baseer_eod_auto_vendor_bill = False
        self.assertEqual(line.vendor_bill_status, 'none')
        self.assertFalse(accountant_line.vendor_bill_can_prepare)
        with self.assertRaises(UserError):
            accountant_line.action_prepare_vendor_bill()
        self.assertFalse(self._bills(line))
        self.company.baseer_eod_auto_vendor_bill = True
        self.assertTrue(accountant_line.vendor_bill_can_prepare)
        action = accountant_line.action_prepare_vendor_bill()
        bill = self._bills(line).ensure_one()
        self.assertEqual(action['res_id'], bill.id)
        self.assertEqual(line.vendor_bill_status, 'draft')
        self.assertEqual(line.receipt_photo_ids, original_photos)
        self.assertFalse(bill.line_ids)
        self.assertEqual(bill.amount_total, 0)
        self._assert_bill_photos(line, bill)
        self.assertEqual(accountant_line.action_prepare_vendor_bill()['res_id'], bill.id)
        self.assertEqual(self._bills(line), bill)

    def test_linked_financial_data_and_origin_are_protected(self):
        report = self._report_model().browse(self._save(
            self._line_values(receipt_uploads=[self._upload('red')]),
        ))
        line = report.cash_line_ids.ensure_one()
        # Create the linkage that earlier releases made while the report was still a draft.
        line._prepare_end_day_vendor_bills()
        bill = self._bills(line).ensure_one()
        with self.assertRaises(UserError):
            line.write({'amount': 99})
        with self.assertRaises(UserError):
            line.unlink()
        with self.assertRaisesRegex(UserError, 'The business date cannot change'):
            report.with_context(lang='en_US').write({'business_date': date(2026, 6, 20)})
        self.assertEqual(report.business_date, self.business_date)
        with self.assertRaises(AccessError):
            self._as_user(bill, self.accountant).write({'baseer_eod_line_id': False})
        moves = self._as_user(self.env['account.move'], self.accountant)
        with self.assertRaises(AccessError):
            moves.with_context(default_baseer_eod_line_id=line.id).create({'move_type': 'in_invoice'})

        self.company.sudo().baseer_eod_auto_vendor_bill = False
        old_photo = line.receipt_photo_ids.ensure_one()
        self._report_model().save_reconciliation_report({
            'cash_line_ids': [Command.update(line.id, {
                'receipt_remove_ids': old_photo.ids,
                'receipt_uploads': [self._upload('blue'), self._upload('green')],
            })],
        }, report.id, confirm=False)
        self.assertEqual(len(line.receipt_photo_ids), 2)
        self.assertNotIn(old_photo, line.receipt_photo_ids)
        self._assert_bill_photos(line, bill)
        self.assertEqual(self._bills(line), bill)
        self.assertEqual(line.vendor_bill_status, 'draft')
        self.assertEqual(line.amount, 57.50)
        self.assertEqual(bill.amount_total, 0)
        self._confirm(report)
        self.assertEqual(self._bills(line), bill)
        self._assert_bill_photos(line, bill)

    def test_administrator_deletes_draft_report_with_legacy_vendor_bill_draft(self):
        report = self._report_model().browse(self._save(self._line_values()))
        line = report.cash_line_ids.ensure_one()
        line._prepare_end_day_vendor_bills()
        bill = self._bills(line).ensure_one()
        with self.assertRaises(AccessError):
            report.unlink()
        self.assertTrue(report.sudo().unlink())
        self.assertFalse(report.exists())
        self.assertFalse(bill.exists())

    def test_confirmed_report_correction_obeys_roles_company_and_revision(self):
        report = self._report_model().browse(self._save(self._line_values()))
        self._confirm(report)
        accountant = self._as_user(report, self.accountant)
        manager = report.with_user(self.env.ref('base.user_admin')).with_context(allowed_company_ids=self.company.ids)
        self.assertFalse(report.can_edit_confirmed)
        self.assertTrue(accountant.can_edit_confirmed)
        self.assertTrue(manager.can_edit_confirmed)
        with self.assertRaises(AccessError):
            report.save_confirmed_correction({'note': 'Cashier correction'}, 0, [])
        with self.assertRaises(AccessError):
            self._as_user(report, self.accountant, self.other_company).save_confirmed_correction({'note': 'Other company'}, 0, [])
        with self.assertRaises(ValidationError):
            accountant.save_confirmed_correction({'business_date': '2026-06-20'}, 0, [])
        with self.assertRaises(UserError):
            accountant.with_context(baseer_eod_confirmed_edit_token=True).write({'note': 'Direct write'})

        self.assertEqual(accountant.save_confirmed_correction({'note': 'Reviewed by accounting'}, 0, []), report.id)
        with self.assertRaisesRegex(UserError, 'changed while you were editing'):
            manager.save_confirmed_correction({'note': 'Stale edit'}, 0, [])
        manager.save_confirmed_correction({'deposit_amount': 40}, 1, [])
        self.assertEqual((report.state, report.note, report.deposit_amount, report.correction_revision),
                         ('confirmed', 'Reviewed by accounting', 40, 2))

    def test_confirmed_correction_deletes_only_selected_unposted_draft(self):
        report = self._report_model().browse(self._save(self._line_values()))
        self._save(self._line_values(invoice_reference='KEEP-POSTED'), report.id, relation='custody_line_ids')
        self._confirm(report)
        accountant = self._as_user(report, self.accountant)
        cash = accountant.cash_line_ids.ensure_one()
        custody = accountant.custody_line_ids.ensure_one()
        draft = self._bills(cash).ensure_one()
        posted = self._bills(custody).ensure_one()
        posted.write({
            'invoice_date': self.business_date,
            'invoice_line_ids': [Command.create({
                'name': 'Protected purchase', 'account_id': self.expense.id, 'price_unit': 25,
                'quantity': 1, 'tax_ids': [Command.clear()],
            })],
        })
        posted.action_post()
        photos = cash.receipt_photo_ids
        draft_copies = self._bill_images(draft)
        posted_snapshot = posted.read(['state', 'name', 'amount_total', 'line_ids', 'baseer_eod_line_id'])

        self.assertEqual(cash.deletable_vendor_bill_id, draft.id)
        self.assertFalse(custody.deletable_vendor_bill_id)
        with self.assertRaises(UserError):
            accountant.save_confirmed_correction({}, 0, [], posted.id)
        with self.assertRaises(UserError):
            accountant.save_confirmed_correction({'custody_line_ids': [Command.delete(custody.id)]}, 0, [], draft.id)
        with self.assertRaises(UserError):
            accountant.save_confirmed_correction({'cash_line_ids': [Command.delete(cash.id)]}, 0, [], draft.id)
        with self.assertRaises(ValidationError):
            accountant.save_confirmed_correction({'deposit_amount': -1}, 0, [], draft.id)
        self.assertTrue(draft.exists())
        self.assertTrue(draft_copies.exists())
        self.assertEqual(cash.receipt_photo_ids, photos)
        self.assertEqual(accountant.correction_revision, 0)

        accountant.save_confirmed_correction({'note': 'Remove duplicate draft'}, 0, [], draft.id)
        self.assertFalse(draft.exists())
        self.assertFalse(draft_copies.exists())
        self.assertEqual(cash.receipt_photo_ids, photos)
        self.assertEqual(cash.vendor_bill_status, 'none')
        accountant.save_confirmed_correction({'cash_line_ids': [Command.update(cash.id, {'amount': 60})]}, 1, [])
        self.assertEqual(cash.amount, 60)
        self.assertFalse(self._bills(cash))
        accountant.save_confirmed_correction({'cash_line_ids': [Command.create(
            self._line_values(invoice_reference='NEW-CORRECTION-PURCHASE'),
        )]}, 2, [])
        self.assertEqual(self._bills(accountant.cash_line_ids - cash).ensure_one().state, 'draft')
        self.assertFalse(self._bills(cash))
        self.assertEqual(posted.read(['state', 'name', 'amount_total', 'line_ids', 'baseer_eod_line_id']), posted_snapshot)

    def test_previously_posted_bill_blocks_deletion_of_entire_report(self):
        report = self._report_model().browse(self._save(self._line_values()))
        self._save(self._line_values(invoice_reference='EOD-POSTED'), report.id, relation='custody_line_ids')
        self._confirm(report)
        draft = self._bills(report.cash_line_ids).ensure_one()
        posted = self._bills(report.custody_line_ids).ensure_one()
        posted.write({
            'invoice_date': self.business_date,
            'invoice_line_ids': [Command.create({
                'name': 'Test purchase', 'account_id': self.expense.id, 'price_unit': 25,
                'quantity': 1, 'tax_ids': [Command.clear()],
            })],
        })
        posted.action_post()
        for state in ('posted', 'draft'):
            with self.subTest(state=state):
                self.assertEqual(posted.state, state)
                with self.assertRaisesRegex(UserError, 'a linked vendor bill is cancelled or has been posted'):
                    report.action_delete_confirmed('Replace the end-of-day report')
                self.assertTrue(report.exists())
                self.assertEqual((draft | posted).exists(), draft | posted)
            if state == 'posted':
                posted.button_draft()

    def test_accounting_cancels_linked_bill_without_allowing_deletion_or_recreation(self):
        values = self._line_values(client_entry_key=str(uuid4()))
        report = self._report_model().browse(self._save(values))
        line = report.cash_line_ids.ensure_one()
        line._prepare_end_day_vendor_bills()
        bill = self._bills(line).ensure_one()
        accountant_bill = self._as_user(bill, self.accountant)
        with self.assertRaises(UserError) as deletion:
            accountant_bill.with_context(baseer_eod_report_delete_token=True).unlink()
        self.assertNotIsInstance(deletion.exception, AccessError)
        self.assertTrue(bill.exists())

        accountant_bill.button_cancel()
        self.assertEqual(bill.state, 'cancel')
        self.assertEqual(bill.baseer_eod_line_id, line)
        self.assertEqual(line.vendor_bill_status, 'cancel')
        with self.assertRaisesRegex(UserError, 'a linked vendor bill is cancelled or has been posted'):
            report.sudo().unlink()
        known_receipt = {key: value for key, value in values.items() if key != 'receipt_uploads'}
        self.assertEqual(self._save(known_receipt, report.id), report.id)
        self.assertEqual(report.cash_line_ids, line)
        self.assertEqual(self._bills(line), bill)
        self.assertEqual(bill.state, 'cancel')
        self.assertEqual(self.env['account.move'].sudo().search([
            ('company_id', '=', self.company.id), ('move_type', '=', 'in_invoice'),
            ('partner_id', '=', self.supplier.id), ('ref', '=', values['invoice_reference']),
        ]), bill)

    def test_company_switch_is_isolated_and_requires_an_administrator(self):
        with self.assertRaises(UserError):
            self._save(self._line_values(supplier_id=self.foreign_supplier.id))
        self.assertTrue(self.company.sudo().baseer_eod_auto_vendor_bill)
        self.assertTrue(self.other_company.sudo().baseer_eod_auto_vendor_bill)
        self.company.sudo().baseer_eod_auto_vendor_bill = False
        for user in self.cashier | self.accountant:
            with self.subTest(user=user.login), self.assertRaises(AccessError):
                self._as_user(self.company, user).write({'baseer_eod_auto_vendor_bill': True})
        self.assertFalse(self.company.sudo().baseer_eod_auto_vendor_bill)

        reports = self._report_model().with_context(
            default_create_vendor_bill=True, baseer_eod_auto_vendor_bill=True,
        )
        values = self._line_values(create_vendor_bill=True, client_entry_key=str(uuid4()))
        report = reports.browse(self._save(values, reports=reports))
        unlinked = report.cash_line_ids.ensure_one()
        self.assertEqual(self._save(values, report.id, reports=reports), report.id)
        self.assertEqual(report.cash_line_ids, unlinked)
        self.assertEqual(unlinked.vendor_bill_status, 'none')
        self.assertFalse(self._bills(unlinked))

        self.env['account.journal'].with_company(self.other_company).create({
            'name': 'Other end-day test purchases', 'code': 'EDVB2', 'type': 'purchase',
            'company_id': self.other_company.id,
        })
        other_item = self.env['baseer.end.day.item'].with_company(self.other_company).create({
            'name': 'Other end-day expense item',
        })
        other_reports = self._report_model(self.other_company)
        other_report = other_reports.browse(self._save(
            self._line_values(item_id=other_item.id, supplier_id=self.foreign_supplier.id),
            reports=other_reports,
        ))
        other_line = other_report.cash_line_ids.ensure_one()
        self.assertFalse(self._bills(other_line))
        self._confirm(other_report)
        other_bill = self._bills(other_line).ensure_one()
        self.assertEqual(other_line.vendor_bill_status, 'draft')
        self.assertEqual(other_bill.company_id, self.other_company)
        with self.assertRaises(AccessError):
            self._as_user(other_line, self.accountant).action_open_vendor_bill()

        unlinked.unlink()
        self.assertFalse(unlinked.exists())
        self.assertEqual(self._bills(other_line), other_bill)

    def test_reenable_waits_for_confirmation_and_uses_final_sources(self):
        self.company.sudo().baseer_eod_auto_vendor_bill = False
        unchanged = self._line_values(client_entry_key=str(uuid4()))
        report = self._report_model().browse(self._save(unchanged))
        without_supplier = self._line_values(supplier_id=False, invoice_reference='EOD-LATE-SUPPLIER')
        self._save(without_supplier, report.id, relation='custody_line_ids')
        cash_line = report.cash_line_ids.ensure_one()
        custody_line = report.custody_line_ids.ensure_one()

        self.company.sudo().baseer_eod_auto_vendor_bill = True
        self.assertEqual(self._save(unchanged, report.id), report.id)
        self.assertEqual(report.cash_line_ids, cash_line)
        self.assertFalse(self._bills(cash_line))
        self.assertFalse(self._bills(custody_line))

        new_item = self.env['baseer.end.day.item'].create({'name': 'Changed end-day item'})
        self._report_model().save_reconciliation_report({
            'cash_line_ids': [Command.update(cash_line.id, {'item_id': new_item.id})],
            'custody_line_ids': [Command.update(custody_line.id, {'supplier_id': self.supplier.id})],
        }, report.id, confirm=False)
        self.assertFalse(self._bills(cash_line | custody_line))

        self.item.default_supplier_id = self.supplier
        with_default_supplier = self._line_values(invoice_reference='EOD-DEFAULT-SUPPLIER')
        with_default_supplier.pop('supplier_id')
        self._save(with_default_supplier, report.id)
        new_line = (report.cash_line_ids - cash_line).ensure_one()
        self.assertFalse(self._bills(new_line))
        self._confirm(report)
        self.assertEqual(self._bills(cash_line).ensure_one().baseer_eod_expense_type, 'cash')
        self.assertEqual(self._bills(custody_line).ensure_one().baseer_eod_expense_type, 'custody')
        self.assertEqual(self._bills(new_line).ensure_one().partner_id, self.supplier)

    def test_duplicate_supplier_reference_keeps_native_bill_unlinked(self):
        native_bill = self._as_user(self.env['account.move'], self.accountant).create({
            'move_type': 'in_invoice', 'partner_id': self.supplier.id, 'journal_id': self.journal.id,
            'invoice_date': self.business_date, 'ref': 'EOD-TEST-SUP-57',
        })
        report = self._report_model().browse(self._save(
            self._line_values(invoice_reference=' EOD-TEST-SUP-57 '),
        ))
        self._confirm(report)
        pending = report.cash_line_ids.ensure_one()
        self.assertEqual(report.cash_total, 57.50)
        self.assertEqual(pending.vendor_bill_status, 'pending')
        self.assertFalse(self._bills(pending))
        with self.assertRaises(UserError):
            self._as_user(pending, self.accountant).action_prepare_vendor_bill()
        self.assertFalse(native_bill.baseer_eod_line_id)
        self.assertEqual((native_bill.state, native_bill.ref), ('draft', 'EOD-TEST-SUP-57'))

    def test_employee_advances_do_not_generate_vendor_bills(self):
        item = self.env['baseer.end.day.item'].create({'name': 'End-day advance', 'is_advance': True})
        employee = self.env['hr.employee'].create({'name': 'EOD vendor test employee', 'company_id': self.company.id})
        values = self._line_values(
            item_id=item.id, employee_id=employee.id, supplier_id=False, create_vendor_bill=True, receipt_uploads=[],
        )
        report = self._report_model().browse(self._save(values))
        line = report.cash_line_ids.ensure_one()
        self._confirm(report)
        self.assertEqual(line.employee_id.id, employee.id)
        self.assertEqual(line.vendor_bill_status, 'none')
        self.assertFalse(self._bills(line))
