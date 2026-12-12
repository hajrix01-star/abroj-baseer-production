import base64
import io
from datetime import date, datetime, time
from unittest.mock import patch

import sass
from lxml import html
from PIL import Image, ImageDraw

from odoo import Command, tools
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests.common import TransactionCase, tagged

from .receipt_fixture import receipt_uploads


@tagged('post_install', '-at_install')
class TestEndDayReport(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        cls.other = cls.env['res.company'].create({'name': 'Other end-of-day company'})
        (cls.company | cls.other).baseer_eod_auto_vendor_bill = False
        cls.cashier = cls.env['res.users'].create({
            'name': 'End-of-day cashier',
            'login': 'end-of-day-cashier-test',
            'company_id': cls.company.id,
            'company_ids': [Command.set((cls.company | cls.other).ids)],
            'group_ids': [Command.set([
                cls.env.ref('base.group_user').id, cls.env.ref('point_of_sale.group_pos_user').id,
            ])],
        })
        cls.item = cls.env['baseer.end.day.item'].create({
            'name': 'فحم (اختبار تقرير نهاية اليوم)', 'english_name': 'Charcoal test fixture',
        })
        cls.advance = cls.env['baseer.end.day.item'].create({'name': 'Advance', 'is_advance': True})
        cls.employee = cls.env['hr.employee'].create({'name': 'Test employee', 'company_id': cls.company.id})

    def _day(self, month, day, *, deposit=0, company=None, **kwargs):
        Reports = self.env['baseer.end.day.report'].with_company(company or self.company)
        return Reports.create({'business_date': date(2026, month, day), 'deposit_amount': deposit, **kwargs})

    def _expense(self, report, amount, *, kind='custody', item=None, employee=None):
        item = item or self.item
        return self.env['baseer.end.day.line'].with_company(report.company_id).create({
            'report_id': report.id,
            'type': kind,
            'item_id': item.id,
            'employee_id': employee.id if employee else False,
            'amount': amount,
            'receipt_uploads': [] if item.is_advance else receipt_uploads(),
        })

    def _session(self, business_date=None, payment_methods=None):
        values = {'name': 'End-of-day test POS'}
        if payment_methods is not None:
            values['payment_method_ids'] = [Command.set(payment_methods.ids)]
        config = self.env['pos.config'].create(values)
        config.open_ui()
        self.assertTrue(config.current_session_id)
        session = config.current_session_id
        session.start_at = datetime.combine(business_date or date(2026, 2, 2), time(12))
        return session

    def _confirm_day(self, report, session=None):
        report.session_ids = [Command.set((session or self._session(report.business_date)).ids)]
        report.action_confirm()

    def _order(self, session, quantity, state):
        product = self.env['product.product'].create({'name': 'End-of-day fixture', 'list_price': 10})
        order = self.env['pos.order'].create({
            'company_id': session.company_id.id, 'session_id': session.id,
            'amount_tax': 0, 'amount_total': 10 * quantity, 'amount_paid': 0, 'amount_return': 0,
            'lines': [Command.create({'product_id': product.id, 'qty': quantity, 'price_unit': 10,
                                      'price_subtotal': 10 * quantity, 'price_subtotal_incl': 10 * quantity,
                                      'full_product_name': product.display_name})],
        })
        if state != 'draft':
            order.write({'state': state})
        return order

    def test_archive_thermal_preview_requires_confirmation_and_never_queues_print(self):
        report = self._day(3, 1)
        with self.assertRaises(UserError):
            report.get_thermal_preview_image()

        self._confirm_day(report)
        jobs = self.env['baseer.print.job'].sudo()
        count = jobs.search_count([])
        with patch.object(type(report), '_end_day_image', return_value=(b'preview', 576, 10, 'digest')) as render:
            result = report.get_thermal_preview_image()
            render.assert_called_once()
        self.assertEqual(result['filename'], 'end-of-day-thermal-2026-03-01.jpg')
        self.assertEqual(result['image'], 'cHJldmlldw==')
        self.assertEqual(jobs.search_count([]), count)

    def test_design_styles_compile_with_odoo_sass(self):
        for name in ('workspace', 'entry_dialogs', 'archive'):
            with tools.file_open(f'baseer_end_of_day/static/src/{name}.scss', 'r') as style:
                self.assertTrue(sass.compile(string=style.read()))

    def test_a4_share_renders_a_confirmed_report(self):
        report = self._day(3, 1)
        self._expense(report, 180, kind='cash')
        self._confirm_day(report)
        result = report.get_a4_share_image()
        self.assertEqual(result['filename'], 'end-of-day-2026-03-01.jpg')
        with Image.open(io.BytesIO(base64.b64decode(result['image']))) as shared:
            self.assertEqual(shared.size, (1050, 1485))
            self.assertEqual(shared.info['dpi'], (127, 127))

    def test_a4_share_preserves_the_bottom_of_a_tall_report(self):
        report = self._day(3, 1)
        self._confirm_day(report)
        with Image.new('RGB', (945, 1700), 'white') as source, io.BytesIO() as jpeg:
            ImageDraw.Draw(source).rectangle((430, 1600, 515, 1650), fill='black')
            source.save(jpeg, 'JPEG')
            rendered = (jpeg.getvalue(), source.width, source.height, 'digest')
        with patch.object(type(report), '_end_day_image', return_value=rendered):
            result = report.get_a4_share_image()
        with Image.open(io.BytesIO(base64.b64decode(result['image']))) as shared:
            self.assertEqual(shared.size, (1050, 1485))
            self.assertLess(max(shared.getpixel((525, 1410))), 20)

    def test_session_lookup_uses_the_report_date_and_only_safe_fields(self):
        self.company.partner_id.tz = 'Asia/Riyadh'
        selected_date = date(2026, 2, 2)
        morning = self._session(selected_date)
        morning.start_at = datetime(2026, 2, 2, 6)
        evening = self._session(selected_date)
        evening.write({'start_at': datetime(2026, 2, 2, 15), 'stop_at': datetime(2026, 2, 2, 22)})
        self._session(date(2026, 2, 3))
        selector = self.env['baseer.end.day.session.choice'].with_user(self.cashier)
        result = selector.lookup_for_report_day(selected_date.isoformat())
        sessions = morning | evening
        self.assertCountEqual([row['id'] for row in result], sessions.ids)
        self.assertEqual(set(result[0]), {'id', 'name', 'business_date'})
        self.assertFalse(selector.lookup_for_report_day(selected_date.isoformat(), 'unmatched search'))
        self.assertNotIn(evening.id, [row['id'] for row in selector.lookup_for_report_day('2026-02-03')])

        self._order(morning, 10, 'done')
        self._order(evening, 20, 'done')
        session_status = sessions.read(['state', 'stop_at'])
        report = self._day(2, 2, session_ids=[Command.set(sessions.ids)])
        report.action_confirm()
        self.assertEqual(report.sales_total, 300)
        self.assertEqual(sessions.read(['state', 'stop_at']), session_status)

    def test_custody_resets_month_and_excludes_future_or_foreign_company(self):
        prior = self._day(1, 31, deposit=500)
        self._expense(prior, 100)
        self._confirm_day(prior)
        first = self._day(2, 1, deposit=70)
        self._expense(first, 20)
        as_of = self._day(2, 3, deposit=25)
        self._expense(as_of, 15)
        future = self._day(2, 4, deposit=90)
        self._expense(future, 5)
        self._confirm_day(future)
        self._day(2, 2, deposit=800, company=self.other)
        self._day(3, 1, deposit=320)

        self.assertEqual(first.custody_remaining, 50)
        self.assertEqual(as_of.custody_remaining, 10)
        self.assertEqual(future.custody_remaining, 85)
        self._confirm_day(as_of)
        first.deposit_amount = 71.50
        self._expense(first, 0.50)
        self._confirm_day(first)
        self.assertEqual(as_of.custody_month_deposits, 96.50)
        self.assertEqual(as_of.custody_month_expenses, 35.50)
        self.assertEqual(as_of.custody_remaining, 61)
        self.assertEqual(future.custody_remaining, 146)

    def test_pos_snapshot_uses_signed_payments_and_ignores_drafts(self):
        session = self._session()
        card = session.config_id.payment_method_ids[:1]
        self.assertTrue(card)
        sale = self._order(session, 10, 'draft')
        refund = self._order(session, -1, 'draft')
        draft = self._order(session, 7, 'draft')
        self._order(session, 6, 'cancel')
        self.env['pos.payment'].create([
            {'pos_order_id': sale.id, 'payment_method_id': card.id, 'amount': 100},
            {'pos_order_id': refund.id, 'payment_method_id': card.id, 'amount': -10},
            {'pos_order_id': draft.id, 'payment_method_id': card.id, 'amount': 70},
        ])
        sale.write({'state': 'done', 'amount_paid': 100})
        refund.write({'state': 'done', 'amount_paid': -10})
        report = self._day(2, 2, session_ids=[Command.set(session.ids)],
                           card_method_ids=[Command.set(card.ids)])
        self.env['baseer.end.day.terminal'].create([
            {'report_id': report.id, 'name': 'Terminal 1', 'amount': 50},
            {'report_id': report.id, 'name': 'Terminal 2', 'amount': 35},
        ])
        self.assertEqual(report.sales_total, 90)
        self.assertEqual(report.card_total, 90)
        self.assertEqual(report.terminal_total, 85)
        self.assertEqual(report.card_difference, -5)
        self.assertEqual(report.payment_line_ids.amount, 90)
        self.assertTrue(report.has_purchases_ratio)

        initial_session_state = session.state
        report.action_confirm()
        self.assertEqual(report.state, 'confirmed')
        self.assertEqual(session.state, initial_session_state)
        legacy = report.get_saved_reconciliation()['methods'][0]
        self.assertIsNone(legacy['settled'])
        self.assertIsNone(legacy['difference'])
        self.assertEqual(report.card_difference, -5)
        with self.assertRaises(UserError):
            report.terminal_ids[0].amount = 91
        with self.assertRaises(ValidationError):
            self._day(2, 3, session_ids=[Command.set(session.ids)])
        other_report = self._day(2, 3)
        with self.assertRaises(ValidationError):
            other_report.session_ids = [Command.link(session.id)]
        self.assertFalse(other_report.session_ids)
        with self.assertRaises(AccessError):
            other_report.session_ids = [Command.update(session.id, {'state': 'closed'})]
        with self.assertRaises(AccessError):
            other_report.card_method_ids = [Command.update(card.id, {'name': 'Forbidden rename'})]
        self.assertEqual(session.state, initial_session_state)

    def test_reconciliation_previews_and_saves_only_actual_session_payments(self):
        journal = self.env['account.journal'].search([
            ('company_id', '=', self.company.id), ('type', '=', 'bank'),
        ], limit=1)
        method, transfer = self.env['pos.payment.method'].create([
            {'name': name, 'company_id': self.company.id, 'journal_id': journal.id}
            for name in ('Bank', 'Transfer')
        ])
        cash_journal = self.env['account.journal'].create({
            'name': 'End-of-day test cash', 'code': 'EODTC', 'type': 'cash', 'company_id': self.company.id,
        })
        cash = self.env['pos.payment.method'].create({
            'name': 'Cash', 'company_id': self.company.id, 'journal_id': cash_journal.id,
        })
        session = self._session(payment_methods=method | transfer | cash)
        unused = self.env['pos.payment.method'].create({
            'name': method.name, 'company_id': self.company.id, 'active': False,
        })
        foreign = self.env['pos.payment.method'].with_company(self.other).create({
            'name': 'Other bank', 'company_id': self.other.id,
        })
        sale = self._order(session, 350, 'draft')
        refund = self._order(session, -6, 'draft')
        mixed_order = self._order(session, 5, 'draft')
        self.env['pos.payment'].create([
            {'pos_order_id': sale.id, 'payment_method_id': method.id, 'amount': 3500},
            {'pos_order_id': refund.id, 'payment_method_id': method.id, 'amount': -60},
            {'pos_order_id': mixed_order.id, 'payment_method_id': transfer.id, 'amount': 10},
            {'pos_order_id': mixed_order.id, 'payment_method_id': cash.id, 'amount': 40},
        ])
        sale.write({'state': 'done', 'amount_paid': 3500})
        refund.write({'state': 'done', 'amount_paid': -60})
        mixed_order.write({'state': 'done', 'amount_paid': 50})
        Reports = self.env['baseer.end.day.report'].with_user(self.cashier)
        day = '2026-02-02'
        report_count = Reports.search_count([])
        initial_session_state = session.read(['state', 'stop_at'])
        blank = Reports.preview_reconciliation(day, session.ids)
        transfer_row = {'id': transfer.id, 'name': transfer.name, 'accepts_devices': False,
                        'recorded': 10, 'settled': None, 'difference': None}
        cash_row = {'id': cash.id, 'name': cash.name, 'accepts_devices': False,
                    'recorded': 40, 'settled': None, 'difference': None}
        self.assertEqual(blank, {
            'sales_total': 3490, 'currency': self.company.currency_id.name, 'has_open_sessions': True,
            'methods': [{'id': method.id, 'name': method.name, 'accepts_devices': True,
                         'recorded': 3440, 'settled': None, 'difference': None}, transfer_row, cash_row],
        })
        zero = Reports.preview_reconciliation(day, session.ids, [
            {'method_id': method.id, 'amount': '0'},
            {'method_id': unused.id, 'amount': '100'},
        ])['methods']
        self.assertEqual(zero, [{
            'id': method.id, 'name': method.name, 'accepts_devices': True,
            'recorded': 3440, 'settled': 0, 'difference': -3440,
        }, transfer_row, cash_row])
        inputs = [{'method_id': method.id, 'amount': amount} for amount in ('2400.11', '1599.89')]
        settled = Reports.preview_reconciliation(day, session.ids, inputs)['methods'][0]
        self.assertEqual((settled['recorded'], settled['settled'], settled['difference']), (3440, 4000, 560))
        self.assertEqual(Reports.search_count([]), report_count)
        self.assertEqual(session.read(['state', 'stop_at']), initial_session_state)
        with self.assertRaises(AccessError):
            Reports.preview_reconciliation(day, session.ids, [{'method_id': foreign.id, 'amount': '100'}])
        with self.assertRaises(ValidationError):
            Reports.preview_reconciliation(day, session.ids, [{'method_id': method.id, 'amount': '0.001'}])

        report = Reports.create({'business_date': day})
        report.write({
            'session_ids': [Command.set(session.ids)],
            'terminal_ids': [Command.create({
                'name': name, 'method_choice_id': method.id, 'amount': amount,
            }) for name, amount in [('1', 2400.11), ('2', 1599.89)]],
        })
        self.assertFalse(report.card_method_ids)
        self.assertEqual((report.card_total, report.terminal_total, report.card_difference), (3440, 4000, 560))
        report.write({'terminal_ids': [Command.create({
            'name': payment.name, 'method_choice_id': payment.id, 'amount': amount,
        }) for payment, amount in [(transfer, 11), (cash, 38)]]})
        transfer_entry = report.terminal_ids.filtered(lambda line: line.method_choice_id.id == transfer.id)
        self.assertEqual(transfer_entry.name, f'Payment settlement {transfer.id}')
        transfer_entry.name = 'Changed settlement name'
        self.assertEqual(transfer_entry.name, f'Payment settlement {transfer.id}')
        with self.assertRaisesRegex(ValidationError, 'Only one settlement amount'):
            report.write({'terminal_ids': [Command.create({
                'name': '3', 'method_choice_id': transfer.id, 'amount': 10,
            })]})
        with self.assertRaisesRegex(ValidationError, 'Only one settlement amount'):
            report.terminal_ids[0].method_choice_id = transfer.id
        with self.assertRaises(ValidationError):
            report.terminal_ids[0].method_choice_id = unused.id
        with self.assertRaises(ValidationError):
            report.session_ids = [Command.clear()]
        self.assertEqual(report.session_ids.ids, session.ids)
        self.assertEqual(set(report.terminal_ids.method_choice_id.ids), {method.id, transfer.id, cash.id})
        first = report.terminal_ids[:1]
        original = [{'id': first.id, 'amount': '2400.11', 'method_id': method.id}]
        first.amount = 2399.11
        update = {'terminal_ids': [Command.update(first.id, {'amount': '2400.11'})]}
        with self.assertRaises(UserError):
            Reports.save_reconciliation_report(update, report.id, False, original)
        self.assertEqual(first.amount, 2399.11)
        fresh = [{'id': first.id, 'amount': '2399.11', 'method_id': method.id}]
        self.assertEqual(Reports.save_reconciliation_report(update, report.id, False, fresh), report.id)
        self.assertEqual(first.amount, 2400.11)
        self.assertEqual(Reports.save_reconciliation_report({'note': 'Reconciled'}, report.id), report.id)
        self.assertEqual(report.get_saved_reconciliation()['methods'], [
            settled, dict(transfer_row, settled=11, difference=1), dict(cash_row, settled=38, difference=-2),
        ])
        print_rows = report._end_day_linked_card_print_values()['card_methods']
        self.assertEqual([len(row['devices']) for row in print_rows], [2, 0, 0])
        document = report._end_day_print_values()
        for template in ('end_of_day_a4_content', 'end_of_day_share_image'):
            rendered = self.env['ir.qweb']._render(f'baseer_end_of_day.{template}', {'document': document})
            self.assertNotIn('تأمين الأسياخ المسترد', rendered)
            sheet = html.fromstring(rendered)
            rows = sheet.xpath('//tr[@class="end-day-a4-payment-method"]')
            self.assertEqual([row.xpath('./th/bdi/text()')[0] for row in rows],
                             [row['name'] for row in print_rows])
            self.assertEqual([row.xpath('./td/bdi/text()') for row in rows], [
                ['3,440.00', '4,000.00', '+560.00'], ['10.00', '11.00', '+1.00'], ['40.00', '38.00', '-2.00'],
            ])
            self.assertEqual([len(row.xpath('.//span[@class="end-day-a4-device"]')) for row in rows], [2, 0, 0])
        with self.assertRaises(UserError):
            Reports.preview_reconciliation(day, session.ids, report_id=report.id)

    def test_reconciliation_save_rolls_back_and_only_authorized_users_delete_drafts(self):
        Reports = self.env['baseer.end.day.report'].with_user(self.cashier)
        Terminals = self.env['baseer.end.day.terminal'].with_user(self.cashier)
        report_count, terminal_count = Reports.search_count([]), Terminals.search_count([])
        with self.assertRaises(UserError):
            Reports.save_reconciliation_report({
                'business_date': '2026-03-01',
                'terminal_ids': [Command.create({'name': '1', 'amount': 125})],
            })
        self.assertEqual(Reports.search_count([]), report_count)
        self.assertEqual(Terminals.search_count([]), terminal_count)

        draft = self._day(3, 1)
        other = self._day(3, 3)
        cash = self._expense(other, 50, kind='cash')
        custody = self._expense(other, 60)
        terminal = Terminals.create({'report_id': other.id, 'name': '1', 'amount': 70})
        for field, entry in [('cash_line_ids', cash), ('custody_line_ids', custody), ('terminal_ids', terminal)]:
            for command in (Command.update(entry.id, {'amount': 99}), Command.delete(entry.id),
                            Command.link(entry.id), Command.clear()):
                with self.assertRaises(AccessError):
                    draft.write({field: [command]})
            with self.assertRaises(AccessError):
                other.write({field: [Command.update(entry.id, {'company_id': self.other.id})]})
            with self.assertRaises(AccessError):
                entry.write({'currency_id': self.company.currency_id.id})
        self.assertEqual((cash.amount, custody.amount, terminal.amount), (50, 60, 70))

        cashier_draft = draft.with_user(self.cashier)
        self.assertTrue(draft.can_delete_draft)
        self.assertFalse(cashier_draft.can_delete_draft)
        with self.assertRaises(AccessError):
            cashier_draft.unlink()
        draft.unlink()
        self.assertFalse(draft.exists())

        confirmed = self._day(3, 2)
        self._confirm_day(confirmed)
        self.assertFalse(confirmed.can_delete_draft)
        with self.assertRaises(UserError):
            confirmed.unlink()

    def test_skewer_deposit_is_available_only_for_the_shami_company(self):
        self.company.company_registry = '2052101254'
        Reports = self.env['baseer.end.day.report'].with_user(self.cashier)
        shami = Reports.with_context(allowed_company_ids=[self.company.id, self.other.id])
        other = Reports.with_context(allowed_company_ids=[self.other.id, self.company.id])
        self.assertTrue(shami.default_get(['show_skewer_deposit'])['show_skewer_deposit'])
        self.assertFalse(other.default_get(['show_skewer_deposit'])['show_skewer_deposit'])

        day = date(2026, 2, 3)
        report = shami.create({'business_date': day, 'skewer_deposit': 42})
        with self.assertRaisesRegex(ValidationError, 'unavailable for this company'):
            other.create({'business_date': day, 'skewer_deposit': 42})
        other_report = other.create({'business_date': day, 'note': 'Normal report'})
        self.assertFalse(other_report.show_skewer_deposit)
        with self.assertRaisesRegex(ValidationError, 'unavailable for this company'):
            other_report.write({'skewer_deposit': 42})
        other_report.write({'note': 'Saved without a skewer deposit'})

        self._confirm_day(report.with_env(self.env))
        document = report._end_day_print_values()
        for template in ('end_of_day_a4_content', 'end_of_day_share_image', 'end_of_day_thermal'):
            rendered = self.env['ir.qweb']._render(f'baseer_end_of_day.{template}', {'document': document})
            self.assertIn('تأمين الأسياخ المسترد', rendered)
        self.assertEqual(document['skewer_deposit'], '42.00')

    def test_purchase_ratios_exclude_advances_and_reset_each_month(self):
        self.company.company_registry = '2052101254'
        previous = self._day(1, 31, deposit=200)
        self._expense(previous, 100)
        self._confirm_day(previous)
        first = self._day(2, 1, deposit=200)
        self._expense(first, 20, kind='cash')
        self._expense(first, 15, kind='cash', item=self.advance, employee=self.employee)
        self._expense(first, 10)
        day = self._day(2, 3, deposit=200, skewer_deposit=42)
        self._expense(day, 20)
        self._expense(day, 75, kind='cash', item=self.advance, employee=self.employee)
        self._expense(self._day(2, 4), 80)
        self._day(2, 2, deposit=800, company=self.other)
        next_month = self._day(3, 1, deposit=400)

        self.assertEqual(first.cash_total, 35)
        self.assertEqual(first.purchases_total, 30)
        self.assertEqual(day.purchases_total, 20)
        self.assertEqual(day.skewer_deposit, 42)
        self.assertEqual(day.purchases_month_total, 20)
        self.assertFalse(day.has_purchases_ratio)
        self.assertFalse(day.has_purchases_month_ratio)
        self.assertEqual(next_month.purchases_month_total, 0)

        first_session = self._session(first.business_date)
        self._order(first_session, 10, 'done')
        self._confirm_day(first, first_session)
        session = self._session(day.business_date)
        self._order(session, 30, 'done')
        day.session_ids = [Command.set(session.ids)]
        self.assertEqual(day.sales_total, 300)
        self.assertEqual(day.purchases_month_total, 50)
        self.assertEqual(day.sales_month_total, 400)
        self.assertEqual(day.purchases_ratio, 6.67)
        self.assertEqual(day.purchases_month_ratio, 12.50)

    def test_session_business_date_is_local_and_cannot_move_months(self):
        self.company.partner_id.tz = 'Asia/Riyadh'
        session = self._session(date(2026, 1, 31))
        session.start_at = datetime(2026, 1, 31, 22)
        with self.assertRaises(ValidationError):
            self._day(1, 31, session_ids=[Command.set(session.ids)])
        report = self._day(2, 1, session_ids=[Command.set(session.ids)])
        with self.assertRaises(ValidationError):
            report.business_date = date(2026, 1, 31)
        self.assertEqual(report.business_date, date(2026, 2, 1))

    def test_cashier_is_in_active_company_and_cannot_forge_totals(self):
        own = self._day(2, 1)
        foreign = self._day(2, 2, company=self.other)
        active = own.with_user(self.cashier).with_context(allowed_company_ids=[self.company.id, self.other.id])
        self.assertEqual(active.search([('id', 'in', (own | foreign).ids)]), active)
        with self.assertRaises(AccessError):
            active.browse(foreign.id).read(['deposit_amount'])
        with self.assertRaises(AccessError):
            active.sales_total = 12
        with self.assertRaises(AccessError):
            active.state = 'confirmed'
        with self.assertRaises(AccessError):
            active.create({'business_date': date(2026, 2, 4), 'company_id': self.other.id})
        with self.assertRaises(ValidationError):
            self._expense(own, 0.123, kind='cash')
        with self.assertRaises(ValidationError):
            self._expense(own, 1, kind='cash', item=self.advance)
        self.assertIn(self.item.id, dict(self.item.with_user(self.cashier).name_search('coal')))

    def test_native_accountant_and_system_user_use_label_only_sources(self):
        session = self._session()
        method = session.config_id.payment_method_ids[:1]
        self.assertTrue(method)
        order = self._order(session, 2, 'draft')
        self.env['pos.payment'].create({
            'pos_order_id': order.id, 'payment_method_id': method.id, 'amount': 20,
        })
        order.write({'state': 'done', 'amount_paid': 20})
        accountant = self.env['res.users'].create({
            'name': 'End-of-day native accountant',
            'login': 'end-of-day-accountant-test',
            'company_id': self.company.id,
            'company_ids': [Command.set((self.company | self.other).ids)],
            'group_ids': [Command.set([self.env.ref('account.group_account_invoice').id])],
        })
        system_user = self.env['res.users'].create({
            'name': 'End-of-day system administrator',
            'login': 'end-of-day-system-admin-test',
            'company_id': self.company.id,
            'company_ids': [Command.set(self.company.ids)],
            'group_ids': [Command.set([self.env.ref('base.group_system').id])],
        })
        for operator in accountant | system_user:
            self.assertFalse(operator.has_group('point_of_sale.group_pos_user'))
            session_choices = self.env['baseer.end.day.session.choice'].with_user(operator)
            method_choices = self.env['baseer.end.day.method.choice'].with_user(operator)
            self.assertEqual(session_choices.browse(session.id).read(['name', 'business_date'])[0]['business_date'],
                             date(2026, 2, 2))
            self.assertTrue(method_choices.browse(method.id).read(['display_name']))
            self.assertNotIn('access_token', session_choices.fields_get())
            with self.assertRaises(AccessError):
                session.with_user(operator).read(['access_token'])
            with self.assertRaises(AccessError):
                method.with_user(operator).read(['name'])
            with self.assertRaises(AccessError):
                session.with_user(operator).check_access('write')
            with self.assertRaises(AccessError):
                method.with_user(operator).check_access('write')
        with self.assertRaises(AccessError):
            session.config_id.with_user(accountant).check_access('read')

        reports = self.env['baseer.end.day.report'].with_user(accountant)
        report = reports.create({
            'business_date': date(2026, 2, 2),
            'session_choice_ids': [Command.set(session.ids)],
            'card_method_choice_ids': [Command.set(method.ids)],
        })
        report.action_refresh_sales()
        self.assertEqual(report.read(['session_choice_ids'])[0]['session_choice_ids'], session.ids)
        self.assertEqual(report.session_labels, session.name)
        self.assertEqual(report.card_total, 20)
        self.assertEqual(report.payment_line_ids.payment_method_label, method.name)
        with self.assertRaises(ValueError):
            reports.search([('session_ids.access_token', '!=', False)])
        report.card_method_choice_ids = [Command.clear()]
        self.assertEqual(report.card_total, 0)
        report.card_method_choice_ids = [Command.set(method.ids)]
        self.assertEqual(report.card_total, 20)
        foreign_reports = reports.with_context(allowed_company_ids=[self.other.id, self.company.id])
        self.assertFalse(foreign_reports.search([('id', '=', report.id)]))
        foreign_lookup = self.env['baseer.end.day.session.choice'].with_env(foreign_reports.env)
        self.assertFalse(foreign_lookup.search([('id', '=', session.id)]))
        with self.assertRaises(AccessError):
            foreign_reports.create({'business_date': date(2026, 2, 2), 'session_choice_ids': [Command.set(session.ids)]})
