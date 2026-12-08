"""Delivery-app analysis on the isolated financial dashboard."""
from decimal import Decimal
import re
from unittest.mock import patch

from odoo import Command
from odoo.tests.common import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestDeliveryAppsAnalysis(TransactionCase):

    def setUp(self):
        super().setUp()
        self.company = self.env.company
        Account = self.env['account.account'].with_company(self.company)
        self.income = Account.create({
            'code': '958811', 'name': 'Delivery test income',
            'account_type': 'income', 'company_ids': [Command.set(self.company.ids)],
        })
        self.receivable = Account.create({
            'code': '958821', 'name': 'كيتا مستحقات',
            'account_type': 'asset_receivable', 'reconcile': True,
            'company_ids': [Command.set(self.company.ids)],
        })
        self.bank = Account.create({
            'code': '958831', 'name': 'Delivery test bank',
            'account_type': 'asset_cash',
            'company_ids': [Command.set(self.company.ids)],
        })
        self.vat = Account.create({
            'code': '958841', 'name': 'Delivery test VAT',
            'account_type': 'liability_current',
            'company_ids': [Command.set(self.company.ids)],
        })
        self.fees = self.env['account.account'].with_company(self.company).search([
            ('company_ids', 'in', self.company.id), ('code', '=', '400011'),
        ], limit=1) or Account.create({
            'code': '400011', 'name': 'عمولات التطبيقات',
            'account_type': 'expense', 'company_ids': [Command.set(self.company.ids)],
        })
        self.balance = Account.create({
            'code': '958851', 'name': 'Delivery test clearing',
            'account_type': 'asset_current',
            'company_ids': [Command.set(self.company.ids)],
        })
        Journal = self.env['account.journal'].with_company(self.company)
        self.general = Journal.create({
            'name': 'Delivery test general', 'code': 'DTG',
            'type': 'general', 'company_id': self.company.id,
        })
        self.bank_journal = Journal.create({
            'name': 'Delivery test bank journal', 'code': 'DTB',
            'type': 'bank', 'company_id': self.company.id,
        })
        self.sale_journal = Journal.create({
            'name': 'Delivery test sale', 'code': 'DTS',
            'type': 'sale', 'company_id': self.company.id,
        })
        self.partner = self.env['res.partner'].with_company(self.company).create({
            'name': 'Keeta',
            'property_account_receivable_id': self.receivable.id,
        })
        self.sale_tax = self.env['account.tax'].with_company(self.company).create({
            'name': 'Delivery Sale 15%', 'amount': 15, 'amount_type': 'percent',
            'type_tax_use': 'sale', 'company_id': self.company.id,
        })
        self.sale_tax.invoice_repartition_line_ids.filtered(
            lambda line: line.repartition_type == 'tax',
        ).write({'account_id': self.vat.id})
        if 'pos.payment.method' in self.env:
            self.env['pos.payment.method'].with_context(active_test=False).create({
                'name': 'كيتا',
                'company_id': self.company.id,
                'outstanding_account_id': self.receivable.id,
            })
        self.company.write({
            'baseer_delivery_pos_cutover_date': False,
            'baseer_delivery_commission_account_ids': [Command.clear()],
        })
        self.dashboard = self.env['baseer.financial.dashboard.report']
        self.filters = {
            'company_id': self.company.id,
            'date_from': '2048-05-01',
            'date_to': '2048-05-31',
            'journal_ids': [],
            'recognition_basis': 'accrual',
        }

    def _entry(self, day, lines, journal=None):
        move = self.env['account.move'].with_company(self.company).create({
            'date': day,
            'journal_id': (journal or self.general).id,
            'move_type': 'entry',
            'line_ids': [Command.create(vals) for vals in lines],
        })
        move._post(soft=False)
        return move

    def test_keeta_sales_received_fees_share_and_totals(self):
        sale = self.env['account.move'].with_company(self.company).create({
            'move_type': 'out_invoice',
            'partner_id': self.partner.id,
            'journal_id': self.sale_journal.id,
            'invoice_date': '2048-05-10',
            'date': '2048-05-10',
            'invoice_line_ids': [Command.create({
                'name': 'Keeta sale', 'quantity': 1, 'price_unit': 1000,
                'account_id': self.income.id,
                'tax_ids': [Command.set(self.sale_tax.ids)],
            })],
        })
        sale.action_post()
        receipt = self._entry('2048-05-20', [
            {'name': 'Bank', 'account_id': self.bank.id, 'debit': 1000, 'credit': 0},
            {'name': 'Fee', 'account_id': self.fees.id, 'debit': 150, 'credit': 0},
            {'name': 'Settle', 'account_id': self.receivable.id, 'debit': 0, 'credit': 1150,
             'partner_id': self.partner.id},
        ], journal=self.bank_journal)
        sale_rec = sale.line_ids.filtered(lambda line: line.account_id == self.receivable)
        receipt_rec = receipt.line_ids.filtered(lambda line: line.account_id == self.receivable)
        (sale_rec | receipt_rec).reconcile()
        self._entry('2048-05-12', [
            {'name': 'Hall income', 'account_id': self.income.id, 'debit': 0, 'credit': 230},
            {'name': 'Clearing', 'account_id': self.balance.id, 'debit': 230, 'credit': 0},
        ])

        report = self.dashboard.with_context(_baseer_pl_inclusive=True).get_dashboard_report(self.filters)
        income_row = next(row for row in report['rows'] if row['key'] == 'income')
        self.assertEqual(income_row['amounts']['current']['amount'], '1,380.00')

        analysis = report['dashboard']['delivery_apps']
        keeta = next(app for app in analysis['apps'] if app['key'] == 'keeta')
        self.assertEqual(keeta['name_ar'], 'كيتا')
        self.assertEqual(keeta['sales']['amount'], '1,150.00')
        self.assertEqual(keeta['received']['amount'], '1,000.00')
        self.assertEqual(keeta['fees']['amount'], '150.00')
        self.assertEqual(keeta['outstanding']['amount'], '0.00')
        self.assertEqual(keeta['share']['display'], '83.33%')
        self.assertTrue(any(account['id'] == self.receivable.id for account in keeta['mapping']['receivable_accounts']))

        totals = analysis['totals']
        self.assertEqual(totals['sales']['amount'], '1,150.00')
        self.assertEqual(totals['received']['amount'], '1,000.00')
        self.assertEqual(totals['fees']['amount'], '150.00')
        self.assertEqual(totals['outstanding']['amount'], '0.00')
        self.assertEqual(totals['share']['display'], '83.33%')

        drill = self.env['baseer.report.drill'].get_drilldown(
            'profit_loss', self.filters,
            {'kind': 'delivery_app_sales', 'app_key': 'keeta', 'period_key': 'current'},
        )
        self.assertEqual(drill['value'], '1,150.00')
        self.assertEqual({row['key'] for row in drill['rows']}, {sale.id})
        action = self.env['baseer.report.drill'].open_source(
            'profit_loss', self.filters, drill['rows'][0]['source'],
        )
        self.assertEqual((action['res_model'], action['res_id']), ('account.move', sale.id))

        received = self.env['baseer.report.drill'].get_drilldown(
            'profit_loss', self.filters,
            {'kind': 'delivery_app_received', 'app_key': 'keeta', 'period_key': 'current'},
        )
        self.assertEqual(received['value'], '1,000.00')
        self.assertEqual(received['rows'][0]['key'], receipt.id)

        fees = self.env['baseer.report.drill'].get_drilldown(
            'profit_loss', self.filters,
            {'kind': 'delivery_app_fees', 'app_key': 'keeta', 'period_key': 'current'},
        )
        self.assertEqual(fees['value'], '150.00')

        payment = self.dashboard.with_context(_baseer_pl_inclusive=True).get_dashboard_report(
            dict(self.filters, recognition_basis='payment'),
        )
        pay_apps = {app['key']: app for app in payment['dashboard']['delivery_apps']['apps']}
        self.assertEqual(pay_apps['keeta']['sales']['amount'], '1,150.00')
        self.assertEqual(pay_apps['keeta']['received']['amount'], '1,000.00')
        self.assertEqual(payment['dashboard']['delivery_apps']['totals']['share']['display'], '83.33%')

    def test_pos_closing_with_many_payment_methods_attributes_only_funded_share(self):
        Account = self.env['account.account'].with_company(self.company)
        company_ids = [Command.set(self.company.ids)]
        hunger_rec = Account.create({
            'code': '958861', 'name': 'هنقرستيشن مستحقات',
            'account_type': 'asset_current', 'company_ids': company_ids,
        })
        hunger_wallet = Account.create({
            'code': '958862', 'name': 'هنجر',
            'account_type': 'asset_cash', 'company_ids': company_ids,
        })
        cash = Account.create({
            'code': '958863', 'name': 'Delivery test cash',
            'account_type': 'asset_cash', 'company_ids': company_ids,
        })
        keeta_rec = Account.create({
            'code': '958864', 'name': 'كيتا ذمم التشغيل',
            'account_type': 'asset_current', 'company_ids': company_ids,
        })
        # One daily closing: cash 650, Keeta 345, HungerStation 155 against a
        # 1,000 net sale + 150 VAT. Apps own only what their receivable funded.
        closing = self._entry('2048-06-10', [
            {'name': 'Cash', 'account_id': cash.id, 'debit': 650, 'credit': 0},
            {'name': 'Keeta', 'account_id': keeta_rec.id, 'debit': 345, 'credit': 0},
            {'name': 'Hunger', 'account_id': hunger_rec.id, 'debit': 155, 'credit': 0},
            {'name': 'Sales', 'account_id': self.income.id, 'debit': 0, 'credit': 1000,
             'tax_ids': [Command.set(self.sale_tax.ids)]},
        ])
        self.assertEqual(sum(closing.line_ids.mapped('debit')), 1150)
        self._entry('2048-06-15', [
            {'name': 'Wallet', 'account_id': hunger_wallet.id, 'debit': 155, 'credit': 0},
            {'name': 'Settle', 'account_id': hunger_rec.id, 'debit': 0, 'credit': 155},
        ], journal=self.bank_journal)
        fee_partner = self.env['res.partner'].with_company(self.company).create({
            'name': 'رسوم تطبيق هنجر ستيشن',
        })
        fee = self.env['account.move'].with_company(self.company).create({
            'date': '2048-06-20', 'journal_id': self.general.id, 'move_type': 'entry',
            'partner_id': fee_partner.id,
            'line_ids': [
                Command.create({'name': 'Commission', 'account_id': self.fees.id,
                                'debit': 40, 'credit': 0}),
                Command.create({'name': 'Payable', 'account_id': self.balance.id,
                                'debit': 0, 'credit': 40}),
            ],
        })
        fee._post(soft=False)

        filters = dict(self.filters, date_from='2048-06-01', date_to='2048-06-30')
        report = self.dashboard.with_context(_baseer_pl_inclusive=True).get_dashboard_report(filters)
        analysis = report['dashboard']['delivery_apps']
        apps = {app['key']: app for app in analysis['apps']}
        self.assertEqual(apps['keeta']['sales']['amount'], '345.00')
        self.assertEqual(apps['hunger']['sales']['amount'], '155.00')
        self.assertEqual(apps['hunger']['received']['amount'], '155.00')
        self.assertEqual(apps['hunger']['fees']['amount'], '40.00')
        self.assertEqual(analysis['totals']['sales']['amount'], '500.00')
        # Wallets remain liquidity accounts, not app receivables.
        self.assertFalse(any(
            account['id'] == hunger_wallet.id
            for account in apps['hunger']['mapping']['receivable_accounts']
        ))
        drill = self.env['baseer.report.drill'].get_drilldown(
            'profit_loss', filters,
            {'kind': 'delivery_app_sales', 'app_key': 'hunger', 'period_key': 'current'},
        )
        self.assertEqual(drill['value'], '155.00')
        self.assertEqual([row['key'] for row in drill['rows']], [closing.id])
        self.assertEqual(drill['rows'][0]['cells']['amount'], '155.00')

    def test_wallet_and_separate_pos_transfers(self):
        Account = self.env['account.account'].with_company(self.company)
        company_ids = [Command.set(self.company.ids)]
        wallet = Account.create({
            'code': '958871', 'name': 'كيتا محفظة',
            'account_type': 'asset_cash', 'company_ids': company_ids,
        })
        app_rec = Account.create({
            'code': '958872', 'name': 'كيتا تحويلات',
            'account_type': 'asset_current', 'company_ids': company_ids,
        })
        pos_rec = Account.create({
            'code': '958873', 'name': 'POS receivable',
            'account_type': 'asset_receivable', 'reconcile': True, 'company_ids': company_ids,
        })
        self._entry('2048-05-02', [
            {'name': 'Salary', 'account_id': self.bank.id, 'debit': 70},
            {'name': 'Wallet', 'account_id': wallet.id, 'credit': 70},
        ])
        filters = dict(self.filters)
        report = self.dashboard.get_dashboard_report(filters)
        keeta = next(app for app in report['dashboard']['delivery_apps']['apps'] if app['key'] == 'keeta')
        self.assertNotIn(wallet.id, [a['id'] for a in keeta['mapping']['receivable_accounts']])
        self.assertEqual(keeta['received']['amount'], '0.00')

        transfer = self._entry('2048-05-10', [
            {'name': 'App', 'account_id': app_rec.id, 'debit': 300},
            {'name': 'POS', 'account_id': pos_rec.id, 'credit': 300},
        ])
        refund = self._entry('2048-05-11', [
            {'name': 'App refund', 'account_id': app_rec.id, 'credit': 20},
            {'name': 'POS debit', 'account_id': pos_rec.id, 'debit': 40},
            {'name': 'POS credit', 'account_id': pos_rec.id, 'credit': 20},
        ])
        self._entry('2048-06-01', [
            {'name': 'App outside period', 'account_id': app_rec.id, 'debit': 90},
            {'name': 'POS', 'account_id': pos_rec.id, 'credit': 90},
        ])
        settlement = self._entry('2048-05-20', [
            {'name': 'Wallet', 'account_id': wallet.id, 'debit': 200},
            {'name': 'App settlement', 'account_id': app_rec.id, 'credit': 200},
        ])
        report = self.dashboard.get_dashboard_report(filters)
        keeta = next(app for app in report['dashboard']['delivery_apps']['apps'] if app['key'] == 'keeta')
        self.assertEqual(keeta['sales']['amount'], '0.00')
        self.assertEqual(keeta['received']['amount'], '200.00')
        self.assertEqual(keeta['outstanding']['amount'], '-200.00')
        drill = self.env['baseer.report.drill'].get_drilldown(
            'profit_loss', filters,
            {'kind': 'delivery_app_sales', 'app_key': 'keeta', 'period_key': 'current'},
        )
        self.assertEqual(drill['value'], '0.00')
        self.assertFalse(drill['rows'])
        received = self.env['baseer.report.drill'].get_drilldown(
            'profit_loss', filters,
            {'kind': 'delivery_app_received', 'app_key': 'keeta', 'period_key': 'current'},
        )
        self.assertEqual({row['key'] for row in received['rows']}, {settlement.id})
        filtered = self.dashboard.get_dashboard_report(dict(filters, journal_ids=[self.bank_journal.id]))
        filtered_keeta = next(
            app for app in filtered['dashboard']['delivery_apps']['apps'] if app['key'] == 'keeta'
        )
        self.assertEqual(filtered_keeta['sales']['amount'], '0.00')

    def test_delivery_drills_match_dashboard_and_metrics_subset_skips_unused(self):
        sale = self.env['account.move'].with_company(self.company).create({
            'move_type': 'out_invoice',
            'partner_id': self.partner.id,
            'journal_id': self.sale_journal.id,
            'invoice_date': '2048-05-10',
            'date': '2048-05-10',
            'invoice_line_ids': [Command.create({
                'name': 'Keeta sale', 'quantity': 1, 'price_unit': 1000,
                'account_id': self.income.id,
                'tax_ids': [Command.set(self.sale_tax.ids)],
            })],
        })
        sale.action_post()
        receipt = self._entry('2048-05-20', [
            {'name': 'Bank', 'account_id': self.bank.id, 'debit': 1000, 'credit': 0},
            {'name': 'Fee', 'account_id': self.fees.id, 'debit': 150, 'credit': 0},
            {'name': 'Settle', 'account_id': self.receivable.id, 'debit': 0, 'credit': 1150,
             'partner_id': self.partner.id},
        ], journal=self.bank_journal)
        sale_rec = sale.line_ids.filtered(lambda line: line.account_id == self.receivable)
        receipt_rec = receipt.line_ids.filtered(lambda line: line.account_id == self.receivable)
        (sale_rec | receipt_rec).reconcile()
        self._entry('2048-05-22', [
            {'name': 'General app fee', 'account_id': self.fees.id, 'debit': 25, 'credit': 0},
            {'name': 'Cash out', 'account_id': self.bank.id, 'debit': 0, 'credit': 25},
        ])
        self._entry('2048-05-15', [
            {'name': 'Direct bank sale', 'account_id': self.income.id, 'debit': 0, 'credit': 400,
             'tax_ids': [Command.set(self.sale_tax.ids)]},
            {'name': 'Direct bank receipt', 'account_id': self.bank.id, 'debit': 460, 'credit': 0},
        ])

        dash_type = type(self.dashboard)
        for basis in ('payment', 'accrual'):
            filters = dict(self.filters, recognition_basis=basis)
            report = self.dashboard.with_context(_baseer_pl_inclusive=True).get_dashboard_report(filters)
            income_row = next(row for row in report['rows'] if row['key'] == 'income')
            self.assertEqual(income_row['amounts']['current']['amount'], '1,610.00')
            analysis = report['dashboard']['delivery_apps']
            keeta = next(app for app in analysis['apps'] if app['key'] == 'keeta')
            totals = analysis['totals']
            self.assertEqual(keeta['sales']['amount'], '1,150.00')
            self.assertEqual(totals['sales']['amount'], '1,150.00')
            for metric in ('sales', 'received', 'fees'):
                with patch.object(
                    dash_type, '_inclusive_typed_amounts',
                    autospec=True, wraps=dash_type._inclusive_typed_amounts,
                ) as inclusive_spy:
                    app_drill = self.env['baseer.report.drill'].get_drilldown(
                        'profit_loss', filters,
                        {'kind': f'delivery_app_{metric}', 'app_key': 'keeta', 'period_key': 'current'},
                    )
                    self.assertEqual(app_drill['value'], keeta[metric]['amount'])
                    all_drill = self.env['baseer.report.drill'].get_drilldown(
                        'profit_loss', filters,
                        {'kind': f'delivery_apps_{metric}', 'period_key': 'current'},
                    )
                    self.assertEqual(all_drill['value'], totals[metric]['amount'])
                if metric == 'sales':
                    self.assertEqual({row['key'] for row in app_drill['rows']}, {sale.id})
                    self.assertEqual({row['key'] for row in all_drill['rows']}, {sale.id})
                    self.assertEqual(inclusive_spy.call_count, 2)
                    for call in inclusive_spy.call_args_list:
                        move_account_ids = call.kwargs.get('move_account_ids')
                        self.assertTrue(move_account_ids)
                        self.assertIn(self.receivable.id, move_account_ids)

        pay_filters = dict(self.filters, recognition_basis='payment')
        company, journal_ids, periods, _pc, _cc = self.dashboard._scope(pay_filters)
        period = periods[0]
        with (
            patch.object(
                dash_type, '_delivery_app_sales',
                autospec=True, wraps=dash_type._delivery_app_sales,
            ) as sales_spy,
            patch.object(
                dash_type, '_delivery_app_received',
                autospec=True, wraps=dash_type._delivery_app_received,
            ) as received_spy,
        ):
            fees_only = self.dashboard.with_context(
                _baseer_pl_inclusive=True, _baseer_pl_alloc_direct=True,
            )._with_payment_alloc_cache()._delivery_apps_analysis(
                company, journal_ids, period, Decimal('0'), metrics=('fees',),
            )
        self.assertEqual(sales_spy.call_count, 0)
        self.assertEqual(received_spy.call_count, 0)
        fees_keeta = next(app for app in fees_only['apps'] if app['key'] == 'keeta')
        self.assertEqual(fees_keeta['fees']['amount'], '150.00')
        self.assertEqual(fees_only['totals']['fees']['amount'], '175.00')
        self.assertEqual(fees_keeta['sales']['amount'], '0.00')
        self.assertEqual(fees_keeta['received']['amount'], '0.00')
        self.assertTrue(any(flag['code'] == 'unallocated_fees' for flag in fees_only['flags']))

        sales_only = self.dashboard.with_context(
            _baseer_pl_inclusive=True, _baseer_pl_alloc_direct=True,
        )._with_payment_alloc_cache()._delivery_apps_analysis(
            company, journal_ids, period, Decimal('0'), metrics=('sales',),
        )
        self.assertFalse(any(flag['code'] == 'unallocated_fees' for flag in sales_only['flags']))

    def test_pos_cutover_dates_split_refund_and_drill(self):
        self.company.baseer_delivery_pos_cutover_date = '2048-05-15'
        app_method = self.env['pos.payment.method'].search([
            ('company_id', '=', self.company.id), ('name', '=', 'كيتا'),
        ], limit=1)
        cash_method = self.env['pos.payment.method'].create({'name': 'Cash test', 'company_id': self.company.id})
        mapped_method = self.env['pos.payment.method'].create({'name': 'Mapped test', 'company_id': self.company.id})
        self.env['pos.payment.method'].create({'name': 'HungerStation test', 'company_id': self.company.id})
        self.env['baseer.financial.delivery.mapping'].create([
            {
                'company_id': self.company.id,
                'source': 'pos_method', 'pos_payment_method_id': mapped_method.id,
                'app_key': key,
            }
            for key in ('keeta', 'hunger')
        ])
        config = self.env['pos.config'].create({
            'name': 'Delivery test POS', 'company_id': self.company.id, 'journal_id': self.sale_journal.id,
            'payment_method_ids': [Command.set((app_method | cash_method | mapped_method).ids)],
        })
        session = self.env['pos.session'].create({'config_id': config.id})

        def order(amount, invoice=None, method=None, state='paid'):
            record = self.env['pos.order'].create({
                'company_id': self.company.id, 'session_id': session.id,
                'date_order': '2048-05-31 21:30:00', 'state': state,
                'amount_tax': 0, 'amount_total': amount, 'amount_paid': amount, 'amount_return': 0,
            })
            self.env['pos.payment'].create({
                'pos_order_id': record.id, 'payment_method_id': (method or app_method).id,
                'amount': amount, 'payment_date': '2048-05-31 21:30:00',
            })
            if invoice:
                record.account_move = invoice
            return record

        late = order(100)
        refund = order(-20)
        split = order(30)
        self.env['pos.payment'].create({
            'pos_order_id': split.id, 'payment_method_id': cash_method.id,
            'amount': 70, 'payment_date': '2048-05-31 21:30:00',
        })
        invoice = self.env['account.move'].with_company(self.company).create({
            'move_type': 'out_invoice', 'partner_id': self.partner.id, 'journal_id': self.sale_journal.id,
            'invoice_date': '2048-05-31', 'date': '2048-05-31',
            'invoice_line_ids': [Command.create({'name': 'Sale', 'quantity': 1, 'price_unit': 40,
                                               'account_id': self.income.id, 'tax_ids': [Command.clear()]})],
        })
        invoice.action_post()
        order(40, invoice=invoice)
        order(999, state='draft')
        mapped = order(10, method=mapped_method)
        self._entry('2048-05-10', [
            {'name': 'App', 'account_id': self.receivable.id, 'debit': 50},
            {'name': 'Sale', 'account_id': self.income.id, 'credit': 50},
        ])
        self._entry('2048-05-20', [
            {'name': 'App', 'account_id': self.receivable.id, 'debit': 90},
            {'name': 'Sale', 'account_id': self.income.id, 'credit': 90},
        ])
        june = dict(self.filters, date_from='2048-06-01', date_to='2048-06-30')
        spanning_cutover = dict(self.filters, date_from='2048-05-10', date_to='2048-06-01')

        def sales(filters, key='keeta'):
            analysis = self.dashboard.get_dashboard_report(filters)['dashboard']['delivery_apps']
            return next(app for app in analysis['apps'] if app['key'] == key)['sales']['amount']

        self.assertEqual(sales(self.filters), '90.00')
        self.assertEqual(sales(june), '120.00')
        self.assertEqual(sales(june, 'hunger'), '10.00')
        self.assertEqual(sales(spanning_cutover), '210.00')
        self.assertEqual(sales(dict(self.filters, journal_ids=[self.sale_journal.id])), '40.00')
        self.assertEqual(sales(dict(june, journal_ids=[self.sale_journal.id])), '0.00')
        selector = {'kind': 'delivery_app_sales', 'app_key': 'keeta', 'period_key': 'current'}
        may_drill = self.env['baseer.report.drill'].get_drilldown('profit_loss', self.filters, selector)
        self.assertEqual(may_drill['value'], '90.00')
        self.assertIn(invoice.id, {row['key'] for row in may_drill['rows']})
        june_drill = self.env['baseer.report.drill'].get_drilldown('profit_loss', june, selector)
        self.assertEqual(june_drill['value'], sales(june))
        self.assertEqual(sum(Decimal(row['cells']['amount'].replace(',', '')) for row in june_drill['rows']),
                         Decimal(june_drill['value'].replace(',', '')))
        self.assertTrue({'pos_%s' % rec.id for rec in (late | refund | split | mapped)} <=
                        {row['key'] for row in june_drill['rows']})
        self.assertTrue(all('source' not in row for row in june_drill['rows']))
        self.company.baseer_delivery_pos_cutover_date = False
        self.assertEqual(sales(self.filters), '180.00')
        self.assertEqual(sales(june), '0.00')

    def test_configured_commission_account_is_discovered(self):
        account = self.env['account.account'].with_company(self.company).create({
            'code': '958897', 'name': 'Configured delivery fee', 'account_type': 'expense',
            'company_ids': [Command.set(self.company.ids)],
        })
        apps, _ = self.dashboard._discover_delivery_apps(self.company)
        keeta = next(app for app in apps if app['key'] == 'keeta')
        self.assertNotIn(account, keeta['fee_accounts'])

        self.company.baseer_delivery_commission_account_ids = [Command.set(account.ids)]
        apps, _ = self.dashboard._discover_delivery_apps(self.company)
        keeta = next(app for app in apps if app['key'] == 'keeta')
        self.assertIn(account, keeta['fee_accounts'])
        self.assertIn(self.fees, keeta['fee_accounts'])

    def test_wallet_mapping_has_no_mismatch_and_flags_are_arabic(self):
        wallet = self.env['account.account'].with_company(self.company).create({
            'code': '958899', 'name': 'محفظة كيتا', 'account_type': 'asset_cash',
            'company_ids': [Command.set(self.company.ids)],
        })
        _, before = self.dashboard._discover_delivery_apps(self.company)
        self.env['baseer.financial.delivery.mapping'].create({
            'company_id': self.company.id,
            'source': 'account', 'account_id': wallet.id,
            'app_key': 'keeta',
        })
        _, after_wallet = self.dashboard._discover_delivery_apps(self.company)
        mismatch_count = sum(flag['code'] == 'dashboard2_account_mismatch' for flag in before)
        self.assertEqual(sum(flag['code'] == 'dashboard2_account_mismatch' for flag in after_wallet),
                         mismatch_count)

        self.env['baseer.financial.delivery.mapping'].create({
            'company_id': self.company.id,
            'source': 'account', 'account_id': self.balance.id,
            'app_key': 'keeta',
        })
        for lang in ('en_US', 'ar_001'):
            dashboard = self.dashboard.with_context(lang=lang)
            _, after = dashboard._discover_delivery_apps(self.company)
            self.assertEqual(sum(flag['code'] == 'dashboard2_account_mismatch' for flag in after),
                             mismatch_count + 1)
            self.assertFalse(any(re.search(r'[A-Za-z]{3,}', flag['message']) for flag in after))
