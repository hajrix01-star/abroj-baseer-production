from datetime import date, datetime, time
from unittest.mock import patch

from odoo import Command, fields
from odoo.exceptions import AccessError, ValidationError
from odoo.tests.common import TransactionCase, tagged

from ..models.management_summary import SUMMARY_ACCOUNTING_MANAGER_PARAM
from .receipt_fixture import receipt_uploads


@tagged('post_install', '-at_install')
class TestEndDayManagementSummary(TransactionCase):
    day = date(2026, 4, 4)

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        cls.other_company = cls.env['res.company'].create({'name': 'Other management summary company'})
        (cls.company | cls.other_company).baseer_eod_auto_vendor_bill = False
        managers = {'group_ids': [Command.set([
            cls.env.ref('base.group_user').id,
            cls.env.ref('account.group_account_manager').id,
        ])]}
        (cls.owner, cls.accountant, cls.accounting_manager, cls.other_accounting_manager,
         cls.cashier, cls.branch_manager, cls.generic_user) = cls.env[
            'res.users'
        ].with_context(no_reset_password=True).create([
            {
                'name': f'End-day summary {kind}',
                'login': f'end-day-summary-{kind}',
                'company_id': cls.company.id,
                'company_ids': [Command.set((cls.company | cls.other_company).ids)],
                **roles,
            }
            for kind, roles in (
                ('owner', {'baseer_access_role': 'owner'}),
                ('accountant', {'baseer_access_role': 'accountant'}),
                ('selected-accounting-manager', managers),
                ('other-accounting-manager', managers),
                ('cashier', {'baseer_access_role': 'pos_cashier'}),
                ('branch-manager', {'baseer_access_role': 'cashier'}),
                ('generic', {'group_ids': [Command.set([cls.env.ref(xmlid).id for xmlid in (
                    'base.group_user', 'base.group_system', 'account.group_account_invoice',
                    'point_of_sale.group_pos_user',
                )])]}),
            )
        ])
        cls.env['ir.config_parameter'].set_param(SUMMARY_ACCOUNTING_MANAGER_PARAM, str(cls.accounting_manager.id))
        cls.reports = cls.env['baseer.end.day.report']
        cls.item, cls.advance_item = cls.env['baseer.end.day.item'].create([
            {'name': 'Summary purchase item'},
            {'name': 'Summary employee advance', 'is_advance': True},
        ])
        cls.employee = cls.env['hr.employee'].create({
            'name': 'Summary employee', 'company_id': cls.company.id,
        })

    def _as_role(self, user=None, company=None):
        company = company or self.company
        other = self.other_company if company == self.company else self.company
        return self.reports.with_user(user or self.accounting_manager).with_context(
            allowed_company_ids=[company.id, other.id],
        )

    def _report(self, day=None, deposit=0, company=None, **values):
        return self.reports.with_company(company or self.company).create({
            'business_date': day or self.day, 'deposit_amount': deposit, **values,
        })

    def _expense(self, report, amount, source='cash', **values):
        return self.env['baseer.end.day.line'].create({
            'report_id': report.id, 'item_id': self.item.id,
            'receipt_uploads': [] if values.get('employee_id') else receipt_uploads(),
            'type': source, 'amount': amount, **values,
        })

    def _session(self, day, methods=None):
        values = {'name': 'Management summary POS'}
        if methods is not None:
            values['payment_method_ids'] = [Command.set(methods.ids)]
        config = self.env['pos.config'].create(values)
        config.open_ui()
        session = config.current_session_id.ensure_one()
        session.start_at = datetime.combine(day, time(12))
        return session

    def _confirm(self, report, session=None):
        session = session or self._session(report.business_date)
        report.session_ids = [Command.set(session.ids)]
        report.action_confirm()

    def _sale(self, session, total, payments):
        product = self.env['product.product'].create({'name': 'Management summary POS sale'})
        order = self.env['pos.order'].create({
            'company_id': self.company.id, 'session_id': session.id,
            'amount_tax': 0, 'amount_total': total, 'amount_paid': 0, 'amount_return': 0,
            'lines': [Command.create({
                'product_id': product.id, 'qty': -1 if total < 0 else 1, 'price_unit': abs(total),
                'price_subtotal': total, 'price_subtotal_incl': total, 'full_product_name': product.display_name,
            })],
        })
        receipts = self.env['pos.payment'].create([
            {'pos_order_id': order.id, 'payment_method_id': method.id, 'amount': amount}
            for method, amount in payments
        ])
        order.write({'state': 'done', 'amount_paid': total})
        return receipts

    def test_exact_roles_and_active_company_scope(self):
        local = self._report(deposit=20)
        foreign = self._report(deposit=300, company=self.other_company)
        local_line = self._expense(local, 17)
        foreign_item = self.env['baseer.end.day.item'].with_company(self.other_company).create({
            'name': 'Foreign summary item',
        })
        foreign_line = self.env['baseer.end.day.line'].with_company(self.other_company).create({
            'report_id': foreign.id, 'item_id': foreign_item.id, 'amount': 275, 'type': 'cash',
            'receipt_uploads': receipt_uploads(),
        })

        for user in (self.owner, self.accounting_manager):
            with self.subTest(user=user.login):
                summary = self._as_role(user)
                result = summary.get_management_summary(self.day.isoformat(), self.day.isoformat(), 'draft')
                self.assertEqual(result['company']['name'], self.company.name)
                self.assertEqual(result['company']['currency'], self.company.currency_id.name)
                self.assertEqual(result['cards']['cash_expenses'], 17)
                self.assertEqual([row['id'] for row in result['reports']], [local.id])
                details = summary.get_management_report_details(local.id)
                self.assertEqual([row['id'] for row in details['lines']], [local_line.id])
                with self.assertRaises(AccessError):
                    summary.get_management_report_details(foreign.id)

        switched = self._as_role(company=self.other_company)
        result = switched.get_management_summary(self.day.isoformat(), self.day.isoformat(), 'draft')
        self.assertEqual([row['id'] for row in result['reports']], [foreign.id])
        self.assertEqual(result['cards']['cash_expenses'], 275)
        self.assertEqual(switched.get_management_report_details(foreign.id)['lines'][0]['id'], foreign_line.id)

        for user in (self.accountant, self.other_accounting_manager, self.cashier,
                     self.branch_manager, self.generic_user):
            with self.subTest(user=user.login):
                summary = self._as_role(user)
                with self.assertRaises(AccessError):
                    summary.get_management_summary()
                with self.assertRaises(AccessError):
                    summary.get_management_report_details(local.id)

    def test_accounting_manager_needs_both_the_setting_and_the_native_group(self):
        parameters = self.env['ir.config_parameter']
        manager = self._as_role()
        self.assertTrue(manager.can_view_management_summary())
        parameters.set_param(SUMMARY_ACCOUNTING_MANAGER_PARAM, False)
        self.assertFalse(manager.can_view_management_summary())
        self.assertTrue(self._as_role(self.owner).can_view_management_summary())
        parameters.set_param(SUMMARY_ACCOUNTING_MANAGER_PARAM, str(self.accountant.id))
        self.assertFalse(self._as_role(self.accountant).can_view_management_summary())
        parameters.set_param(SUMMARY_ACCOUNTING_MANAGER_PARAM, str(self.accounting_manager.id))
        self.accounting_manager.write({'group_ids': [Command.unlink(self.env.ref('account.group_account_manager').id)]})
        self.assertFalse(manager.can_view_management_summary())

    def test_defaults_pagination_and_invalid_filters(self):
        draft = self._report()
        summary = self._as_role()
        with patch.object(fields.Date, 'context_today', return_value=self.day):
            result = summary.get_management_summary()
        self.assertEqual((result['date_from'], result['date_to']), ('2026-04-01', '2026-04-30'))
        self.assertEqual((result['report_state'], result['page'], result['page_size']), ('confirmed', 0, 31))
        self.assertFalse(result['reports'])
        page = summary.get_management_summary(self.day.isoformat(), self.day.isoformat(), 'all', page=1)
        self.assertEqual(page['cards']['report_count'], 1)
        self.assertFalse(page['reports'])

        for filters in (
            {'date_from': '31/04/2026'}, {'date_from': '2026-04-05', 'date_to': '2026-04-04'},
            {'report_state': 'posted'}, {'page': True}, {'page': -1},
        ):
            with self.subTest(filters=filters), self.assertRaises(ValidationError):
                summary.get_management_summary(**filters)
        for filters in ({'source': 'bank'}, {'bill_status': 'invalid'}, {'page': -1}):
            with self.subTest(filters=filters), self.assertRaises(ValidationError):
                summary.get_management_report_details(draft.id, **filters)

    def test_cash_uses_pos_metadata_and_every_cash_outlay(self):
        cash_journal, bank_journal = self.env['account.journal'].create([
            {'name': name, 'code': code, 'type': kind, 'company_id': self.company.id}
            for name, code, kind in (
                ('Summary cash journal', 'EDMSC', 'cash'), ('Summary bank journal', 'EDMSD', 'bank'),
            )
        ])
        cash, bank = self.env['pos.payment.method'].create([
            {'name': name, 'company_id': self.company.id, 'journal_id': journal.id}
            for name, journal in (('صندوق الفرع', cash_journal), ('Cash', bank_journal))
        ])
        self.assertTrue(cash.is_cash_count)
        self.assertFalse(bank.is_cash_count)
        session = self._session(self.day, cash | bank)
        receipts = self._sale(session, 300, [(cash, 120), (bank, 180)])
        receipts |= self._sale(session, -20, [(cash, -20)])
        report = self._report()
        self._expense(report, 15)
        advance = self._expense(report, 10, item_id=self.advance_item.id, employee_id=self.employee.id)
        self._expense(report, 8, 'custody')
        self._confirm(report, session)
        payment_snapshot = receipts.read(['amount', 'payment_method_id'])
        session_state = session.read(['state', 'stop_at'])

        summary = self._as_role()
        cards = summary.get_management_summary(self.day.isoformat(), self.day.isoformat())['cards']
        self.assertEqual(cards['sales'], 280)
        self.assertEqual(cards['cash_receipts'], 100)
        self.assertEqual(cards['cash_expenses'], 25)
        self.assertEqual(cards['custody_expenses'], 8)
        self.assertEqual(cards['remaining_cash'], 75)
        self.assertEqual(cards['missing_snapshots'], 0)
        cash_details = summary.get_management_report_details(report.id, 'cash', 'none')
        self.assertEqual(cash_details['total_count'], 2)
        advance_detail = next(row for row in cash_details['lines'] if row['id'] == advance.id)
        self.assertEqual((advance_detail['employee'], advance_detail['amount']), (self.employee.name, 10))
        self.assertEqual(receipts.read(['amount', 'payment_method_id']), payment_snapshot)
        self.assertEqual(session.read(['state', 'stop_at']), session_state)

        # Simulate historical data with POS sessions but no recorded refresh.
        report.flush_recordset(['sales_refreshed_at'])
        self.env.cr.execute(
            'UPDATE baseer_end_day_report SET sales_refreshed_at = NULL WHERE id = %s', [report.id],
        )
        report.invalidate_recordset(['sales_refreshed_at'])
        cards = summary.get_management_summary(self.day.isoformat(), self.day.isoformat())['cards']
        self.assertEqual(cards['missing_snapshots'], 1)
        self.assertEqual(cards['cash_receipts'], 100)
        self.assertIsNone(cards['remaining_cash'])

        draft = self._report(date(2026, 4, 5))
        self._expense(draft, 12)
        draft_cards = summary.get_management_summary('2026-04-05', '2026-04-05', 'draft')['cards']
        self.assertEqual(draft_cards['cash_expenses'], 12)
        self.assertEqual(draft_cards['missing_snapshots'], 1)
        self.assertIsNone(draft_cards['remaining_cash'])

    def test_custody_balance_uses_confirmed_month_predecessors_at_cutoff(self):
        previous_month = self._report(date(2026, 3, 31), deposit=500)
        first = self._report(date(2026, 4, 1), deposit=90)
        draft = self._report(date(2026, 4, 2), deposit=700)
        current = self._report(self.day, deposit=30)
        future = self._report(date(2026, 4, 5), deposit=100)
        for report, amount in ((previous_month, 80), (first, 10), (draft, 20), (current, 5), (future, 7)):
            self._expense(report, amount, 'custody')
            if report != draft:
                self._confirm(report)

        summary = self._as_role()
        day = self.day.isoformat()
        result = summary.get_management_summary(day, day)
        self.assertEqual([row['id'] for row in result['reports']], [current.id])
        self.assertEqual(result['cards']['custody_expenses'], 5)
        self.assertEqual(result['cards']['remaining_custody'], 105)
        month_start = summary.get_management_summary('2026-04-01', '2026-04-01')
        self.assertEqual(month_start['cards']['remaining_custody'], 80)

    def test_vendor_bill_badges_and_detail_filters_read_current_states(self):
        expense_account, payable_account = self.env['account.account'].create([
            {
                'name': name, 'code': code, 'account_type': account_type,
                'reconcile': account_type == 'liability_payable',
                'company_ids': [Command.set(self.company.ids)],
            }
            for name, code, account_type in (
                ('Summary purchases', '979451', 'expense'), ('Summary supplier payable', '979452', 'liability_payable'),
            )
        ])
        self.env['account.journal'].create({
            'name': 'Summary purchase journal', 'code': 'EDMSB', 'type': 'purchase', 'company_id': self.company.id,
        })
        supplier = self.env['res.partner'].create({
            'name': 'Summary supplier', 'company_id': self.company.id,
            'property_account_payable_id': payable_account.id,
        })
        report = self._report()
        other_cash = self._expense(report, 10, item_id=self.advance_item.id, employee_id=self.employee.id)
        self.company.sudo().baseer_eod_auto_vendor_bill = True
        cash = self._expense(report, 15, supplier_id=supplier.id, invoice_reference='SUMMARY-DRAFT')
        custody = self._expense(report, 20, 'custody', supplier_id=supplier.id, invoice_reference='SUMMARY-POSTED')
        cancelled = self._expense(report, 25, 'custody', supplier_id=supplier.id, invoice_reference='SUMMARY-CANCEL')
        self._confirm(report)
        moves = self.env['account.move'].sudo()
        posted_bill = moves.search([('baseer_eod_line_id', '=', custody.id)]).ensure_one()
        posted_bill.write({
            'invoice_date': self.day,
            'invoice_line_ids': [Command.create({
                'name': 'Summary test purchase', 'account_id': expense_account.id,
                'price_unit': 20, 'quantity': 1, 'tax_ids': [Command.clear()],
            })],
        })
        posted_bill.action_post()
        moves.search([('baseer_eod_line_id', '=', cancelled.id)]).ensure_one().button_cancel()
        tracked = moves.search([('baseer_eod_line_id', 'in', report.line_ids.ids)])
        self.assertEqual(len(tracked), 3)
        original_states = tracked.read(['state', 'baseer_eod_line_id'])
        payments = self.env['account.payment'].sudo()
        payment_count = payments.search_count([('company_id', '=', self.company.id)])

        summary = self._as_role()
        day = self.day.isoformat()
        result = summary.get_management_summary(day, day, 'confirmed')
        self.assertEqual(result['cards']['bills'], {'draft': 1, 'posted': 1, 'cancel': 1})
        daily = result['reports'][0]
        self.assertEqual((daily['draft_bills'], daily['posted_bills']), (1, 1))
        details = summary.get_management_report_details(report.id)
        self.assertEqual(details['report'], {'id': report.id, 'date': day})
        self.assertEqual(details['total_count'], 4)
        by_status = {row['bill_status']: row for row in details['lines']}
        self.assertEqual(by_status['draft']['id'], cash.id)
        self.assertEqual(by_status['posted']['id'], custody.id)
        self.assertEqual(by_status['cancel']['id'], cancelled.id)
        self.assertEqual(by_status['none']['id'], other_cash.id)
        self.assertEqual(by_status['posted']['supplier'], supplier.display_name)
        self.assertTrue(by_status['posted']['bill_can_open'])
        only_posted = summary.get_management_report_details(report.id, 'custody', 'posted')
        self.assertEqual((only_posted['total_count'], only_posted['lines']), (1, [by_status['posted']]))
        owner_summary = self._as_role(self.owner)
        owner_row = owner_summary.get_management_report_details(report.id, 'custody', 'posted')['lines'][0]
        self.assertEqual(owner_row['bill_status'], 'posted')
        self.assertEqual(owner_row['bill_can_open'], posted_bill.with_user(self.owner).has_access('read'))
        self.assertFalse(summary.get_management_report_details(report.id, 'cash', 'posted')['lines'])
        self.assertFalse(summary.get_management_report_details(report.id, page=1)['lines'])
        self.assertEqual(tracked.read(['state', 'baseer_eod_line_id']), original_states)
        self.assertEqual(payments.search_count([('company_id', '=', self.company.id)]), payment_count)
