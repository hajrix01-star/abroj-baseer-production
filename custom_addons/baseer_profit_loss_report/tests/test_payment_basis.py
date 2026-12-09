"""Tests for default payment-basis P&L recognition, unpaid reference rows, and drill-down."""

from decimal import Decimal
from unittest.mock import patch

from lxml import html as lxml_html

from odoo import Command
from odoo.exceptions import AccessError, ValidationError
from odoo.fields import Domain
from odoo.tests.common import TransactionCase, tagged

from ..models.profit_loss import (
    RECOGNITION_BASIS_PARAM, SECTION_KEYS,
    UNPAID_CUSTOMER_KEY, UNPAID_VENDOR_KEY,
)


@tagged('post_install', '-at_install')
class TestPaymentBasisProfitLoss(TransactionCase):

    def setUp(self):
        super().setUp()
        self.env['res.lang']._activate_lang('ar_001')
        self.company = self.env.company
        self.report = self.env['baseer.profit.loss.report']
        self.drill = self.env['baseer.report.drill']
        Account = self.env['account.account'].with_company(self.company)
        self.accounts = {}
        for idx, kind in enumerate(SECTION_KEYS, 1):
            self.accounts[kind] = Account.create({
                'code': f'9849{idx:02d}',
                'name': f'PayBasis {kind}',
                'account_type': kind,
                'company_ids': [Command.set(self.company.ids)],
            })
        self.cash = Account.create({
            'code': '984990', 'name': 'PayBasis Cash',
            'account_type': 'asset_cash',
            'company_ids': [Command.set(self.company.ids)],
        })
        self.receivable = Account.create({
            'code': '984991', 'name': 'PayBasis Receivable',
            'account_type': 'asset_receivable', 'reconcile': True,
            'company_ids': [Command.set(self.company.ids)],
        })
        self.payable = Account.create({
            'code': '984992', 'name': 'PayBasis Payable',
            'account_type': 'liability_payable', 'reconcile': True,
            'company_ids': [Command.set(self.company.ids)],
        })
        self.vat_out = Account.create({
            'code': '984993', 'name': 'PayBasis Output VAT',
            'account_type': 'liability_current',
            'company_ids': [Command.set(self.company.ids)],
        })
        self.vat_in = Account.create({
            'code': '984994', 'name': 'PayBasis Input VAT',
            'account_type': 'asset_current',
            'company_ids': [Command.set(self.company.ids)],
        })
        self.accrual_offset = Account.create({
            'code': '984995', 'name': 'PayBasis Accum Depr',
            'account_type': 'asset_fixed',
            'company_ids': [Command.set(self.company.ids)],
        })
        self.partner = self.env['res.partner'].with_company(self.company).create({
            'name': 'PayBasis Partner',
            'property_account_receivable_id': self.receivable.id,
            'property_account_payable_id': self.payable.id,
        })
        Journal = self.env['account.journal'].with_company(self.company)
        self.general_journal = Journal.create({
            'name': 'PayBasis General', 'code': 'PBG',
            'type': 'general', 'company_id': self.company.id,
        })
        self.sale_journal = Journal.create({
            'name': 'PayBasis Sale', 'code': 'PBS',
            'type': 'sale', 'company_id': self.company.id,
        })
        self.purchase_journal = Journal.create({
            'name': 'PayBasis Purchase', 'code': 'PBP',
            'type': 'purchase', 'company_id': self.company.id,
        })
        self.bank_journal = Journal.create({
            'name': 'PayBasis Bank', 'code': 'PBB',
            'type': 'bank', 'company_id': self.company.id,
            'default_account_id': self.cash.id,
        })
        Tax = self.env['account.tax'].with_company(self.company)
        self.sale_tax = Tax.create({
            'name': 'PayBasis Sale 15%', 'amount': 15,
            'amount_type': 'percent', 'type_tax_use': 'sale',
            'company_id': self.company.id,
        })
        for lines in (self.sale_tax.invoice_repartition_line_ids, self.sale_tax.refund_repartition_line_ids):
            lines.filtered(lambda l: l.repartition_type == 'tax').write({'account_id': self.vat_out.id})
        self.purchase_tax = Tax.create({
            'name': 'PayBasis Purchase 15%', 'amount': 15,
            'amount_type': 'percent', 'type_tax_use': 'purchase',
            'company_id': self.company.id,
        })
        for lines in (self.purchase_tax.invoice_repartition_line_ids, self.purchase_tax.refund_repartition_line_ids):
            lines.filtered(lambda l: l.repartition_type == 'tax').write({'account_id': self.vat_in.id})

    def _filters(self, date_from, date_to, **extra):
        return {
            'company_id': self.company.id,
            'date_from': date_from,
            'date_to': date_to,
            'journal_ids': [],
            **extra,
        }

    def _bill(self, price, day, move_type='in_invoice', account=None, analytic=None, taxed=True, partner=None):
        line_vals = {
            'name': 'Vendor bill line',
            'quantity': 1,
            'price_unit': price,
            'account_id': (account or self.accounts['expense_direct_cost']).id,
            'tax_ids': [Command.set(self.purchase_tax.ids if taxed else [])],
        }
        if analytic is not None:
            line_vals['analytic_distribution'] = analytic
        move = self.env['account.move'].with_company(self.company).create({
            'move_type': move_type,
            'partner_id': (partner or self.partner).id,
            'journal_id': self.purchase_journal.id,
            'invoice_date': day,
            'date': day,
            'invoice_line_ids': [Command.create(line_vals)],
        })
        move.action_post()
        return move

    def _invoice(self, price, day, move_type='out_invoice', account=None, taxed=True):
        move = self.env['account.move'].with_company(self.company).create({
            'move_type': move_type,
            'partner_id': self.partner.id,
            'journal_id': self.sale_journal.id,
            'invoice_date': day,
            'date': day,
            'invoice_line_ids': [Command.create({
                'name': 'Customer invoice line',
                'quantity': 1,
                'price_unit': price,
                'account_id': (account or self.accounts['income']).id,
                'tax_ids': [Command.set(self.sale_tax.ids if taxed else [])],
            })],
        })
        move.action_post()
        return move

    def _pay_move(self, move, amount, day):
        is_vendor = move.move_type in ('in_invoice', 'in_refund')
        payment_type = 'outbound' if move.move_type in ('in_invoice', 'out_refund') else 'inbound'
        partner_type = 'supplier' if is_vendor else 'customer'
        method_lines = (
            self.bank_journal.outbound_payment_method_line_ids
            if payment_type == 'outbound'
            else self.bank_journal.inbound_payment_method_line_ids
        )
        method_line = method_lines.filtered(
            lambda line: line.payment_method_id.code == 'manual',
        )[:1] or method_lines[:1]
        if method_line:
            method_line.payment_account_id = self.cash
        payment = self.env['account.payment'].with_company(self.company).create({
            'date': day,
            'amount': float(amount),
            'payment_type': payment_type,
            'partner_type': partner_type,
            'partner_id': self.partner.id,
            'journal_id': self.bank_journal.id,
            'company_id': self.company.id,
            'currency_id': self.company.currency_id.id,
            'payment_method_line_id': method_line.id,
        })
        payment.action_post()
        account_type = 'liability_payable' if is_vendor else 'asset_receivable'
        move_line = move.line_ids.filtered(lambda l: l.account_id.account_type == account_type)
        pay_line = payment.move_id.line_ids.filtered(lambda l: l.account_id.account_type == account_type)
        (move_line | pay_line).reconcile()
        return payment

    def _row_map(self, report):
        return {row['key']: row for row in report['rows']}

    def test_default_context_config_param_and_validation(self):
        ctx = self.report.get_context(self.company.id)
        self.assertEqual(ctx['default_filters']['recognition_basis'], 'payment')
        ICP = self.env['ir.config_parameter'].sudo()
        ICP.set_param(RECOGNITION_BASIS_PARAM, 'accrual')
        self.assertEqual(self.report.get_context(self.company.id)['default_filters']['recognition_basis'], 'accrual')
        ICP.set_param(RECOGNITION_BASIS_PARAM, 'payment')
        self.assertEqual(self.report.get_context(self.company.id)['default_filters']['recognition_basis'], 'payment')
        ICP.set_param(RECOGNITION_BASIS_PARAM, 'invalid_value')
        self.assertEqual(self.report.get_context(self.company.id)['default_filters']['recognition_basis'], 'payment')
        with self.assertRaises(ValidationError):
            self.report.get_report(self._filters('1998-10-01', '1998-10-31', recognition_basis='cash'))
        with self.assertRaises(ValidationError):
            self.report.get_report(self._filters('1998-10-01', '1998-10-31', recognition_basis=None))
        with self.assertRaises(ValidationError):
            self.drill.get_drilldown(
                'profit_loss',
                self._filters('1998-10-01', '1998-10-31', recognition_basis='bad'),
                {'kind': 'row', 'row_key': 'income', 'period_key': 'current'},
            )

    def test_october_bill_paid_in_november_appears_in_november_only_with_recon_zero(self):
        bill = self._bill(100, '1998-10-10')
        self._pay_move(bill, 115, '1998-11-12')

        oct_filters = self._filters('1998-10-01', '1998-10-31')
        nov_filters = self._filters('1998-11-01', '1998-11-30', recognition_basis='payment')

        oct_report = self.report.get_report(oct_filters)
        self.assertEqual(oct_report['recognition_basis'], 'payment')
        oct_rows = self._row_map(oct_report)
        self.assertEqual(oct_rows['cost_of_sales']['amounts']['current']['amount'], '0.00')
        self.assertEqual(oct_rows['net_income']['amounts']['current']['amount'], '0.00')
        self.assertTrue(oct_report['reconciliation']['ok'])
        self.assertEqual(oct_report['reconciliation']['periods'][0]['difference'], '0.00')
        # Payment in Nov must NOT reduce the Oct 31 unpaid vendor residual
        self.assertEqual(oct_rows[UNPAID_VENDOR_KEY]['amounts']['current']['amount'], '115.00')
        self.assertEqual(oct_rows[UNPAID_VENDOR_KEY]['kind'], 'reference')

        nov_report = self.report.get_report(nov_filters)
        nov_rows = self._row_map(nov_report)
        self.assertEqual(nov_rows['cost_of_sales']['amounts']['current']['amount'], '115.00')
        self.assertEqual(nov_rows['net_income']['amounts']['current']['amount'], '-115.00')
        self.assertTrue(nov_report['reconciliation']['ok'])
        self.assertEqual(nov_report['reconciliation']['periods'][0]['difference'], '0.00')
        self.assertEqual(nov_rows[UNPAID_VENDOR_KEY]['amounts']['current']['amount'], '0.00')

        # get_accounts, get_lines, export, and PDF match payment basis
        self.assertEqual(
            self.report.get_accounts(oct_filters, 'expense_direct_cost')['total_amount'], '0.00',
        )
        self.assertEqual(
            self.report.get_accounts(nov_filters, 'expense_direct_cost')['total_amount'], '115.00',
        )
        nov_lines = self.report.get_lines(nov_filters, self.accounts['expense_direct_cost'].id)
        self.assertEqual(nov_lines['total_count'], 1)
        self.assertEqual(nov_lines['total_amount'], '115.00')
        self.assertEqual(nov_lines['lines'][0]['move_id'], bill.id)
        self.assertEqual(nov_lines['lines'][0]['amount'], '115.00')

        export_doc = self.report._get_export_document(nov_filters)
        self.assertEqual(
            [row['cells']['label'] for row in export_doc['rows'] if row['indent'] == 0][-2:],
            ['Net Income', 'Unpaid vendor bills (for reference — not included in the result)'],
        )
        html, _out = self.env['ir.actions.report']._render_qweb_html(
            'baseer_profit_loss_report.profit_loss_pdf_portrait', docids=[],
            data={'filters': nov_filters},
        )
        doc_html = lxml_html.fromstring(html)
        ref_rows = doc_html.xpath("//tr[contains(@class, 'reference')]")
        self.assertEqual(len(ref_rows), 1)
        self.assertIn(b'115.00', html)

    def test_partial_payments_split_base_and_tax_across_months(self):
        bill = self._bill(100, '1998-10-05', account=self.accounts['expense'])
        self._pay_move(bill, 57.50, '1998-11-10')
        self._pay_move(bill, 57.50, '1998-12-15')

        for month_start, month_end, expected_exp, expected_unpaid in (
            ('1998-10-01', '1998-10-31', '0.00', '115.00'),
            ('1998-11-01', '1998-11-30', '57.50', '57.50'),
            ('1998-12-01', '1998-12-31', '57.50', '0.00'),
        ):
            filters = self._filters(month_start, month_end)
            report = self.report.get_report(filters)
            rows = self._row_map(report)
            self.assertEqual(rows['expense']['amounts']['current']['amount'], expected_exp)
            self.assertEqual(rows[UNPAID_VENDOR_KEY]['amounts']['current']['amount'], expected_unpaid)
            self.assertTrue(report['reconciliation']['ok'])
            self.assertEqual(report['reconciliation']['periods'][0]['difference'], '0.00')

        # Tax-exclusive get_accounts/get_lines get exact 50% base (50.00)
        nov_excl = self._filters('1998-11-01', '1998-11-30', tax_inclusive=False)
        self.assertEqual(self.report.get_accounts(nov_excl, 'expense')['total_amount'], '50.00')
        self.assertEqual(
            self.report.get_lines(nov_excl, self.accounts['expense'].id)['total_amount'], '50.00',
        )

    def test_derived_allocations_match_filtered_search(self):
        from datetime import date
        from odoo.fields import Domain
        expense_bill = self._bill(100, '1998-10-05', account=self.accounts['expense'])
        self._pay_move(expense_bill, 57.50, '1998-11-10')
        self._pay_move(expense_bill, 57.50, '1998-12-15')
        self._bill(40, '1998-11-12', account=self.accounts['expense'])
        company = self.env.company
        engine = self.report.with_context(_baseer_pl_inclusive=True)._with_payment_alloc_cache()
        start, end = date(1998, 11, 1), date(1998, 11, 30)
        for extra in (
            Domain('account_id', '=', self.accounts['expense'].id),
            Domain('account_id.account_type', 'in', ['expense']),
            Domain('account_id.account_type', 'in', ['income']),
            Domain('id', '=', 0),
        ):
            direct = self.report._collect_payment_allocations(
                company, start, end, [], extra_domain=extra,
            )
            derived = engine._collect_payment_allocations(
                company, start, end, [], extra_domain=extra, derive=True,
            )
            self.assertEqual(direct['lines'].ids, derived['lines'].ids)
            self.assertEqual(direct['ratio_by_line_id'], derived['ratio_by_line_id'])
            self.assertEqual(direct['ratio_by_move_id'], derived['ratio_by_move_id'])
            self.assertEqual(
                [(line.id, ratio) for line, ratio in direct['line_ratios']],
                [(line.id, ratio) for line, ratio in derived['line_ratios']],
            )

    def test_unpaid_bill_customer_invoice_reference_rows_and_drills(self):
        bill = self._bill(200, '1998-10-08', account=self.accounts['expense'])  # 230.00
        refund = self._bill(20, '1998-10-12', move_type='in_refund', account=self.accounts['expense'])  # -23.00
        inv = self._invoice(100, '1998-10-15')  # 115.00

        oct_filters = self._filters('1998-10-01', '1998-10-31')
        oct_report = self.report.with_context(lang='ar_001').get_report(oct_filters)
        keys = [row['key'] for row in oct_report['rows']]
        net_idx = keys.index('net_income')
        self.assertEqual(keys[net_idx + 1:], [UNPAID_VENDOR_KEY, UNPAID_CUSTOMER_KEY])

        rows = self._row_map(oct_report)
        # Unpaid docs excluded from totals, cards, waterfall, and recon
        self.assertEqual(rows['income']['amounts']['current']['amount'], '0.00')
        self.assertEqual(rows['expense']['amounts']['current']['amount'], '0.00')
        self.assertEqual(rows['net_income']['amounts']['current']['amount'], '0.00')
        self.assertTrue(oct_report['reconciliation']['ok'])
        self.assertEqual(oct_report['reconciliation']['periods'][0]['difference'], '0.00')

        self.assertEqual(
            rows[UNPAID_VENDOR_KEY]['label'],
            'فواتير موردين غير مسددة (للعلم — غير داخل في الحساب)',
        )
        self.assertEqual(rows[UNPAID_VENDOR_KEY]['amounts']['current']['amount'], '207.00')
        self.assertEqual(
            rows[UNPAID_CUSTOMER_KEY]['label'],
            'فواتير عملاء غير محصّلة (للعلم — غير داخل في الحساب)',
        )
        self.assertEqual(rows[UNPAID_CUSTOMER_KEY]['amounts']['current']['amount'], '115.00')

        # Journal filter does not restrict company-wide reference totals
        journal_filtered = self._filters(
            '1998-10-01', '1998-10-31', journal_ids=[self.general_journal.id],
        )
        jf_rows = self._row_map(self.report.get_report(journal_filtered))
        self.assertEqual(jf_rows[UNPAID_VENDOR_KEY]['amounts']['current']['amount'], '207.00')
        self.assertEqual(jf_rows[UNPAID_CUSTOMER_KEY]['amounts']['current']['amount'], '115.00')

        # Reference rows must NOT work with kind='row'
        for ref_key in (UNPAID_VENDOR_KEY, UNPAID_CUSTOMER_KEY):
            with self.assertRaises(ValidationError):
                self.drill.get_drilldown(
                    'profit_loss', oct_filters,
                    {'kind': 'row', 'row_key': ref_key, 'period_key': 'current'},
                )

        # Drilling reference rows lists unpaid documents and opens the bill/invoice
        vendor_drill = self.drill.get_drilldown(
            'profit_loss', oct_filters,
            {'kind': UNPAID_VENDOR_KEY, 'period_key': 'current'},
        )
        self.assertEqual(vendor_drill['value'], '207.00')
        self.assertEqual({r['key'] for r in vendor_drill['rows']}, {bill.id, refund.id})
        bill_row = next(r for r in vendor_drill['rows'] if r['key'] == bill.id)
        action = self.drill.open_source('profit_loss', oct_filters, bill_row['source'])
        self.assertEqual((action['res_model'], action['res_id']), ('account.move', bill.id))

        cust_drill = self.drill.get_drilldown(
            'profit_loss', oct_filters,
            {'kind': UNPAID_CUSTOMER_KEY, 'period_key': 'current'},
        )
        self.assertEqual(cust_drill['value'], '115.00')
        self.assertEqual([r['key'] for r in cust_drill['rows']], [inv.id])
        inv_action = self.drill.open_source('profit_loss', oct_filters, cust_drill['rows'][0]['source'])
        self.assertEqual((inv_action['res_model'], inv_action['res_id']), ('account.move', inv.id))

        # Pay the customer invoice in November: customer reference row disappears in Nov
        self._pay_move(inv, 115, '1998-11-05')
        nov_report = self.report.get_report(self._filters('1998-11-01', '1998-11-30'))
        nov_keys = [row['key'] for row in nov_report['rows']]
        self.assertIn(UNPAID_VENDOR_KEY, nov_keys)
        self.assertNotIn(UNPAID_CUSTOMER_KEY, nov_keys)
        self.assertEqual(self._row_map(nov_report)['income']['amounts']['current']['amount'], '115.00')
        # Earlier October period STILL sees the customer invoice as unpaid as of Oct 31
        oct_again = self.report.get_report(oct_filters)
        self.assertIn(UNPAID_CUSTOMER_KEY, [row['key'] for row in oct_again['rows']])
        self.assertEqual(
            self._row_map(oct_again)[UNPAID_CUSTOMER_KEY]['amounts']['current']['amount'], '115.00',
        )

    def test_unpaid_bill_ignores_unreadable_partner_name(self):
        visible_bill = self._bill(200, '1998-10-08')
        foreign_partner = self.env['res.partner'].with_company(self.company).create({
            'name': 'Restricted unpaid bill contact',
            'property_account_payable_id': self.payable.id,
        })
        restricted_bill = self._bill(100, '1998-10-12', partner=foreign_partner)
        # Existing bills can reference contacts that later become company-private.
        foreign_partner.company_id = self.env['res.company'].create({'name': 'Foreign bill contacts'})
        reader = self.env['res.users'].create({
            'name': 'Unpaid bill reader',
            'login': 'pl_unpaid_bill_reader',
            'group_ids': [Command.set([
                self.env.ref('base.group_user').id,
                self.env.ref('account.group_account_readonly').id,
            ])],
            'company_id': self.company.id,
            'company_ids': [Command.set(self.company.ids)],
        })
        context = {'allowed_company_ids': self.company.ids, 'lang': 'en_US'}
        report = self.report.with_user(reader).with_context(**context)
        drill = self.drill.with_user(reader).with_context(**context)
        self.assertFalse(foreign_partner.with_env(report.env).has_access('read'))
        self.assertTrue(restricted_bill.with_env(report.env).has_access('read'))

        filters = self._filters('1998-10-01', '1998-10-31', recognition_basis='payment')
        payload = report.get_report(filters)
        self.assertTrue(payload['reconciliation']['ok'])
        rows = self._row_map(payload)
        self.assertEqual(rows[UNPAID_VENDOR_KEY]['amounts']['current']['amount'], '345.00')
        self.assertEqual(rows['net_income']['amounts']['current']['amount'], '0.00')

        detail = drill.get_drilldown(
            'profit_loss', filters, {'kind': UNPAID_VENDOR_KEY, 'period_key': 'current'},
        )
        details = {row['key']: row for row in detail['rows']}
        self.assertEqual(detail['value'], '345.00')
        self.assertEqual(set(details), {visible_bill.id, restricted_bill.id})
        self.assertEqual(details[visible_bill.id]['cells']['partner'], self.partner.display_name)
        restricted = details[restricted_bill.id]
        self.assertEqual(restricted['cells']['partner'], '')
        self.assertEqual(restricted['cells']['amount'], '115.00')
        action = drill.open_source('profit_loss', filters, restricted['source'])
        self.assertEqual((action['res_model'], action['res_id']), ('account.move', restricted_bill.id))

        export = report._get_export_document(filters)
        entry = next(row for row in export['rows'] if row['cells']['label'] == rows[UNPAID_VENDOR_KEY]['label'])
        self.assertEqual(entry['cells']['current'], Decimal('345.00'))

    def test_cash_je_and_depreciation_count_on_accounting_date_without_payment(self):
        # Type A: direct cash expense JE (offset by asset_cash, no payable)
        cash_je = self.env['account.move'].with_company(self.company).create({
            'date': '1998-10-18',
            'journal_id': self.general_journal.id,
            'move_type': 'entry',
            'line_ids': [
                Command.create({'name': 'Cash expense', 'account_id': self.accounts['expense'].id, 'debit': 80}),
                Command.create({'name': 'Cash out', 'account_id': self.cash.id, 'credit': 80}),
            ],
        })
        cash_je._post(soft=False)
        # Type D: non-cash depreciation JE (no liquidity, no partner AR/AP)
        depr_je = self.env['account.move'].with_company(self.company).create({
            'date': '1998-10-20',
            'journal_id': self.general_journal.id,
            'move_type': 'entry',
            'line_ids': [
                Command.create({'name': 'Depr', 'account_id': self.accounts['expense_depreciation'].id, 'debit': 25}),
                Command.create({'name': 'Accum', 'account_id': self.accrual_offset.id, 'credit': 25}),
            ],
        })
        depr_je._post(soft=False)

        oct_report = self.report.get_report(self._filters('1998-10-01', '1998-10-31'))
        rows = self._row_map(oct_report)
        self.assertEqual(rows['expense']['amounts']['current']['amount'], '105.00')
        self.assertEqual(rows['net_income']['amounts']['current']['amount'], '-105.00')
        self.assertTrue(oct_report['reconciliation']['ok'])
        self.assertEqual(oct_report['reconciliation']['periods'][0]['difference'], '0.00')

    def test_accrual_filter_restores_accounting_date_and_hides_reference_rows(self):
        self._bill(100, '1998-10-10', account=self.accounts['expense'])
        self._invoice(200, '1998-10-12')

        accrual_filters = self._filters('1998-10-01', '1998-10-31', recognition_basis='accrual')
        report = self.report.get_report(accrual_filters)
        self.assertEqual(report['recognition_basis'], 'accrual')
        keys = [row['key'] for row in report['rows']]
        self.assertNotIn(UNPAID_VENDOR_KEY, keys)
        self.assertNotIn(UNPAID_CUSTOMER_KEY, keys)
        rows = self._row_map(report)
        self.assertEqual(rows['income']['amounts']['current']['amount'], '230.00')
        self.assertEqual(rows['expense']['amounts']['current']['amount'], '115.00')
        self.assertEqual(rows['net_income']['amounts']['current']['amount'], '115.00')
        self.assertTrue(report['reconciliation']['ok'])
        self.assertEqual(report['reconciliation']['periods'][0]['difference'], '0.00')

        with self.assertRaises(ValidationError):
            self.drill.get_drilldown(
                'profit_loss', accrual_filters,
                {'kind': UNPAID_VENDOR_KEY, 'period_key': 'current'},
            )

    def test_payment_basis_drill_includes_paid_october_bill_in_november_and_opens_bill(self):
        plan = self.env['account.analytic.plan'].create({'name': 'PayBasis Plan'})
        analytic = self.env['account.analytic.account'].with_company(self.company).create({
            'name': 'PayBasis Branch', 'plan_id': plan.id, 'company_id': self.company.id,
        })
        cos_bill = self._bill(100, '1998-10-05', account=self.accounts['expense_direct_cost'])
        exp_bill = self._bill(
            200, '1998-10-06', account=self.accounts['expense'],
            analytic={str(analytic.id): 100},
        )
        self._pay_move(cos_bill, 115, '1998-11-08')
        self._pay_move(exp_bill, 230, '1998-11-09')

        oct_filters = self._filters('1998-10-01', '1998-10-31')
        nov_filters = self._filters('1998-11-01', '1998-11-30')

        # October drill has no contributions from unpaid October bills
        oct_cos = self.drill.get_drilldown(
            'profit_loss', oct_filters,
            {'kind': 'row', 'row_key': 'cost_of_sales', 'period_key': 'current'},
        )
        self.assertEqual(oct_cos['value'], '0.00')
        self.assertEqual(oct_cos['rows'], [])

        # November cost_of_sales row -> account -> bill source opens cos_bill
        nov_cos = self.drill.get_drilldown(
            'profit_loss', nov_filters,
            {'kind': 'row', 'row_key': 'cost_of_sales', 'period_key': 'current'},
        )
        self.assertEqual(nov_cos['value'], '115.00')
        self.assertEqual(len(nov_cos['rows']), 1)
        nov_cos_acc = self.drill.get_drilldown(
            'profit_loss', nov_filters, nov_cos['rows'][0]['drill'],
        )
        self.assertEqual(nov_cos_acc['value'], '115.00')
        self.assertEqual(len(nov_cos_acc['rows']), 1)
        open_cos = self.drill.open_source('profit_loss', nov_filters, nov_cos_acc['rows'][0]['source'])
        self.assertEqual((open_cos['res_model'], open_cos['res_id']), ('account.move', cos_bill.id))

        # November expense analytic category drill includes paid October bill and opens exp_bill
        nov_cat = self.drill.get_drilldown(
            'profit_loss', nov_filters,
            {'kind': 'expense_category', 'category_key': f'plan:{plan.id}', 'period_key': 'current'},
        )
        self.assertEqual(nov_cat['value'], '230.00')
        self.assertEqual(len(nov_cat['rows']), 1)
        open_exp = self.drill.open_source('profit_loss', nov_filters, nov_cat['rows'][0]['source'])
        self.assertEqual((open_exp['res_model'], open_exp['res_id']), ('account.move', exp_bill.id))


    def test_payroll_distribution_uses_accounting_date_and_is_not_a_vendor_bill(self):
        payroll_journal = self.env['account.journal'].with_company(self.company).create({
            'name': 'Payroll | الرواتب',
            'code': 'BPY',
            'type': 'general',
            'company_id': self.company.id,
        })
        deduction = self.env['account.account'].with_company(self.company).create({
            'code': '984996',
            'name': 'PayBasis Salary Deductions',
            'account_type': 'expense',
            'company_ids': [Command.set(self.company.ids)],
        })
        # Unpaid payroll: expense 1,000, deduction credit 50, payable 950.
        self.env['account.move'].with_company(self.company).create({
            'date': '1998-11-30',
            'journal_id': payroll_journal.id,
            'move_type': 'entry',
            'ref': 'BPAY test November payroll',
            'line_ids': [
                Command.create({
                    'name': 'Salary',
                    'account_id': self.accounts['expense'].id,
                    'debit': 1000, 'credit': 0,
                }),
                Command.create({
                    'name': 'Deduction',
                    'account_id': deduction.id,
                    'debit': 0, 'credit': 50,
                }),
                Command.create({
                    'name': 'Salary payable',
                    'account_id': self.payable.id,
                    'debit': 0, 'credit': 950,
                    'partner_id': self.partner.id,
                }),
            ],
        }).action_post()

        nov_filters = self._filters('1998-11-01', '1998-11-30', recognition_basis='payment')
        with patch.object(type(self.report), '_payroll_journal_id', return_value=payroll_journal.id):
            nov = self.report.get_report(nov_filters)
            rows = self._row_map(nov)
            self.assertEqual(nov['recognition_basis'], 'payment')
            self.assertEqual(rows['expense']['amounts']['current']['amount'], '950.00')
            self.assertTrue(nov['reconciliation']['ok'])
            self.assertEqual(nov['reconciliation']['periods'][0]['difference'], '0.00')
            self.assertEqual(rows['unpaid_vendor_bills']['amounts']['current']['amount'], '0.00')
            vendor_drill = self.drill.get_drilldown(
                'profit_loss', nov_filters,
                {'kind': UNPAID_VENDOR_KEY, 'period_key': 'current'},
            )
            self.assertEqual(vendor_drill['value'], '0.00')
            self.assertEqual(vendor_drill['rows'], [])

            # Accrual is unchanged: same 950 on the distribution date.
            accrual = self.report.get_report(self._filters(
                '1998-11-01', '1998-11-30', recognition_basis='accrual',
            ))
            self.assertEqual(
                self._row_map(accrual)['expense']['amounts']['current']['amount'], '950.00',
            )

            # Paying the payable in December must not count the salary again.
            payable_line = self.env['account.move.line'].search([
                ('account_id', '=', self.payable.id),
                ('credit', '=', 950),
                ('parent_state', '=', 'posted'),
            ], limit=1)
            method_line = (
                self.bank_journal.outbound_payment_method_line_ids.filtered(
                    lambda line: line.payment_method_id.code == 'manual',
                )[:1] or self.bank_journal.outbound_payment_method_line_ids[:1]
            )
            if method_line:
                method_line.payment_account_id = self.cash
            payment = self.env['account.payment'].with_company(self.company).create({
                'date': '1998-12-05',
                'amount': 950,
                'payment_type': 'outbound',
                'partner_type': 'supplier',
                'partner_id': self.partner.id,
                'journal_id': self.bank_journal.id,
                'company_id': self.company.id,
                'currency_id': self.company.currency_id.id,
                'payment_method_line_id': method_line.id,
            })
            payment.action_post()
            pay_line = payment.move_id.line_ids.filtered(
                lambda line: line.account_id.account_type == 'liability_payable',
            )
            (payable_line | pay_line).reconcile()

            dec = self.report.get_report(self._filters(
                '1998-12-01', '1998-12-31', recognition_basis='payment',
            ))
            self.assertEqual(self._row_map(dec)['expense']['amounts']['current']['amount'], '0.00')
            self.assertTrue(dec['reconciliation']['ok'])
            # November is unchanged after the later payment.
            nov_again = self.report.get_report(nov_filters)
            self.assertEqual(
                self._row_map(nov_again)['expense']['amounts']['current']['amount'], '950.00',
            )

    def test_payment_basis_inclusive_memo_matches_uncached_and_computes_once(self):
        # Multi-account taxed invoice triggers _native_invoice_tax_adjustments;
        # single-account bill exercises the direct tax path in the same request.
        inv = self.env['account.move'].with_company(self.company).create({
            'move_type': 'out_invoice',
            'partner_id': self.partner.id,
            'journal_id': self.sale_journal.id,
            'invoice_date': '1998-10-15',
            'date': '1998-10-15',
            'invoice_line_ids': [
                Command.create({
                    'name': 'Customer invoice line 1',
                    'quantity': 1,
                    'price_unit': 100,
                    'account_id': self.accounts['income'].id,
                    'tax_ids': [Command.set(self.sale_tax.ids)],
                }),
                Command.create({
                    'name': 'Customer invoice line 2',
                    'quantity': 1,
                    'price_unit': 200,
                    'account_id': self.accounts['income_other'].id,
                    'tax_ids': [Command.set(self.sale_tax.ids)],
                }),
            ],
        })
        inv.action_post()
        self._pay_move(inv, 345, '1998-11-10')
        bill = self._bill(50, '1998-10-20')
        self._pay_move(bill, 57.50, '1998-11-12')

        # Identical current & custom comparison periods force two
        # _inclusive_adjustments calls with the exact same visible line set
        # inside one get_report() request.
        filters = self._filters(
            '1998-11-01', '1998-11-30',
            recognition_basis='payment',
            comparison={
                'kind': 'custom',
                'date_from': '1998-11-01',
                'date_to': '1998-11-30',
            },
        )
        report_type = type(self.report)
        with (
            patch.object(
                report_type, '_inclusive_adjustments',
                autospec=True, wraps=report_type._inclusive_adjustments,
            ) as inclusive_spy,
            patch.object(
                report_type, '_native_invoice_tax_adjustments',
                autospec=True, wraps=report_type._native_invoice_tax_adjustments,
            ) as native_spy,
        ):
            cached_report = self.report.get_report(filters)
        self.assertEqual(inclusive_spy.call_count, 2)
        self.assertEqual(native_spy.call_count, 1)

        with (
            patch.object(
                report_type, '_with_payment_alloc_cache',
                lambda model: model.with_context(_baseer_pl_payment_alloc=None),
            ),
            patch.object(
                report_type, '_native_invoice_tax_adjustments',
                autospec=True, wraps=report_type._native_invoice_tax_adjustments,
            ) as uncached_native_spy,
        ):
            uncached_report = self.report.get_report(filters)
        self.assertEqual(uncached_native_spy.call_count, 2)

        self.assertEqual(cached_report['rows'], uncached_report['rows'])
        self.assertEqual(cached_report['sections'], uncached_report['sections'])
        self.assertEqual(cached_report['net_profit'], uncached_report['net_profit'])
        self.assertTrue(cached_report['reconciliation']['ok'])
        rows = self._row_map(cached_report)
        self.assertEqual(rows['income']['amounts']['current']['amount'], '115.00')
        self.assertEqual(rows['other_income']['amounts']['current']['amount'], '230.00')
        self.assertEqual(rows['cost_of_sales']['amounts']['current']['amount'], '57.50')
        self.assertEqual(rows['net_income']['amounts']['current']['amount'], '287.50')

        # Memo returns a shallow copy and is bypassed when evidence_out or
        # noorix_sources is requested.
        engine = self.report.with_context(_baseer_pl_inclusive=True)._with_payment_alloc_cache()
        inv_pnl_lines = inv.line_ids.filtered(lambda l: l.account_id.account_type in SECTION_KEYS)
        inv_domain = Domain('id', 'in', inv_pnl_lines.ids)
        with patch.object(
            report_type, '_native_invoice_tax_adjustments',
            autospec=True, wraps=report_type._native_invoice_tax_adjustments,
        ) as direct_spy:
            first = engine._inclusive_adjustments(inv_domain)
            second = engine._inclusive_adjustments(inv_domain)
            self.assertEqual(direct_spy.call_count, 1)
            self.assertEqual(first, second)
            self.assertIsNot(first, second)
            evidence = {}
            with_evidence = engine._inclusive_adjustments(inv_domain, evidence_out=evidence)
            self.assertEqual(direct_spy.call_count, 2)
            self.assertEqual(with_evidence, first)
            self.assertEqual(evidence['line_ids'], frozenset(inv_pnl_lines.ids))
            noorix_out = {}
            with_noorix = engine._inclusive_adjustments(inv_domain, noorix_sources=noorix_out)
            self.assertEqual(direct_spy.call_count, 3)
            self.assertEqual(with_noorix, first)

    def test_check_read_once_caches_per_request_and_propagates_errors(self):
        tax = self.sale_tax
        other_tax = self.purchase_tax
        tax_type = type(tax)
        engine = self.report._with_payment_alloc_cache()

        with patch.object(
            tax_type, 'check_access',
            autospec=True, wraps=tax_type.check_access,
        ) as check_spy:
            engine._check_read_once(tax)
            engine._check_read_once(tax)
            self.assertEqual(check_spy.call_count, 1)

            engine._check_read_once(other_tax)
            engine._check_read_once(other_tax)
            engine._check_read_once(tax)
            self.assertEqual(check_spy.call_count, 2)

            # A fresh request cache checks the record once again.
            fresh_engine = self.report._with_payment_alloc_cache()
            fresh_engine._check_read_once(tax)
            fresh_engine._check_read_once(tax)
            self.assertEqual(check_spy.call_count, 3)

            # Without a request cache, check_access runs on every call.
            self.report._check_read_once(tax)
            self.report._check_read_once(tax)
            self.assertEqual(check_spy.call_count, 5)

        # Failed checks must raise and must never be cached.
        failing_engine = self.report._with_payment_alloc_cache()
        with patch.object(
            tax_type, 'check_access',
            side_effect=AccessError('denied'),
        ) as fail_spy:
            with self.assertRaises(AccessError):
                failing_engine._check_read_once(tax)
            with self.assertRaises(AccessError):
                failing_engine._check_read_once(tax)
        self.assertEqual(fail_spy.call_count, 2)

    @staticmethod
    def _call_extra_domain(call):
        if 'extra_domain' in call.kwargs:
            return call.kwargs['extra_domain']
        return call.args[5] if len(call.args) > 5 else None

    def test_payment_row_drills_match_report_without_unfiltered_allocations(self):
        inv = self._invoice(200, '1998-10-10')
        cos_bill = self._bill(100, '1998-10-11', account=self.accounts['expense_direct_cost'])
        exp_bill = self._bill(50, '1998-10-12', account=self.accounts['expense'])
        self._pay_move(inv, 230, '1998-11-05')
        self._pay_move(cos_bill, 115, '1998-11-06')
        self._pay_move(exp_bill, 57.50, '1998-11-07')

        nov_filters = self._filters('1998-11-01', '1998-11-30', recognition_basis='payment')
        report_rows = self._row_map(self.report.get_report(nov_filters))
        report_type = type(self.report)
        for row_key in ('income', 'cost_of_sales', 'expense'):
            with patch.object(
                report_type, '_collect_payment_allocations',
                autospec=True, wraps=report_type._collect_payment_allocations,
            ) as alloc_spy:
                drilled = self.drill.get_drilldown(
                    'profit_loss', nov_filters,
                    {'kind': 'row', 'row_key': row_key, 'period_key': 'current'},
                )
            self.assertEqual(drilled['value'], report_rows[row_key]['amounts']['current']['amount'])
            self.assertGreater(alloc_spy.call_count, 0)
            for call in alloc_spy.call_args_list:
                self.assertIsNotNone(self._call_extra_domain(call))

    def test_analytic_line_drill_and_direct_flag_avoid_unfiltered_allocations(self):
        from datetime import date
        plan = self.env['account.analytic.plan'].create({'name': 'Direct Plan'})
        analytic = self.env['account.analytic.account'].with_company(self.company).create({
            'name': 'Direct Branch', 'plan_id': plan.id, 'company_id': self.company.id,
        })
        inv = self._invoice(300, '1998-10-05')
        exp_bill = self._bill(
            200, '1998-10-06', account=self.accounts['expense'],
            analytic={str(analytic.id): 100},
        )
        self._pay_move(inv, 345, '1998-11-05')
        self._pay_move(exp_bill, 115, '1998-11-09')

        nov_filters = self._filters('1998-11-01', '1998-11-30', recognition_basis='payment')
        report_type = type(self.report)
        with patch.object(
            report_type, '_collect_payment_allocations',
            autospec=True, wraps=report_type._collect_payment_allocations,
        ) as drill_spy:
            drilled = self.drill.get_drilldown(
                'profit_loss', nov_filters,
                {
                    'kind': 'expense_line',
                    'category_key': f'plan:{plan.id}',
                    'line_key': f'analytic:{analytic.id}',
                    'period_key': 'current',
                },
            )
        self.assertEqual(drilled['value'], '115.00')
        self.assertEqual(len(drilled['rows']), 1)
        self.assertGreater(drill_spy.call_count, 0)
        for call in drill_spy.call_args_list:
            self.assertIsNotNone(self._call_extra_domain(call))

        start, end = date(1998, 11, 1), date(1998, 11, 30)
        extra = Domain('account_id.account_type', 'in', ['expense', 'expense_depreciation'])
        direct_engine = self.report.with_context(
            _baseer_pl_inclusive=True, _baseer_pl_alloc_direct=True,
        )._with_payment_alloc_cache()
        derived_engine = self.report.with_context(
            _baseer_pl_inclusive=True,
        )._with_payment_alloc_cache()

        with patch.object(
            report_type, '_collect_payment_allocations',
            autospec=True, wraps=report_type._collect_payment_allocations,
        ) as direct_spy:
            direct_alloc = direct_engine._collect_payment_allocations(
                self.company, start, end, [], extra_domain=extra, derive=True,
            )
            direct_adj = direct_engine._shared_payment_adjustments(
                self.company, start, end, [], direct_alloc,
            )
        for call in direct_spy.call_args_list:
            self.assertIsNotNone(self._call_extra_domain(call))

        derived_alloc = derived_engine._collect_payment_allocations(
            self.company, start, end, [], extra_domain=extra, derive=True,
        )
        derived_adj = derived_engine._shared_payment_adjustments(
            self.company, start, end, [], derived_alloc,
        )
        self.assertEqual(direct_alloc['lines'].ids, derived_alloc['lines'].ids)
        self.assertEqual(direct_alloc['ratio_by_line_id'], derived_alloc['ratio_by_line_id'])
        self.assertEqual(direct_alloc['ratio_by_move_id'], derived_alloc['ratio_by_move_id'])
        self.assertEqual(
            [(line.id, ratio) for line, ratio in direct_alloc['line_ratios']],
            [(line.id, ratio) for line, ratio in derived_alloc['line_ratios']],
        )
        self.assertTrue(direct_adj)
        self.assertEqual(direct_adj, derived_adj)

    def test_cached_exact_allocation_returned_by_derive_without_full_pass(self):
        from datetime import date
        bill = self._bill(100, '1998-10-05', account=self.accounts['expense'])
        self._pay_move(bill, 115, '1998-11-10')

        start, end = date(1998, 11, 1), date(1998, 11, 30)
        extra = Domain('account_id.account_type', 'in', ['expense', 'expense_depreciation'])
        engine = self.report._with_payment_alloc_cache()
        cached = engine._collect_payment_allocations(
            self.company, start, end, [], extra_domain=extra,
        )
        report_type = type(self.report)
        with patch.object(
            report_type, '_collect_payment_allocations',
            autospec=True, wraps=report_type._collect_payment_allocations,
        ) as alloc_spy:
            reused = engine._collect_payment_allocations(
                self.company, start, end, [], extra_domain=extra, derive=True,
            )
        self.assertIs(reused, cached)
        self.assertEqual(alloc_spy.call_count, 1)
        for call in alloc_spy.call_args_list:
            self.assertIsNotNone(self._call_extra_domain(call))
