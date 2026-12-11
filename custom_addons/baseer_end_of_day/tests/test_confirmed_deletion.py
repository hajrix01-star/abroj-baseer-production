import base64
import io
from datetime import date, datetime, time

from PIL import Image

from odoo import Command
from odoo.exceptions import AccessError, UserError
from odoo.tests.common import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestEndDayConfirmedDeletion(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        cls.other_company = cls.env['res.company'].create({'name': 'Other company for deletion tests'})
        cls.cashier, cls.accountant, cls.admin = cls.env['res.users'].create([
            {
                'name': f'End-of-day deletion {role}',
                'login': f'eod-confirmed-deletion-{role}',
                'company_id': cls.company.id,
                'company_ids': [Command.set((cls.company | cls.other_company).ids)],
                'group_ids': [Command.set([cls.env.ref('base.group_user').id, cls.env.ref(group).id])],
            }
            for role, group in (
                ('cashier', 'point_of_sale.group_pos_user'),
                ('accountant', 'account.group_account_invoice'),
                ('administrator', 'base.group_system'),
            )
        ])
        cls.item = cls.env['baseer.end.day.item'].create({'name': 'Confirmed deletion test item'})

    def _as(self, record, user, *, foreign=False):
        companies = self.other_company | self.company if foreign else self.company | self.other_company
        return record.with_user(user).with_context(allowed_company_ids=companies.ids)

    def _report(self, day=10, **values):
        return self.env['baseer.end.day.report'].create({
            'business_date': date(2026, 9, day),
            **values,
        })

    def _session(self, report):
        config = self.env['pos.config'].create({'name': 'End-of-day deletion test POS'})
        config.open_ui()
        session = config.current_session_id.ensure_one()
        session.start_at = datetime.combine(report.business_date, time(12))
        return session

    def _confirm(self, report, session=None):
        session = session or self._session(report)
        report.session_ids = [Command.set(session.ids)]
        report.action_confirm()

    def _logs(self, report_id, user=None, *, foreign=False):
        model = self.env['baseer.end.day.deletion.log']
        if user:
            model = self._as(model, user, foreign=foreign)
        else:
            model = model.sudo()
        return model.search([('deleted_report_id', '=', report_id)])

    def test_cashier_can_delete_confirmed_with_an_append_only_log(self):
        report = self._report()
        self._confirm(report)
        cashier_report = self._as(report, self.cashier)
        self.assertTrue(cashier_report.can_delete_confirmed)
        with self.assertRaises(UserError):
            report.unlink()
        self.assertFalse(self._logs(report.id))

        self.assertIs(cashier_report.action_delete_confirmed('  Correct the closing report.  '), True)
        self.assertFalse(report.exists())
        log = self._logs(report.id, self.accountant).ensure_one()
        self.assertEqual(log.company_id, self.company)
        self.assertEqual(log.business_date, date(2026, 9, 10))
        self.assertEqual(log.deleted_by_id, self.cashier)
        self.assertEqual(log.deleted_by_name, self.cashier.name)
        self.assertTrue(log.deleted_at)
        self.assertEqual(log.reason, 'Correct the closing report.')
        self.assertEqual(self._logs(report.id, self.admin), log)
        self.assertFalse(self._logs(report.id, self.accountant, foreign=True))
        with self.assertRaises(AccessError):
            self._logs(report.id, self.cashier)
        with self.assertRaises(AccessError):
            log.write({'reason': 'Rewrite the history.'})
        with self.assertRaises(AccessError):
            log.with_user(self.admin).unlink()

    def test_missing_reason_and_inactive_company_cannot_delete_or_log(self):
        report = self._report()
        cashier_report = self._as(report, self.cashier)
        self.assertFalse(cashier_report.can_delete_confirmed)
        with self.assertRaises(UserError):
            cashier_report.action_delete_confirmed('A draft report must use its own action.')
        self._confirm(report)
        for reason in (None, ' \n ', 'a' * 401):
            with self.subTest(reason_length=len(reason) if reason else 0):
                with self.assertRaises(UserError):
                    cashier_report.action_delete_confirmed(reason)
        foreign_cashier_report = self._as(report, self.cashier, foreign=True)
        with self.assertRaises(AccessError):
            foreign_cashier_report.action_delete_confirmed('Active company is different.')
        self.assertTrue(report.exists())
        self.assertFalse(self._logs(report.id))

    def test_accountant_deletion_updates_month_totals_and_releases_session(self):
        report = self._report(deposit_amount=100, custody_line_ids=[
            Command.create({'item_id': self.item.id, 'amount': 20}),
        ])
        session = self._session(report)
        product = self.env['product.product'].create({'name': 'Deletion test sold product', 'list_price': 25})
        sale = self.env['pos.order'].create({
            'company_id': self.company.id, 'session_id': session.id, 'amount_tax': 0, 'amount_total': 25,
            'amount_paid': 0, 'amount_return': 0,
            'lines': [Command.create({
                'product_id': product.id, 'qty': 1, 'price_unit': 25, 'price_subtotal': 25,
                'price_subtotal_incl': 25, 'full_product_name': product.display_name,
            })],
        })
        sale.state = 'done'
        self._confirm(report, session)
        self.assertEqual(report.sales_total, 25)
        source_state = session.read(['name', 'state', 'start_at', 'stop_at'])
        source_sale = sale.read(['session_id', 'amount_total', 'state'])
        later = self._report(day=11, deposit_amount=30, custody_line_ids=[
            Command.create({'item_id': self.item.id, 'amount': 5}),
        ])
        self.assertEqual((later.custody_remaining, later.purchases_month_total, later.sales_month_total), (105, 25, 25))

        self.assertTrue(self._as(report, self.accountant).action_delete_confirmed('Correct an expense.'))
        self.assertEqual(session.read(['name', 'state', 'start_at', 'stop_at']), source_state)
        self.assertEqual(sale.read(['session_id', 'amount_total', 'state']), source_sale)
        self.assertEqual((later.custody_remaining, later.purchases_month_total, later.sales_month_total), (25, 5, 0))
        replacement = self._report(session_ids=[Command.set(session.ids)])
        replacement.action_confirm()
        self.assertEqual(replacement.state, 'confirmed')
        self.assertEqual(replacement.session_ids.ids, session.ids)
        self.assertEqual(replacement.sales_total, 25)

    def test_administrator_deletes_report_photos_with_the_report(self):
        with Image.new('RGB', (32, 24), 'white') as image, io.BytesIO() as stream:
            image.save(stream, format='PNG')
            photo_value = base64.b64encode(stream.getvalue()).decode('ascii')
        report = self._report(cash_line_ids=[Command.create({
            'item_id': self.item.id, 'amount': 8, 'receipt_uploads': [{'image': photo_value}],
        })])
        photo = report.cash_line_ids.receipt_photo_ids.ensure_one()
        attachment = self.env['ir.attachment'].sudo().search([
            ('res_model', '=', photo._name), ('res_id', '=', photo.id), ('res_field', '=', 'image'),
        ]).ensure_one()
        self._confirm(report)

        self.assertTrue(self._as(report, self.admin).action_delete_confirmed('Duplicate operational report.'))
        self.assertFalse(report.exists())
        self.assertFalse(photo.exists())
        self.assertFalse(attachment.exists())
        self.assertEqual(self._logs(report.id).deleted_by_id, self.admin)
