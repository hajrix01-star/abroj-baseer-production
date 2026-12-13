from datetime import date, timedelta
from unittest.mock import patch
from uuid import uuid4

import requests

from odoo import Command
from odoo.addons.baseer_end_of_day.models.vendor_bill import NOTIFY_COMPANY_IDS
from odoo.tests.common import TransactionCase, tagged

from .test_vendor_bills import TestEndDayVendorBills


MODULE = 'odoo.addons.baseer_end_of_day.models.vendor_bill'
URL = 'https://example.invalid/hook'
TOKEN = 'test-token'


@tagged('post_install', '-at_install')
class TestVendorBillNotify(TransactionCase):
    business_date = date(2026, 6, 19)
    _as_user = TestEndDayVendorBills._as_user
    _report_model = TestEndDayVendorBills._report_model
    _line_values = TestEndDayVendorBills._line_values
    _save = TestEndDayVendorBills._save
    _bills = TestEndDayVendorBills._bills
    _confirm = TestEndDayVendorBills._confirm

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        cls.other_company = cls.env['res.company'].create({'name': 'Notification other company'})
        cls.cashier, cls.accountant = cls.env['res.users'].create([
            {
                'name': 'Notification ' + role,
                'login': 'eod-notify-' + role,
                'company_id': cls.company.id,
                'company_ids': [Command.set((cls.company | cls.other_company).ids)],
                'group_ids': [Command.set([cls.env.ref('base.group_user').id, cls.env.ref(group).id])],
            }
            for role, group in (('cashier', 'point_of_sale.group_pos_user'),
                                ('accountant', 'account.group_account_invoice'))
        ])
        for company, code in ((cls.company, 'ENOT1'), (cls.other_company, 'ENOT2')):
            cls.env['account.journal'].create({
                'name': 'Notification purchases', 'code': code, 'type': 'purchase', 'company_id': company.id,
            })
        payable = cls.env['account.account'].create({
            'name': 'Notification payable',
            'code': '979851',
            'account_type': 'liability_payable',
            'reconcile': True,
            'company_ids': [Command.set(cls.company.ids)],
        })
        cls.supplier = cls.env['res.partner'].create({
            'name': 'Notification supplier', 'supplier_rank': 1,
            'property_account_payable_id': payable.id,
        })
        cls.item = cls.env['baseer.end.day.item'].create({'name': 'Notification item'})
        cls.other_supplier = cls.env['res.partner'].create({
            'name': 'Notification other supplier', 'supplier_rank': 1,
            'company_id': cls.other_company.id,
        })
        cls.other_item = cls.env['baseer.end.day.item'].with_company(cls.other_company).create({
            'name': 'Notification other item',
        })

    @staticmethod
    def _send_callbacks(mock):
        return [c.args[0] for c in mock.add.call_args_list if getattr(c.args[0], '__name__', '') == 'send']

    def _params(self, url=URL, token=TOKEN):
        params = self.env['ir.config_parameter'].sudo()
        params.set_param('baseer_eod.notify_webhook_url', url)
        params.set_param('baseer_eod.notify_webhook_token', token)

    def _make_report(self, company=None):
        reports = self._report_model(company)
        item = self.other_item if company == self.other_company else self.item
        supplier = self.other_supplier if company == self.other_company else self.supplier
        values = self._line_values(item_id=item.id, supplier_id=supplier.id, invoice_reference=str(uuid4()))
        return reports.browse(self._save(values, reports=reports))

    def _make_bill(self, company=None):
        report = self._make_report(company)
        self._confirm(report)
        return report, self._bills(report.cash_line_ids).ensure_one()

    def test_notify_company_ids(self):
        self.assertEqual(NOTIFY_COMPANY_IDS, frozenset({1, 2, 3}))
        self.assertNotIn(54, NOTIFY_COMPANY_IDS)
        self.assertNotIn(56, NOTIFY_COMPANY_IDS)

    def test_missing_configuration_and_disallowed_company(self):
        for index, (url, token) in enumerate((('', ''), ('', TOKEN), (URL, ''))):
            with self.subTest(url=url, token=token):
                self.business_date = date(2026, 6, 19) + timedelta(days=index)
                self._params(url, token)
                with patch(MODULE + '.NOTIFY_COMPANY_IDS', frozenset({self.company.id})), \
                        patch.object(self.cr, 'postcommit') as postcommit, \
                        patch(MODULE + '.requests.post') as post:
                    self._make_bill()
                    self.assertFalse(self._send_callbacks(postcommit))
                    post.assert_not_called()
        self._params()
        with patch(MODULE + '.NOTIFY_COMPANY_IDS', frozenset({self.company.id})), \
                patch.object(self.cr, 'postcommit') as postcommit, patch(MODULE + '.requests.post') as post:
            self._make_bill(self.other_company)
            self.assertFalse(self._send_callbacks(postcommit))
            post.assert_not_called()

    def test_payload_and_deferred_send(self):
        self._params('  ' + URL + '  ', '  ' + TOKEN + '  ')
        for company in (self.company, self.other_company):
            with self.subTest(company=company.id), \
                    patch(MODULE + '.NOTIFY_COMPANY_IDS', frozenset({company.id})), \
                    patch.object(self.cr, 'postcommit') as postcommit, \
                    patch(MODULE + '.requests.post') as post:
                post.return_value.status_code = 200
                report, bill = self._make_bill(company)
                post.assert_not_called()
                callbacks = self._send_callbacks(postcommit)
                self.assertEqual(len(callbacks), 1)
                callbacks[0]()
                post.assert_called_once_with(
                    URL, json={
                        'move_id': bill.id, 'company_id': company.id, 'company_name': company.name,
                        'ref': bill.ref, 'partner': {'id': bill.partner_id.id, 'name': bill.partner_id.name},
                        'baseer_eod_expense_type': 'cash', 'baseer_eod_sessions': report.session_labels,
                        'baseer_eod_report_id': report.id, 'baseer_eod_report_date': self.business_date.isoformat(),
                        'url': f'https://abroj.sa/web#id={bill.id}&model=account.move&cids={company.id}',
                    }, headers={'Authorization': 'Bearer ' + TOKEN, 'Content-Type': 'application/json'}, timeout=5,
                )

    def test_callback_failure_is_safe(self):
        self._params()
        with patch(MODULE + '.NOTIFY_COMPANY_IDS', frozenset({self.company.id})), \
                patch.object(self.cr, 'postcommit') as postcommit, \
                patch(MODULE + '.requests.post') as post:
            report, bill = self._make_bill()
            callbacks = self._send_callbacks(postcommit)
            self.assertEqual(len(callbacks), 1)
            for error in (Exception(URL + ' ' + TOKEN), requests.exceptions.Timeout(URL + ' ' + TOKEN)):
                post.side_effect = error
                with self.assertLogs(MODULE, level='WARNING') as logs:
                    callbacks[0]()
                self.assertNotIn(URL, str(logs.output))
                self.assertNotIn(TOKEN, str(logs.output))
            self.assertTrue(bill.exists())
            self.assertEqual(bill.state, 'draft')
            self.assertFalse(bill.line_ids)
            self.assertFalse(self._bills(report.cash_line_ids).filtered(lambda move: move.state == 'posted'))

    def test_parameter_error_does_not_block_creation(self):
        params_type = type(self.env['ir.config_parameter'])
        original = params_type.get_param

        def get_param(params, key, *args, **kwargs):
            if key == 'baseer_eod.notify_webhook_url':
                raise Exception('test failure')
            return original(params, key, *args, **kwargs)

        with patch(MODULE + '.NOTIFY_COMPANY_IDS', frozenset({self.company.id})), \
                patch.object(params_type, 'get_param', get_param), \
                self.assertLogs(MODULE, level='WARNING'):
            _, bill = self._make_bill()
        self.assertEqual(bill.state, 'draft')

    def test_prepare_action_notifies_pending_bill(self):
        self._params()
        report = self._make_report()
        # Leave the line pending for the accounting action.
        with patch.object(type(self.env['baseer.end.day.line']), '_create_end_day_vendor_bill',
                          return_value=self.env['account.move']):
            self._confirm(report)
        line = report.cash_line_ids.ensure_one()
        with patch(MODULE + '.NOTIFY_COMPANY_IDS', frozenset({self.company.id})), \
                patch.object(self.cr, 'postcommit') as postcommit, \
                patch(MODULE + '.requests.post') as post:
            post.return_value.status_code = 200
            self._as_user(line, self.accountant).action_prepare_vendor_bill()
            post.assert_not_called()
            callbacks = self._send_callbacks(postcommit)
            self.assertEqual(len(callbacks), 1)
            callbacks[0]()
            post.assert_called_once()
