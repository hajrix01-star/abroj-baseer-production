"""Tests for VAT-inclusive P&L, dynamic analytic expense categories, shares, reconciliation, and export."""

from decimal import Decimal
from unittest.mock import patch

from odoo import Command
from odoo.exceptions import AccessError, ValidationError
from odoo.tests.common import TransactionCase, tagged

from ..models.profit_loss import SECTION_KEYS


@tagged('post_install', '-at_install')
class TestVatInclusiveAnalytic(TransactionCase):

    def setUp(self):
        super().setUp()
        self.env['res.lang']._activate_lang('ar_001')
        self.company = self.env.company
        self.report = self.env['baseer.profit.loss.report']
        self.filters = {
            'company_id': self.company.id,
            'date_from': '2047-05-01',
            'date_to': '2047-05-31',
            'journal_ids': [],
            'recognition_basis': 'accrual',
        }
        Account = self.env['account.account'].with_company(self.company)
        self.accounts = {}
        for idx, kind in enumerate(SECTION_KEYS, 1):
            self.accounts[kind] = Account.create({
                'code': f'9747{idx:02d}',
                'name': f'VAT Analytic {kind}',
                'account_type': kind,
                'company_ids': [Command.set(self.company.ids)],
            })
        self.balance = Account.create({
            'code': '974790',
            'name': 'VAT Analytic Balance',
            'account_type': 'asset_current',
            'company_ids': [Command.set(self.company.ids)],
        })
        self.receivable = Account.create({
            'code': '974791',
            'name': 'VAT Analytic Receivable',
            'account_type': 'asset_receivable',
            'reconcile': True,
            'company_ids': [Command.set(self.company.ids)],
        })
        self.payable = Account.create({
            'code': '974792',
            'name': 'VAT Analytic Payable',
            'account_type': 'liability_payable',
            'reconcile': True,
            'company_ids': [Command.set(self.company.ids)],
        })
        self.vat_out = Account.create({
            'code': '974793',
            'name': 'VAT Analytic Output VAT',
            'account_type': 'liability_current',
            'company_ids': [Command.set(self.company.ids)],
        })
        self.vat_in = Account.create({
            'code': '974794',
            'name': 'VAT Analytic Input VAT',
            'account_type': 'asset_current',
            'company_ids': [Command.set(self.company.ids)],
        })
        self.partner = self.env['res.partner'].with_company(self.company).create({
            'name': 'VAT Analytic Partner',
            'property_account_receivable_id': self.receivable.id,
            'property_account_payable_id': self.payable.id,
        })
        self.journal = self.env['account.journal'].with_company(self.company).create({
            'name': 'VAT Analytic General',
            'code': 'VAG',
            'type': 'general',
            'company_id': self.company.id,
        })
        self.sale_journal = self.env['account.journal'].with_company(self.company).create({
            'name': 'VAT Analytic Sale',
            'code': 'VAS',
            'type': 'sale',
            'company_id': self.company.id,
        })
        self.purchase_journal = self.env['account.journal'].with_company(self.company).create({
            'name': 'VAT Analytic Purchase',
            'code': 'VAP',
            'type': 'purchase',
            'company_id': self.company.id,
        })
        self.sale_tax = self.env['account.tax'].with_company(self.company).create({
            'name': 'VAT Analytic Sale 15%',
            'amount': 15,
            'amount_type': 'percent',
            'type_tax_use': 'sale',
            'company_id': self.company.id,
        })
        self.sale_tax.invoice_repartition_line_ids.filtered(
            lambda l: l.repartition_type == 'tax',
        ).write({'account_id': self.vat_out.id})
        self.purchase_tax = self.env['account.tax'].with_company(self.company).create({
            'name': 'VAT Analytic Purchase 15%',
            'amount': 15,
            'amount_type': 'percent',
            'type_tax_use': 'purchase',
            'company_id': self.company.id,
        })
        self.purchase_tax.invoice_repartition_line_ids.filtered(
            lambda l: l.repartition_type == 'tax',
        ).write({'account_id': self.vat_in.id})

    def _entry(self, kind, amount, day='2047-05-10', journal=None, account=None, analytic=None):
        account = account or self.accounts[kind]
        amount = Decimal(str(amount))
        if amount >= 0:
            debit, credit = (amount, Decimal('0')) if kind.startswith('expense') else (Decimal('0'), amount)
        else:
            debit, credit = (Decimal('0'), -amount) if kind.startswith('expense') else (-amount, Decimal('0'))
        pl_line = {
            'name': f'Entry {kind}',
            'account_id': account.id,
            'debit': float(debit),
            'credit': float(credit),
        }
        if analytic is not None:
            pl_line['analytic_distribution'] = analytic
        move = self.env['account.move'].with_company(self.company).create({
            'date': day,
            'journal_id': (journal or self.journal).id,
            'move_type': 'entry',
            'line_ids': [
                Command.create(pl_line),
                Command.create({
                    'name': 'Counterpart',
                    'account_id': self.balance.id,
                    'debit': float(credit),
                    'credit': float(debit),
                }),
            ],
        })
        move._post(soft=False)
        return move

    def _invoice(self, move_type, price, day='2047-05-10', account=None, analytic=None):
        is_sale = move_type == 'out_invoice'
        line_vals = {
            'name': 'Taxed line',
            'quantity': 1,
            'price_unit': price,
            'account_id': (account or self.accounts['income' if is_sale else 'expense']).id,
            'tax_ids': [Command.set((self.sale_tax if is_sale else self.purchase_tax).ids)],
        }
        if analytic is not None:
            line_vals['analytic_distribution'] = analytic
        move = self.env['account.move'].with_company(self.company).create({
            'move_type': move_type,
            'partner_id': self.partner.id,
            'journal_id': (self.sale_journal if is_sale else self.purchase_journal).id,
            'invoice_date': day,
            'invoice_line_ids': [Command.create(line_vals)],
        })
        move.action_post()
        return move

    def test_vat_inclusive_always_ignores_false_filter(self):
        self._invoice('out_invoice', 100, day='2047-05-10')
        self._invoice('in_invoice', 60, day='2047-05-12')

        default_report = self.report.get_report(self.filters)
        false_report = self.report.get_report({**self.filters, 'tax_inclusive': False})
        self.assertEqual(default_report, false_report)

        rows = {row['key']: row for row in default_report['rows']}
        self.assertEqual(rows['income']['amounts']['current']['amount'], '115.00')
        self.assertEqual(rows['expense']['amounts']['current']['amount'], '69.00')
        self.assertEqual(rows['net_income']['amounts']['current']['amount'], '46.00')

        cards = {card['key']: card for card in default_report['dashboard']['cards']}
        self.assertEqual(cards['income']['value']['amount'], '115.00')
        self.assertEqual(cards['expense']['value']['amount'], '69.00')
        self.assertEqual(cards['net_income']['value']['amount'], '46.00')

        acc_default = self.report.get_accounts(self.filters, 'income')
        self.assertEqual(acc_default['total_amount'], '115.00')
        lines_default = self.report.get_lines(self.filters, self.accounts['income'].id)
        self.assertEqual(lines_default['total_amount'], '115.00')

    def test_analytic_expense_categories_dynamic_hierarchy_splits_and_none(self):
        Plan = self.env['account.analytic.plan']
        Analytic = self.env['account.analytic.account'].with_company(self.company)
        root_plan = Plan.create({'name': 'Root Plan'})
        child_plan = Plan.create({'name': 'Child Plan', 'parent_id': root_plan.id})
        other_plan = Plan.create({'name': 'Other Root Plan'})
        self.assertLess(root_plan.id, other_plan.id)

        aa_root = Analytic.create({'name': 'Root Analytic', 'plan_id': root_plan.id, 'company_id': self.company.id})
        aa_child_a = Analytic.create({'name': 'Child Analytic A', 'plan_id': child_plan.id, 'company_id': self.company.id})
        aa_child_b = Analytic.create({'name': 'Child Analytic B', 'plan_id': child_plan.id, 'company_id': self.company.id})
        aa_other = Analytic.create({'name': 'Other Analytic', 'plan_id': other_plan.id, 'company_id': self.company.id})

        self._entry('income', '1000', day='2047-05-05')
        # 1) Single plan key {"a": 100} -> root_plan +100
        self._entry('expense', '100', day='2047-05-06', analytic={str(aa_root.id): 100})
        # 2) Comma-joined parent + child {"a,b": 100} -> deepest plan (child_plan) +150
        self._entry('expense', '150', day='2047-05-07', analytic={f'{aa_root.id},{aa_child_a.id}': 100})
        # 3) Comma-joined two root plans (tie depth) -> lowest plan id (root_plan) +50
        self._entry('expense', '50', day='2047-05-08', analytic={f'{aa_other.id},{aa_root.id}': 100})
        # 4) Multi-key split {"a": 60, "b": 40} -> child_a +60, child_b +40
        self._entry('expense', '100', day='2047-05-09', analytic={str(aa_child_a.id): 60, str(aa_child_b.id): 40})
        # 5) Partial distribution (< 100%) -> 20 to other_plan, 20 remainder to 'none'
        self._entry('expense', '40', day='2047-05-10', analytic={str(aa_other.id): 50})
        # 6) Null analytic distribution -> 'none' +30
        self._entry('expense', '30', day='2047-05-11', analytic=None)
        # 7) Empty dict analytic distribution on depreciation -> 'none' +30
        self._entry('expense_depreciation', '30', day='2047-05-12', analytic={})

        detail = self.report.with_context(lang='en_US').get_accounts(self.filters, 'expense')
        self.assertEqual(detail['total_amount'], '500.00')
        self.assertEqual(detail['total_shares']['current']['display'], '50.00%')
        self.assertEqual(detail['total_shares']['current']['ratio'], '0.5000')

        cats = detail['categories']
        self.assertEqual(
            [c['key'] for c in cats],
            [f'plan:{child_plan.id}', f'plan:{root_plan.id}', f'plan:{other_plan.id}', 'none'],
        )
        by_key = {c['key']: c for c in cats}
        self.assertEqual(by_key[f'plan:{child_plan.id}']['amounts']['current']['amount'], '250.00')
        self.assertEqual(by_key[f'plan:{child_plan.id}']['shares']['current']['display'], '25.00%')
        self.assertEqual(by_key[f'plan:{child_plan.id}']['line_count'], 2)
        self.assertEqual(
            [(l['key'], l['amounts']['current']['amount']) for l in by_key[f'plan:{child_plan.id}']['lines']],
            [(f'analytic:{aa_child_a.id}', '210.00'), (f'analytic:{aa_child_b.id}', '40.00')],
        )
        self.assertEqual(by_key[f'plan:{root_plan.id}']['amounts']['current']['amount'], '150.00')
        self.assertEqual(by_key[f'plan:{root_plan.id}']['shares']['current']['display'], '15.00%')
        self.assertEqual(by_key[f'plan:{other_plan.id}']['amounts']['current']['amount'], '20.00')
        self.assertEqual(by_key[f'plan:{other_plan.id}']['shares']['current']['display'], '2.00%')
        self.assertEqual(by_key['none']['name'], 'No analytic account')
        self.assertEqual(by_key['none']['amounts']['current']['amount'], '80.00')
        self.assertEqual(by_key['none']['shares']['current']['display'], '8.00%')
        none_lines = {l['key']: l for l in by_key['none']['lines']}
        self.assertEqual(none_lines[f"account:{self.accounts['expense'].id}"]['code'], self.accounts['expense'].code)
        self.assertEqual(none_lines[f"account:{self.accounts['expense'].id}"]['amounts']['current']['amount'], '50.00')
        self.assertEqual(
            none_lines[f"account:{self.accounts['expense_depreciation'].id}"]['amounts']['current']['amount'],
            '30.00',
        )
        cat_sum = sum((Decimal(c['amounts']['current']['amount'].replace(',', '')) for c in cats), Decimal('0'))
        self.assertEqual(cat_sum, Decimal('500.00'))

        # Arabic label for 'none'
        ar_cats = self.report.with_context(lang='ar_001').get_accounts(self.filters, 'expense')['categories']
        self.assertEqual(ar_cats[-1]['key'], 'none')
        self.assertEqual(ar_cats[-1]['name'], 'بدون حساب تحليلي')

        # Dashboard expense_breakdown matches current period, sorted desc with 'none' last
        report = self.report.get_report(self.filters)
        breakdown = report['dashboard']['expense_breakdown']
        self.assertEqual(
            [item['key'] for item in breakdown],
            [f'plan:{child_plan.id}', f'plan:{root_plan.id}', f'plan:{other_plan.id}', 'none'],
        )
        self.assertEqual(breakdown[0]['visual_width'], 100)
        self.assertEqual(breakdown[1]['visual_width'], 60)
        self.assertEqual(breakdown[-1]['visual_width'], 32)
        self.assertEqual(breakdown[0]['share']['display'], '25.00%')

        # Strict mismatch guard raises AccessError on get_accounts('expense')
        empty_grouped = {key: [] for key in SECTION_KEYS}
        with patch.object(type(self.report), '_section_rows', return_value=empty_grouped):
            with self.assertRaises(AccessError):
                self.report.get_accounts(self.filters, 'expense')

    def test_shares_across_rows_cards_waterfall_accounts_and_non_positive_revenue(self):
        self._entry('income', '200', day='2047-05-05')
        self._entry('expense_direct_cost', '50', day='2047-05-06')
        self._entry('expense', '40', day='2047-05-07')
        self._entry('income_other', '10', day='2047-05-08')

        report = self.report.get_report(self.filters)
        rows = {row['key']: row for row in report['rows']}
        self.assertEqual(rows['income']['shares']['current']['display'], '100.00%')
        self.assertEqual(rows['income']['shares']['current']['ratio'], '1.0000')
        self.assertEqual(rows['cost_of_sales']['shares']['current']['display'], '25.00%')
        self.assertEqual(rows['cost_of_sales']['shares']['current']['ratio'], '0.2500')
        self.assertEqual(rows['gross_profit']['shares']['current']['display'], '75.00%')
        self.assertEqual(rows['expense']['shares']['current']['display'], '20.00%')
        self.assertEqual(rows['net_income']['shares']['current']['display'], '60.00%')
        self.assertEqual(rows['net_income']['shares']['current']['ratio'], '0.6000')

        cards = {card['key']: card for card in report['dashboard']['cards']}
        self.assertNotIn('share', cards['income'])
        self.assertNotIn('share', cards['gross_margin'])
        self.assertEqual(cards['cost_of_sales']['share']['display'], '25.00%')
        self.assertEqual(cards['gross_profit']['share']['display'], '75.00%')
        self.assertEqual(cards['expense']['share']['display'], '20.00%')
        self.assertEqual(cards['net_income']['share']['display'], '60.00%')

        waterfall = {step['key']: step for step in report['dashboard']['waterfall']}
        self.assertEqual(waterfall['income']['share']['display'], '100.00%')
        self.assertEqual(waterfall['cost_of_sales']['share']['display'], '-25.00%')
        self.assertEqual(waterfall['expense']['share']['display'], '-20.00%')
        self.assertEqual(waterfall['net_income']['share']['display'], '60.00%')

        cost_accounts = self.report.get_accounts(self.filters, 'expense_direct_cost')
        self.assertEqual(cost_accounts['total_shares']['current']['display'], '25.00%')
        self.assertEqual(cost_accounts['accounts'][0]['shares']['current']['display'], '25.00%')

        # Zero revenue period -> unavailable shares everywhere
        zero_filters = {**self.filters, 'date_from': '2047-08-01', 'date_to': '2047-08-31'}
        self._entry('expense', '25', day='2047-08-10')
        zero_report = self.report.get_report(zero_filters)
        for row in zero_report['rows']:
            self.assertFalse(row['shares']['current']['available'])
            self.assertEqual(row['shares']['current']['display'], '')
            self.assertEqual(row['shares']['current']['ratio'], '')
        for card in zero_report['dashboard']['cards']:
            if 'share' in card:
                self.assertFalse(card['share']['available'])
        for step in zero_report['dashboard']['waterfall']:
            self.assertFalse(step['share']['available'])

        # Negative revenue period -> unavailable shares everywhere
        neg_filters = {**self.filters, 'date_from': '2047-09-01', 'date_to': '2047-09-30'}
        self._entry('income', '-50', day='2047-09-10')
        self._entry('expense', '10', day='2047-09-10')
        neg_report = self.report.get_report(neg_filters)
        for row in neg_report['rows']:
            self.assertFalse(row['shares']['current']['available'])
        neg_exp = self.report.get_accounts(neg_filters, 'expense')
        self.assertFalse(neg_exp['total_shares']['current']['available'])
        self.assertFalse(neg_exp['categories'][0]['shares']['current']['available'])

    def test_reconciliation_complete_and_forced_mismatch(self):
        archived_expense = self.env['account.account'].with_company(self.company).create({
            'code': '974788',
            'name': 'Archived Expense',
            'account_type': 'expense',
            'company_ids': [Command.set(self.company.ids)],
        })
        second_journal = self.env['account.journal'].with_company(self.company).create({
            'name': 'Second General',
            'code': 'SG2',
            'type': 'general',
            'company_id': self.company.id,
        })
        plan = self.env['account.analytic.plan'].create({'name': 'Recon Plan'})
        aa = self.env['account.analytic.account'].with_company(self.company).create({
            'name': 'Recon Analytic', 'plan_id': plan.id, 'company_id': self.company.id,
        })

        # First day of month, VAT-inclusive sale invoice
        self._invoice('out_invoice', 200, day='2047-05-01')
        # Archived expense account without analytic
        self._entry('expense', '25', day='2047-05-10', account=archived_expense)
        archived_expense.active = False
        # Second journal with analytic on last day of month
        self._entry('expense', '45', day='2047-05-31', journal=second_journal, analytic={str(aa.id): 100})

        report = self.report.get_report(self.filters)
        recon = report['reconciliation']
        self.assertTrue(recon['ok'])
        self.assertEqual(len(recon['periods']), 1)
        period = recon['periods'][0]
        self.assertTrue(period['ok'])
        self.assertTrue(period['expense_breakdown_ok'])
        self.assertEqual(period['difference'], '0.00')
        self.assertEqual(period['ledger_line_count'], period['report_line_count'])
        self.assertEqual(period['ledger_line_count'], 3)
        self.assertEqual(period['ledger_net'], '130.00')
        self.assertEqual(period['tax_adjustment_net'], '30.00')
        self.assertEqual(period['report_net'], '160.00')

        # Forced mismatch: drop income from _section_rows -> ok False and difference != 0
        original_section_rows = type(self.report)._section_rows

        def drop_income(model, domain, **kwargs):
            rows = original_section_rows(model, domain, **kwargs)
            rows['income'] = []
            return rows

        with patch.object(type(self.report), '_section_rows', drop_income):
            mismatched = self.report.get_report(self.filters)
        self.assertFalse(mismatched['reconciliation']['ok'])
        bad_period = mismatched['reconciliation']['periods'][0]
        self.assertFalse(bad_period['ok'])
        self.assertNotEqual(Decimal(bad_period['difference'].replace(',', '')), Decimal('0'))

        # Forced mismatch dropping expense -> expense_breakdown_ok False & ok False
        def drop_expense(model, domain, **kwargs):
            rows = original_section_rows(model, domain, **kwargs)
            rows['expense'] = []
            return rows

        with patch.object(type(self.report), '_section_rows', drop_expense):
            mismatched_exp = self.report.get_report(self.filters)
        self.assertFalse(mismatched_exp['reconciliation']['ok'])
        bad_exp = mismatched_exp['reconciliation']['periods'][0]
        self.assertFalse(bad_exp['expense_breakdown_ok'])
        self.assertNotEqual(Decimal(bad_exp['difference'].replace(',', '')), Decimal('0'))

    def test_export_document_percent_columns_categories_notes_and_title(self):
        plan = self.env['account.analytic.plan'].create({'name': 'الإيجارات'})
        aa = self.env['account.analytic.account'].with_company(self.company).create({
            'name': 'إيجار الفرع الرئيسي', 'plan_id': plan.id, 'company_id': self.company.id,
        })
        self._invoice('out_invoice', 200, day='2047-05-10')  # 230.00 incl VAT
        self._entry('expense', '115', day='2047-05-11', analytic={str(aa.id): 100})

        ar_report = self.report.with_context(lang='ar_001')
        doc = ar_report._get_export_document(self.filters)
        self.assertIn('شامل الضريبة', doc['title'])
        self.assertEqual(doc['title'], 'الربح والخسارة — شامل الضريبة')
        self.assertTrue(any(col['type'] == 'percent' for col in doc['columns']))
        self.assertTrue(any('الأرقام شاملة الضريبة' in note for note in doc['notes']))
        # Only the VAT note on a clean report: no scope/ok notes.
        self.assertEqual(len(doc['notes']), 1)
        self.assertFalse(any('قيود مرحلة' in note or 'مطابقة' in note for note in doc['notes']))

        # Expense rows rendered as category (indent 1) + analytic line (indent 2), no GL account rows
        cat_row = next(r for r in doc['rows'] if r['cells']['label'] == 'الإيجارات')
        self.assertEqual(cat_row['indent'], 1)
        self.assertEqual(cat_row['cells']['current'], Decimal('115.00'))
        self.assertEqual(cat_row['cells']['current_share'], Decimal('0.5000'))
        detail_row = next(r for r in doc['rows'] if r['cells']['label'] == 'إيجار الفرع الرئيسي')
        self.assertEqual(detail_row['indent'], 2)
        self.assertEqual(detail_row['cells']['current'], Decimal('115.00'))
        self.assertEqual(detail_row['cells']['current_share'], Decimal('0.5000'))
        gl_label = f"{self.accounts['expense'].code} {self.accounts['expense'].name}"
        self.assertFalse(any(r['cells']['label'] == gl_label for r in doc['rows']))

        # Mismatch warning appears in export notes if reconciliation fails
        original_section_rows = type(self.report)._section_rows

        def drop_income(model, domain, **kwargs):
            rows = original_section_rows(model, domain, **kwargs)
            rows['income'] = []
            return rows

        with patch.object(type(self.report), '_section_rows', drop_income):
            warn_doc = ar_report._get_export_document(self.filters)
        self.assertTrue(any('تنبيه' in note for note in warn_doc['notes']))

    def _mixed_rounding_bill(self, day, zero_tax, balance_delta=None, tax_delta=None):
        currency = self.company.currency_id
        bill = self.env['account.move'].with_company(self.company).create({
            'move_type': 'in_invoice',
            'partner_id': self.partner.id,
            'journal_id': self.purchase_journal.id,
            'invoice_date': day,
            'date': day,
            'invoice_line_ids': [
                Command.create({
                    'name': 'Tenderloin 15%',
                    'quantity': 5.77,
                    'price_unit': 68.086655,
                    'account_id': self.accounts['expense_direct_cost'].id,
                    'tax_ids': [Command.set(self.purchase_tax.ids)],
                }),
                Command.create({
                    'name': 'Kitchen supply 15%',
                    'quantity': 1,
                    'price_unit': 574.08,
                    'account_id': self.accounts['expense_direct_cost'].id,
                    'tax_ids': [Command.set(self.purchase_tax.ids)],
                }),
                Command.create({
                    'name': 'Gloves 0%',
                    'quantity': 1,
                    'price_unit': 50.00,
                    'account_id': self.accounts['expense'].id,
                    'tax_ids': [Command.set(zero_tax.ids)],
                }),
                Command.create({
                    'name': 'Invoice rounding',
                    'quantity': 1,
                    'price_unit': 0.01,
                    'account_id': self.accounts['expense'].id,
                    'tax_ids': [Command.clear()],
                }),
            ],
        })
        if balance_delta is not None:
            tenderloin = bill.invoice_line_ids.filtered(lambda l: l.name == 'Tenderloin 15%')
            bases, _tax_lines = bill._get_rounded_base_and_tax_lines()
            excluded = Decimal(str(currency.round(next(
                base['tax_details']['total_excluded']
                for base in bases if base['record'] == tenderloin
            ))))
            current_balance = abs(Decimal(str(currency.round(tenderloin.balance))))
            if abs(excluded - current_balance) != abs(balance_delta):
                adjusted = float(excluded + balance_delta)
                bill.write({
                    'line_ids': [Command.update(tenderloin.id, {
                        'debit': adjusted,
                        'amount_currency': adjusted,
                    })],
                })
        bill.action_post()
        if tax_delta is not None:
            # Patch posted ledger amounts only. An ORM write would recompute
            # invoice tax details and hide the residual the control needs.
            tax_line = bill.line_ids.filtered(lambda l: l.tax_line_id == self.purchase_tax)
            self.assertEqual(len(tax_line), 1)
            payable = bill.line_ids.filtered(lambda l: l.account_id == self.payable)
            self.assertEqual(len(payable), 1)
            adjusted_tax = Decimal(str(currency.round(tax_line.balance))) + tax_delta
            adjusted_payable = Decimal(str(currency.round(payable.credit))) + tax_delta
            self.env.cr.execute(
                'UPDATE account_move_line '
                'SET debit = %s, balance = %s, amount_currency = %s '
                'WHERE id = %s',
                [adjusted_tax, adjusted_tax, adjusted_tax, tax_line.id],
            )
            self.env.cr.execute(
                'UPDATE account_move_line '
                'SET credit = %s, balance = %s, amount_currency = %s '
                'WHERE id = %s',
                [adjusted_payable, -adjusted_payable, -adjusted_payable, payable.id],
            )
            (tax_line | payable).invalidate_recordset()
        return bill

    def test_mixed_vat_bill_with_rounding_gap_and_untaxed_rounding_line(self):
        currency = self.company.currency_id
        rounding = Decimal(str(currency.rounding))
        self.assertEqual(rounding, Decimal('0.01'))
        zero_tax = self.env['account.tax'].with_company(self.company).create({
            'name': 'VAT Analytic Purchase 0%',
            'amount': 0,
            'amount_type': 'percent',
            'type_tax_use': 'purchase',
            'company_id': self.company.id,
        })
        bill = self._mixed_rounding_bill('2047-06-15', zero_tax, balance_delta=-rounding)
        self.assertEqual(bill.state, 'posted')

        # Verify a real one-rounding-unit gap exists on the posted bill.
        bases, _tax_lines = bill._get_rounded_base_and_tax_lines()
        gaps = {
            base['record'].name: abs(
                abs(Decimal(str(currency.round(base['tax_details']['total_excluded']))))
                - abs(Decimal(str(currency.round(base['record'].balance))))
            )
            for base in bases
        }
        self.assertEqual(gaps['Tenderloin 15%'], rounding)

        june_filters = {**self.filters, 'date_from': '2047-06-01', 'date_to': '2047-06-30'}
        report = self.report.get_report(june_filters)
        rows = {row['key']: row for row in report['rows']}
        # 392.85 + 574.08 + 145.04 VAT = 1,111.97; 50.00 (0%) + 0.01 (untaxed) = 50.01
        self.assertEqual(rows['cost_of_sales']['amounts']['current']['amount'], '1,111.97')
        self.assertEqual(rows['expense']['amounts']['current']['amount'], '50.01')
        self.assertEqual(rows['net_income']['amounts']['current']['amount'], '-1,161.98')

        recon = report['reconciliation']
        self.assertTrue(recon['ok'])
        for period in recon['periods']:
            self.assertTrue(period['ok'])
            self.assertTrue(period['expense_breakdown_ok'])
            self.assertEqual(period['difference'], '0.00')

        _company, _start, _end, _journals, domain = self.report._filters(june_filters)
        adjustments = self.report._inclusive_adjustments(domain)
        move_adjustments = {
            line: delta for line, delta in adjustments.items() if line.move_id == bill
        }
        posted_tax = sum(
            (Decimal(str(currency.round(line.balance)))
             for line in bill.line_ids if line.tax_line_id),
            Decimal('0'),
        )
        self.assertEqual(posted_tax, Decimal('145.04'))
        self.assertEqual(sum(move_adjustments.values(), Decimal('0')), posted_tax)
        self.assertFalse(any(
            line.name in ('Gloves 0%', 'Invoice rounding') for line in move_adjustments
        ))

        # Internal tax_inclusive=False callers remain strictly tax-exclusive.
        self.assertEqual(
            self.report.get_accounts(
                {**june_filters, 'tax_inclusive': False}, 'expense_direct_cost',
            )['total_amount'],
            '966.93',
        )
        self.assertEqual(
            self.report.get_accounts(june_filters, 'expense_direct_cost')['total_amount'],
            '1,111.97',
        )
        self.assertEqual(
            self.report.get_lines(
                {**june_filters, 'tax_inclusive': False}, self.accounts['expense_direct_cost'].id,
            )['total_amount'],
            '966.93',
        )
        self.assertEqual(
            self.report.get_lines(
                june_filters, self.accounts['expense_direct_cost'].id,
            )['total_amount'],
            '1,111.97',
        )

    def test_mixed_vat_bill_residual_allocation_and_over_tolerance_controls(self):
        currency = self.company.currency_id
        rounding = Decimal(str(currency.rounding))
        zero_tax = self.env['account.tax'].with_company(self.company).create({
            'name': 'VAT Analytic Purchase 0% Control',
            'amount': 0,
            'amount_type': 'percent',
            'type_tax_use': 'purchase',
            'company_id': self.company.id,
        })

        # Residual within per-move tolerance goes to the largest contributing taxed P&L line.
        residual_bill = self._mixed_rounding_bill(
            '2047-10-15', zero_tax, balance_delta=-rounding, tax_delta=rounding,
        )
        oct_filters = {**self.filters, 'date_from': '2047-10-01', 'date_to': '2047-10-31'}
        oct_report = self.report.get_report(oct_filters)
        self.assertTrue(oct_report['reconciliation']['ok'])
        for period in oct_report['reconciliation']['periods']:
            self.assertTrue(period['ok'])
            self.assertEqual(period['difference'], '0.00')
        _company, _start, _end, _journals, oct_domain = self.report._filters(oct_filters)
        oct_adjustments = {
            line.name: delta
            for line, delta in self.report._inclusive_adjustments(oct_domain).items()
            if line.move_id == residual_bill
        }
        posted_oct_tax = sum(
            (Decimal(str(currency.round(line.balance)))
             for line in residual_bill.line_ids if line.tax_line_id),
            Decimal('0'),
        )
        self.assertEqual(posted_oct_tax, Decimal('145.05'))
        self.assertEqual(sum(oct_adjustments.values(), Decimal('0')), posted_oct_tax)
        self.assertEqual(oct_adjustments['Kitchen supply 15%'], Decimal('86.12'))
        self.assertEqual(oct_adjustments['Tenderloin 15%'], Decimal('58.93'))
        self.assertNotIn('Gloves 0%', oct_adjustments)
        self.assertNotIn('Invoice rounding', oct_adjustments)

        # Control 1: excluded-vs-balance gap larger than per-line tolerance still raises.
        bad_base_bill = self._mixed_rounding_bill(
            '2047-07-15', zero_tax, balance_delta=Decimal('-1.00'),
        )
        bases, _tax_lines = bad_base_bill._get_rounded_base_and_tax_lines()
        tenderloin_base = next(b for b in bases if b['record'].name == 'Tenderloin 15%')
        self.assertEqual(
            abs(
                abs(Decimal(str(currency.round(tenderloin_base['tax_details']['total_excluded']))))
                - abs(Decimal(str(currency.round(tenderloin_base['record'].balance))))
            ),
            Decimal('1.00'),
        )
        july_filters = {**self.filters, 'date_from': '2047-07-01', 'date_to': '2047-07-31'}
        with self.assertRaisesRegex(
            ValidationError,
            'The posted tax cannot be assigned to one profit and loss account. Select the tax-exclusive report.',
        ):
            self.report.get_report(july_filters)

        # A posted tax-line only delta cannot be used as an over-tolerance
        # control: Odoo recomputes invoice tax details to the posted tax total.
        # The excluded-vs-balance control above already refuses a 1.00 gap.


    def test_cost_of_sales_analytic_breakdown_matches_section_and_recon(self):
        Plan = self.env['account.analytic.plan']
        Analytic = self.env['account.analytic.account'].with_company(self.company)
        hookah = Plan.create({'name': 'الشيشة والتبغ'})
        charcoal = Analytic.create({
            'name': 'فحم', 'plan_id': hookah.id, 'company_id': self.company.id,
        })
        meat = Analytic.create({
            'name': 'لحوم', 'plan_id': hookah.id, 'company_id': self.company.id,
        })
        self._entry('income', '10000', day='2047-05-05')
        self._entry(
            'expense_direct_cost', '3624', day='2047-05-06',
            analytic={str(charcoal.id): 100},
        )
        self._entry(
            'expense_direct_cost', '800', day='2047-05-07',
            analytic={str(meat.id): 100},
        )
        self._entry('expense_direct_cost', '200', day='2047-05-08', analytic=None)

        # Accrual and payment basis match because these are Type D (no AR/AP).
        for basis in ('accrual', 'payment'):
            filters = dict(self.filters, recognition_basis=basis)
            detail = self.report.with_context(lang='en_US').get_accounts(
                filters, 'expense_direct_cost',
            )
            self.assertEqual(detail['total_amount'], '4,624.00')
            cats = detail['categories']
            by_key = {cat['key']: cat for cat in cats}
            self.assertEqual(by_key[f'plan:{hookah.id}']['name'], 'الشيشة والتبغ')
            lines = {line['name']: line for line in by_key[f'plan:{hookah.id}']['lines']}
            self.assertEqual(lines['فحم']['amounts']['current']['amount'], '3,624.00')
            self.assertEqual(lines['لحوم']['amounts']['current']['amount'], '800.00')
            self.assertEqual(by_key['none']['name'], 'No analytic account')
            self.assertEqual(by_key['none']['amounts']['current']['amount'], '200.00')
            self.assertTrue(by_key['none']['lines'][0]['code'])
            cat_sum = sum(
                (Decimal(cat['amounts']['current']['amount'].replace(',', '')) for cat in cats),
                Decimal('0'),
            )
            self.assertEqual(cat_sum, Decimal('4624.00'))

            report = self.report.get_report(filters)
            cost = next(r for r in report['rows'] if r['key'] == 'cost_of_sales')
            self.assertEqual(cost['amounts']['current']['amount'], '4,624.00')
            breakdown = report['dashboard']['cost_of_sales_breakdown']
            self.assertEqual(breakdown[0]['name'], 'الشيشة والتبغ')
            self.assertEqual(breakdown[-1]['key'], 'none')
            self.assertEqual(breakdown[-1]['name'], 'No analytic account')
            self.assertTrue(report['reconciliation']['ok'])
            self.assertEqual(report['reconciliation']['periods'][0]['difference'], '0.00')
            self.assertTrue(report['reconciliation']['periods'][0]['cost_of_sales_breakdown_ok'])

            ar_cats = self.report.with_context(lang='ar_001').get_accounts(
                filters, 'expense_direct_cost',
            )['categories']
            self.assertEqual(ar_cats[-1]['name'], 'بدون حساب تحليلي')

    def test_cost_of_sales_category_drill_and_vat_inclusive_bill(self):
        plan = self.env['account.analytic.plan'].create({'name': 'الشيشة والتبغ'})
        charcoal = self.env['account.analytic.account'].with_company(self.company).create({
            'name': 'فحم', 'plan_id': plan.id, 'company_id': self.company.id,
        })
        bill = self._invoice(
            'in_invoice', 100, day='2047-05-10',
            account=self.accounts['expense_direct_cost'],
            analytic={str(charcoal.id): 100},
        )
        # Pay the bill in period so payment basis includes the VAT-inclusive 115.
        self.env['account.payment'].with_company(self.company)
        # Reuse a simple payment via payable reconcile through an existing helper if present.
        pay_journal = self.env['account.journal'].with_company(self.company).search([
            ('company_id', '=', self.company.id), ('type', '=', 'bank'),
        ], limit=1) or self.env['account.journal'].with_company(self.company).create({
            'name': 'COS Bank', 'code': 'COB', 'type': 'bank', 'company_id': self.company.id,
        })
        cash = self.env['account.account'].with_company(self.company).create({
            'code': '974799', 'name': 'COS Cash', 'account_type': 'asset_cash',
            'company_ids': [Command.set(self.company.ids)],
        })
        method = (
            pay_journal.outbound_payment_method_line_ids.filtered(
                lambda line: line.payment_method_id.code == 'manual',
            )[:1] or pay_journal.outbound_payment_method_line_ids[:1]
        )
        if method:
            method.payment_account_id = cash
        payment = self.env['account.payment'].with_company(self.company).create({
            'date': '2047-05-20',
            'amount': 115,
            'payment_type': 'outbound',
            'partner_type': 'supplier',
            'partner_id': self.partner.id,
            'journal_id': pay_journal.id,
            'company_id': self.company.id,
            'currency_id': self.company.currency_id.id,
            'payment_method_line_id': method.id,
        })
        payment.action_post()
        bill_pay = bill.line_ids.filtered(lambda line: line.account_id.account_type == 'liability_payable')
        pay_pay = payment.move_id.line_ids.filtered(lambda line: line.account_id.account_type == 'liability_payable')
        (bill_pay | pay_pay).reconcile()

        filters = dict(self.filters, recognition_basis='payment')
        detail = self.report.get_accounts(filters, 'expense_direct_cost')
        self.assertEqual(detail['total_amount'], '115.00')
        cats = {cat['key']: cat for cat in detail['categories']}
        self.assertEqual(cats[f'plan:{plan.id}']['amounts']['current']['amount'], '115.00')
        report = self.report.get_report(filters)
        self.assertEqual(
            next(r['amounts']['current']['amount'] for r in report['rows'] if r['key'] == 'cost_of_sales'),
            '115.00',
        )
        self.assertTrue(report['reconciliation']['ok'])
        drill = self.env['baseer.report.drill'].get_drilldown(
            'profit_loss', filters,
            {'kind': 'cost_of_sales_category', 'category_key': f'plan:{plan.id}', 'period_key': 'current'},
        )
        self.assertEqual(drill['value'], '115.00')
        line_key = cats[f'plan:{plan.id}']['lines'][0]['key']
        line_drill = self.env['baseer.report.drill'].get_drilldown(
            'profit_loss', filters,
            {
                'kind': 'cost_of_sales_line',
                'category_key': f'plan:{plan.id}',
                'line_key': line_key,
                'period_key': 'current',
            },
        )
        self.assertEqual(line_drill['value'], '115.00')
        action = self.env['baseer.report.drill'].open_source(
            'profit_loss', filters, line_drill['rows'][0]['source'],
        )
        self.assertEqual(action['res_model'], 'account.move')
        self.assertEqual(action['res_id'], bill.id)
