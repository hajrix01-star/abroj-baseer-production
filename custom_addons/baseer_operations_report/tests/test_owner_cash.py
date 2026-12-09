"""Focused source-contract tests for the private owner cash projection."""

from collections import Counter
from decimal import Decimal
from unittest.mock import patch

from odoo import Command
from odoo.exceptions import AccessError
from odoo.tests.common import TransactionCase, tagged


@tagged('post_install', '-at_install', 'operations_owner_cash', 'operations_owner_access_perf')
class TestOwnerCash(TransactionCase):

    def setUp(self):
        super().setUp()
        self.company = self.env.company
        self.report = self.env['baseer.operations.report']
        self.accounts = self.env['account.account'].with_company(self.company)

        def account(code, name, account_type, reconcile=False):
            return self.accounts.create({
                'code': code,
                'name': name,
                'account_type': account_type,
                'reconcile': reconcile,
                'company_ids': [Command.set(self.company.ids)],
            })

        self.expense = account('959101', 'Owner cash operating expense', 'expense')
        self.payable = account('959102', 'Owner cash payable', 'liability_payable', True)
        self.outstanding = account('959103', 'Owner cash outstanding', 'asset_current', True)
        self.bank = self.env['account.journal'].with_company(self.company).search([
            ('company_id', '=', self.company.id), ('type', '=', 'bank'),
        ], limit=1)
        self.assertTrue(self.bank and self.bank.default_account_id)
        self.assertEqual(self.bank.default_account_id.account_type, 'asset_cash')
        self.method = self.bank.outbound_payment_method_line_ids.filtered(
            lambda line: line.payment_method_id.code == 'manual',
        )[:1]
        self.assertTrue(self.method)
        self.method.payment_account_id = self.outstanding
        self.partner = self.env['res.partner'].with_company(self.company).create({
            'name': 'Owner cash supplier',
            'property_account_payable_id': self.payable.id,
        })
        self.purchase = self.env['account.journal'].with_company(self.company).create({
            'name': 'Owner cash purchases',
            'code': 'OCP',
            'type': 'purchase',
            'company_id': self.company.id,
        })
        self.category_root = self.env['product.category'].create({
            'name': 'Owner cash test root',
        })
        self.category_leaf = self.env['product.category'].create({
            'name': 'Owner cash test leaf',
            'parent_id': self.category_root.id,
        })
        self.category_leaf_two = self.env['product.category'].create({
            'name': 'Owner cash second leaf',
            'parent_id': self.category_root.id,
        })

    def _receivable_payroll_fixture(self, clearing='salary'):
        if 'baseer_salary_payable_id' not in self.company._fields:
            self.skipTest('Salary payable configuration is unavailable')
        self.company.baseer_salary_payable_id = self.payable
        parking = self.accounts.create({
            'code': '959104', 'name': 'Payroll parking', 'account_type': 'asset_current',
            'reconcile': False, 'company_ids': [Command.set(self.company.ids)],
        })
        wallet = self.accounts.create({
            'code': '959105', 'name': 'Payroll wallet', 'account_type': 'asset_cash',
            'company_ids': [Command.set(self.company.ids)],
        })
        journal = self.env['account.journal'].with_company(self.company).create({
            'name': 'Payroll manual entries', 'code': 'OPM', 'type': 'general',
            'company_id': self.company.id,
        })
        def post(day, entries):
            move = self.env['account.move'].with_company(self.company).create({
                'journal_id': journal.id, 'date': day, 'move_type': 'entry',
                'line_ids': [Command.create({'name': 'Payroll proof', 'account_id': account.id,
                    'debit': debit, 'credit': credit, 'partner_id': partner.id if partner else False})
                    for account, debit, credit, partner in entries],
            })
            move.action_post()
            return move
        funding = post('2026-06-18', [(parking, 100, 0, None),
            (self.bank.default_account_id, 0, 60, None), (wallet, 0, 40, None)])
        follow = None
        if clearing:
            target = self.expense if clearing == 'expense' else self.payable
            amount = 90 if clearing == 'mismatch' else 100
            partner2 = self.env['res.partner'].create({'name': 'Second payroll employee'})
            entries = [(parking, 0, amount, None), (target, 30, 0, self.partner),
                       (target, amount - 30, 0, partner2)]
            if clearing == 'cash':
                entries += [(wallet, 1, 0, None), (self.expense, 0, 1, None)]
            follow = post('2026-07-01', entries)
        return funding, follow, journal

    def test_receivable_funding_payroll_and_snapshot(self):
        funding, follow, journal = self._receivable_payroll_fixture()
        cash = self.report._owner_cash(self.company, '2026-06-01', '2026-06-30', [])
        events = [event for event in cash['events'] if event['source_id'] == funding.id
                  and event['source_model'] == 'account.move']
        self.assertEqual(len(events), 2)
        self.assertEqual(sum((row['amount'] for row in events), Decimal(0)), Decimal('100'))
        self.assertTrue(all(row['classification'] == 'payroll' for row in events))
        self.assertFalse(any(row['source_model'] == 'account.move' and row['source_id'] == follow.id
                             for row in cash['events']))
        self.assertTrue(cash['coverage_complete'])
        self.assertFalse(cash['excluded'].get('unproven_liquidity_outflow'))
        snapshot = self.report.get_owner_snapshot({'company_id': self.company.id,
            'date_from': '2026-06-01', 'date_to': '2026-06-30', 'journal_ids': []})
        period = snapshot['periods'][0]
        self.assertEqual(Decimal(next(row['amount'] for row in period['totals']
                                      if row['key'] == 'cash_total').replace(',', '')), Decimal('100'))
        self.assertEqual(sum((Decimal(row['amount'].replace(',', '')) for row in period['outflows']),
                             Decimal(0)), Decimal('100'))
        self.assertEqual(Decimal(next(row['amount'] for row in period['outflows']
                                      if row['key'] == 'payroll').replace(',', '')), Decimal('100'))
        self.assertFalse(self.report._owner_cash(self.company, '2026-06-01', '2026-06-30',
                                                  [self.bank.id])['events'])

    def test_receivable_funding_without_clearing_is_unproven(self):
        funding, _, _ = self._receivable_payroll_fixture(False)
        cash = self.report._owner_cash(self.company, '2026-06-01', '2026-06-30', [])
        self.assertFalse(any(row['source_model'] == 'account.move' and row['source_id'] == funding.id
                             for row in cash['events']))
        self.assertFalse(cash['coverage_complete'])
        self.assertTrue(cash['excluded'].get('unproven_liquidity_outflow'))

    def test_receivable_funding_rejects_ambiguous_funding(self):
        funding, _, _ = self._receivable_payroll_fixture()
        duplicate = funding.copy({'date': '2026-06-19'})
        duplicate.action_post()
        cash = self.report._owner_cash(self.company, '2026-06-01', '2026-06-30', [])
        self.assertFalse(any(row['source_model'] == 'account.move'
                             and row['source_id'] in (funding.id, duplicate.id)
                             for row in cash['events']))
        self.assertTrue(cash['excluded'].get('unproven_liquidity_outflow'))

    def _assert_invalid_receivable_clearing(self, mode):
        funding, _, _ = self._receivable_payroll_fixture(mode)
        cash = self.report._owner_cash(self.company, '2026-06-01', '2026-06-30', [])
        self.assertFalse(any(row['source_model'] == 'account.move' and row['source_id'] == funding.id
                             for row in cash['events']))
        self.assertTrue(cash['excluded'].get('unproven_liquidity_outflow'))

    def test_receivable_funding_rejects_cash_clearing(self):
        self._assert_invalid_receivable_clearing('cash')

    def test_receivable_funding_rejects_expense_clearing(self):
        self._assert_invalid_receivable_clearing('expense')

    def test_receivable_funding_rejects_mismatched_clearing(self):
        self._assert_invalid_receivable_clearing('mismatch')

    def _statement(self, amount='40.00', counterpart=None, day='2026-06-18'):
        statement = self.env['account.bank.statement.line'].with_company(
            self.company,
        ).create({
            'journal_id': self.bank.id,
            'date': day,
            'payment_ref': 'Owner cash actual operating payment',
            'partner_id': self.partner.id,
            'amount': -Decimal(amount),
            'counterpart_account_id': (counterpart or self.expense).id,
        })
        self.assertEqual(statement.move_id.state, 'posted')
        return statement

    def _posted_bill_line(self, category=None):
        product = self.env['product.product'].with_company(self.company).create({
            'name': 'Owner cash dual-use product',
            'categ_id': (category or self.category_leaf).id,
            # A vendor bill, rather than these mutable flags, is the purchase
            # evidence.  Keep both true to prevent an accidental sale_ok gate.
            'purchase_ok': True,
            'sale_ok': True,
        })
        bill = self.env['account.move'].with_company(self.company).create({
            'move_type': 'in_invoice',
            'partner_id': self.partner.id,
            'journal_id': self.purchase.id,
            'invoice_date': '2026-06-18',
            'invoice_line_ids': [Command.create({
                'name': 'Owner cash classified item',
                'product_id': product.id,
                'quantity': 1,
                'price_unit': 20,
                'account_id': self.expense.id,
            })],
        })
        bill.action_post()
        return bill.invoice_line_ids

    def _posted_manual_cash_move(self, entries):
        move = self.env['account.move'].with_company(self.company).create({
            'move_type': 'entry', 'journal_id': self.bank.id, 'date': '2026-06-20',
            'line_ids': [Command.create({
                'name': account.name, 'account_id': account.id,
                'debit': max(balance, 0), 'credit': max(-balance, 0),
            }) for account, balance in entries],
        })
        move.action_post()
        return move

    def _posted_vendor_cash_bill(self, *prices):
        bill = self.env['account.move'].with_company(self.company).create({
            'move_type': 'in_invoice', 'partner_id': self.partner.id,
            'journal_id': self.purchase.id, 'invoice_date': '2026-06-20',
            'invoice_line_ids': [Command.create({
                'name': self.expense.name, 'price_unit': price,
                'account_id': self.expense.id, 'tax_ids': [Command.clear()],
            }) for price in prices],
        })
        bill.action_post()
        return bill

    def _payment_to_outstanding(self, bill, amount, payment_day, bank_day):
        wizard = self.env['account.payment.register'].with_context(
            active_model='account.move', active_ids=bill.ids,
        ).create({
            'journal_id': self.bank.id,
            'payment_method_line_id': self.method.id,
            'amount': amount,
            'payment_date': payment_day,
            'installments_mode': 'full',
            'payment_difference_handling': 'open',
        })
        payment = wizard._create_payments()
        payable = payment.move_id.line_ids.filtered(
            lambda line: line.account_id == self.payable,
        )
        outstanding_credit = payment.move_id.line_ids.filtered(
            lambda line: line.account_id == self.outstanding,
        )
        self.assertEqual(len(payable), 1)
        self.assertEqual(len(outstanding_credit), 1)
        statement = self._statement(amount, self.outstanding, bank_day)
        outstanding_debit = statement.move_id.line_ids.filtered(
            lambda line: line.account_id == self.outstanding,
        )
        (outstanding_credit + outstanding_debit).reconcile()
        liquidity = statement.move_id.line_ids.filtered(
            lambda line: line.account_id == self.bank.default_account_id,
        )
        self.assertEqual(len(liquidity), 1)
        return statement, liquidity

    def _reader(self):
        return self.env['res.users'].create({
            'name': 'Owner cash source reader',
            'login': 'owner_cash_source_reader',
            'group_ids': [Command.set([
                self.env.ref('base.group_user').id,
                self.env.ref('account.group_account_user').id,
                self.env.ref('point_of_sale.group_pos_user').id,
            ])],
            'company_id': self.company.id,
            'company_ids': [Command.set(self.company.ids)],
        })

    def test_owner_cash_uses_a_posted_statement_and_keeps_account_identity(self):
        statement = self._statement()
        liquidity = statement.move_id.line_ids.filtered(
            lambda line: line.account_id == self.bank.default_account_id,
        )
        result = self.report._owner_cash(
            self.company, '2026-06-01', '2026-06-30', [],
        )
        self.assertTrue(result['coverage_complete'], result['excluded'])
        self.assertEqual(result['liquidity_totals'], {liquidity.id: Decimal('40.00')})
        self.assertEqual(len(result['events']), 1)
        event = result['events'][0]
        self.assertEqual(event['company_id'], self.company.id)
        self.assertEqual(event['direction'], 'outgoing')
        self.assertEqual(event['source_model'], 'account.bank.statement.line')
        self.assertEqual(event['source_id'], statement.id)
        self.assertEqual(event['payment_line_id'], liquidity.id)
        self.assertEqual(event['amount'], Decimal('40.00'))
        self.assertEqual(event['classification'], 'operating_account')
        self.assertEqual(event['account_id'], self.expense.id)
        self.assertEqual(event['account_name'], self.expense.name)

    def test_vendor_bill_product_category_does_not_require_purchase_only_product(self):
        line = self._posted_bill_line()
        classification = self.report._owner_cash_classification(line, self.company)
        self.assertEqual(classification['classification'], 'purchase')
        self.assertEqual(classification['category_path'], [
            (self.category_root.id, self.category_root.name),
            (self.category_leaf.id, self.category_leaf.name),
        ])

    def test_root_only_product_category_is_not_a_purchase_bucket(self):
        line = self._posted_bill_line(self.category_root)
        self.assertEqual(
            self.report._owner_cash_classification(line, self.company),
            {'classification': 'unclassified'},
        )

    def _catalog_reference(self, key, product):
        if not hasattr(self.company, '_baseer_service_identity'):
            self.skipTest('The optional service catalog is not installed.')
        name = f'product_{key}_company_{self.company.id}'
        data = self.env['ir.model.data'].search([
            ('module', '=', 'baseer_service_seed'), ('name', '=', name),
        ])
        values = {'module': 'baseer_service_seed', 'name': name,
                  'model': 'product.product', 'res_id': product.id}
        if data:
            data.write(values)
        else:
            self.env['ir.model.data'].create(values)

    def test_proven_utility_bill_uses_catalog_identity_not_product_name(self):
        line = self._posted_bill_line()
        self._catalog_reference('electricity', line.product_id)
        line.product_id.name = 'Deliberately unrelated display name'
        self._payment_to_outstanding(line.move_id, line.move_id.amount_total,
                                     '2026-06-19', '2026-06-20')
        result = self.report.with_context(lang='en_US')._owner_cash(
            self.company, '2026-06-01', '2026-06-30', [],
        )
        self.assertTrue(result['coverage_complete'], result['excluded'])
        self.assertEqual(len(result['events']), 1)
        self.assertEqual(result['events'][0]['classification'], 'operating_services')
        self.assertEqual(result['events'][0]['service_key'], 'electricity')
        self.assertEqual(result['events'][0]['service_name'], 'Electricity')
        arabic = self.report.with_context(lang='ar_001')._owner_cash_classification(line, self.company)
        self.assertEqual(arabic['service_name'], 'الكهرباء')

    def test_hr_catalog_product_without_service_document_is_not_a_purchase(self):
        line = self._posted_bill_line()
        self._catalog_reference('iqama_issue', line.product_id)
        self.assertEqual(self.report._owner_cash_classification(line, self.company),
                         {'classification': 'unclassified'})

    def test_utility_name_alone_does_not_prove_operating_service(self):
        line = self._posted_bill_line()
        line.product_id.name = 'Electricity'
        self.assertEqual(self.report._owner_cash_classification(line, self.company)['classification'],
                         'purchase')

    def test_partial_bank_cash_allocates_two_real_bill_categories_exactly(self):
        first = self.env['product.product'].with_company(self.company).create({
            'name': 'Owner cash partial first item',
            'categ_id': self.category_leaf.id,
            'purchase_ok': True,
            'sale_ok': True,
        })
        second = self.env['product.product'].with_company(self.company).create({
            'name': 'Owner cash partial second item',
            'categ_id': self.category_leaf_two.id,
            'purchase_ok': True,
            'sale_ok': True,
        })
        bill = self.env['account.move'].with_company(self.company).create({
            'move_type': 'in_invoice',
            'partner_id': self.partner.id,
            'journal_id': self.purchase.id,
            'invoice_date': '2026-06-10',
            'invoice_line_ids': [
                Command.create({
                    'name': 'First actual item', 'product_id': first.id,
                    'quantity': 1, 'price_unit': 100, 'account_id': self.expense.id,
                }),
                Command.create({
                    'name': 'Second actual item', 'product_id': second.id,
                    'quantity': 1, 'price_unit': 40, 'account_id': self.expense.id,
                }),
            ],
        })
        bill.action_post()
        statement, liquidity = self._payment_to_outstanding(
            bill, 50, '2026-06-12', '2026-06-15',
        )
        result = self.report._owner_cash(
            self.company, '2026-06-01', '2026-06-30', [],
        )
        self.assertTrue(result['coverage_complete'], result['excluded'])
        self.assertNotIn('unsupported_native_payment', result['excluded'])
        self.assertEqual(result['liquidity_totals'], {liquidity.id: Decimal('50.00')})
        events = result['events']
        self.assertEqual(len(events), 2)
        self.assertEqual({event['source_id'] for event in events}, {statement.id})
        self.assertEqual({event['source_model'] for event in events},
                         {'account.bank.statement.line'})
        self.assertEqual({event['payment_line_id'] for event in events}, {liquidity.id})
        self.assertEqual(sum((event['amount'] for event in events), Decimal('0')), Decimal('50.00'))
        by_path = {tuple(event['category_path']): event['amount'] for event in events}
        self.assertEqual(by_path[(
            (self.category_root.id, self.category_root.name),
            (self.category_leaf.id, self.category_leaf.name),
        )], Decimal('35.71'))
        self.assertEqual(by_path[(
            (self.category_root.id, self.category_root.name),
            (self.category_leaf_two.id, self.category_leaf_two.name),
        )], Decimal('14.29'))

    def test_outstanding_vendor_payment_before_statement_is_zero_cash_complete(self):
        bill = self.env['account.move'].with_company(self.company).create({
            'move_type': 'in_invoice',
            'partner_id': self.partner.id,
            'journal_id': self.purchase.id,
            'invoice_date': '2026-06-10',
            'invoice_line_ids': [Command.create({
                'name': 'Outstanding before statement', 'quantity': 1,
                'price_unit': 20, 'account_id': self.expense.id,
            })],
        })
        bill.action_post()
        self._payment_to_outstanding(bill, 20, '2026-06-12', '2026-06-15')

        result = self.report._owner_cash(
            self.company, '2026-06-12', '2026-06-12', [],
        )

        self.assertTrue(result['coverage_complete'], result['excluded'])
        self.assertEqual(result['liquidity_totals'], {})
        self.assertEqual(result['events'], [])
        self.assertNotIn('unsupported_native_payment', result['excluded'])

    def test_native_multiline_bill_is_an_unconfirmed_cash_outflow(self):
        bill = self.env['account.move'].with_company(self.company).create({
            'move_type': 'in_invoice', 'partner_id': self.partner.id,
            'journal_id': self.purchase.id, 'invoice_date': '2026-06-18',
            'invoice_line_ids': [Command.create({
                'name': name, 'quantity': 1, 'price_unit': value,
                'account_id': self.expense.id, 'tax_ids': [Command.clear()],
            }) for name, value in [('First', 20), ('Second', 30)]],
        })
        bill.action_post()
        self.method.payment_account_id = self.bank.default_account_id
        payment = self.env['account.payment.register'].with_context(
            active_model='account.move', active_ids=bill.ids,
        ).create({
            'journal_id': self.bank.id, 'payment_method_line_id': self.method.id,
            'amount': 50, 'payment_date': '2026-06-20', 'installments_mode': 'full',
            'payment_difference_handling': 'open',
        })._create_payments()
        result = self.report._owner_cash(self.company, '2026-06-01', '2026-06-30', [])
        events = [row for row in result['events'] if row['source_id'] == payment.id
                  and row['source_model'] == 'account.payment']
        self.assertEqual(sum((row['amount'] for row in events), Decimal(0)), Decimal('50'))
        self.assertEqual(len(events), 2)
        self.assertTrue(all(row['classification'] == 'unconfirmed_bill_classification' for row in events))
        self.assertTrue(result['coverage_complete'])

    def test_two_native_payments_of_multiline_bill_each_keep_own_cash_witness(self):
        bill = self._posted_vendor_cash_bill(400, 600)
        self.method.payment_account_id = self.bank.default_account_id
        payments = self.env['account.payment']
        for _ in range(2):
            payment = self.env['account.payment.register'].with_context(
                active_model=bill._name, active_ids=bill.ids,
            ).create({
                'journal_id': self.bank.id, 'payment_method_line_id': self.method.id,
                'amount': 500, 'payment_date': '2026-06-20', 'installments_mode': 'full',
                'payment_difference_handling': 'open',
            })._create_payments()
            payments |= payment
        self.assertEqual(len(payments), 2)
        self.assertEqual(bill.amount_residual, 0)
        bill_payable = bill.line_ids.filtered(lambda line: line.account_id == self.payable)
        witnesses = {payment.id: payment.move_id.line_ids.filtered(
            lambda line: line.account_id == self.bank.default_account_id,
        ).id for payment in payments}

        result = self.report._owner_cash(self.company, '2026-06-01', '2026-06-30', [])
        self.assertTrue(result['coverage_complete'], result['excluded'])
        self.assertEqual(result['liquidity_totals'], {
            witness: Decimal('500') for witness in witnesses.values()
        })
        self.assertEqual(len(result['events']), 2)
        self.assertEqual({(row['source_model'], row['source_id'], row['payment_line_id'],
                           row['amount'], row['classification']) for row in result['events']}, {
            ('account.payment', payment_id, witness, Decimal('500'), 'unconfirmed_bill_classification')
            for payment_id, witness in witnesses.items()
        })
        self.assertEqual({row['line_id'] for row in result['events']}, {bill_payable.id})

    def test_native_grouped_bill_payment_includes_positive_expense_writeoff(self):
        bills = self._posted_vendor_cash_bill(400) | self._posted_vendor_cash_bill(600)
        writeoff = self.accounts.create({
            'code': '959193', 'name': 'Owner cash rounding expense', 'account_type': 'expense',
            'company_ids': [Command.set(self.company.ids)],
        })
        self.method.payment_account_id = self.bank.default_account_id
        payment = self.env['account.payment.register'].with_context(
            active_model='account.move', active_ids=bills.ids,
        ).create({
            'journal_id': self.bank.id, 'payment_method_line_id': self.method.id,
            'group_payment': True, 'amount': 1001, 'payment_date': '2026-06-20',
            'installments_mode': 'full', 'payment_difference_handling': 'reconcile',
            'writeoff_account_id': writeoff.id,
        })._create_payments()
        self.assertEqual(len(payment), 1)
        self.assertEqual(bills.mapped('amount_residual'), [0, 0])
        lines = payment.move_id.line_ids
        liquidity = lines.filtered(lambda line: line.account_id == self.bank.default_account_id)
        rounding = lines.filtered(lambda line: line.account_id == writeoff)
        self.assertEqual(len(lines), 3)
        self.assertEqual((liquidity.balance, rounding.balance), (-1001, 1))

        result = self.report._owner_cash(self.company, '2026-06-01', '2026-06-30', [])
        self.assertTrue(result['coverage_complete'], result['excluded'])
        self.assertEqual(result['liquidity_totals'], {liquidity.id: Decimal('1001')})
        self.assertEqual(len(result['events']), 3)
        self.assertEqual({(row['source_model'], row['source_id'], row['payment_line_id'],
                           row['classification']) for row in result['events']}, {
            ('account.payment', payment.id, liquidity.id, 'unconfirmed_bill_classification'),
        })
        self.assertEqual({row['line_id']: row['amount'] for row in result['events']}, {
            **{line.id: Decimal(str(line.balance)) for line in bills.invoice_line_ids},
            rounding.id: Decimal('1'),
        })

    def test_fully_paid_bill_with_prepaid_line_is_unconfirmed_cash(self):
        prepaid = self.accounts.create({
            'code': '959192', 'name': 'Owner cash prepaid',
            'account_type': 'asset_prepayments',
            'company_ids': [Command.set(self.company.ids)],
        })
        bill = self.env['account.move'].with_company(self.company).create({
            'move_type': 'in_invoice', 'partner_id': self.partner.id,
            'journal_id': self.purchase.id, 'invoice_date': '2026-06-18',
            'invoice_line_ids': [
                Command.create({'name': 'Expired rent', 'quantity': 1, 'price_unit': 20,
                                'account_id': self.expense.id, 'tax_ids': [Command.clear()]}),
                Command.create({'name': 'Prepaid rent', 'quantity': 1, 'price_unit': 30,
                                'account_id': prepaid.id, 'tax_ids': [Command.clear()]}),
            ],
        })
        bill.action_post()
        self.method.payment_account_id = self.bank.default_account_id
        payment = self.env['account.payment.register'].with_context(
            active_model='account.move', active_ids=bill.ids,
        ).create({
            'journal_id': self.bank.id, 'payment_method_line_id': self.method.id,
            'amount': 50, 'payment_date': '2026-06-20', 'installments_mode': 'full',
            'payment_difference_handling': 'open',
        })._create_payments()
        result = self.report._owner_cash(self.company, '2026-06-01', '2026-06-30', [])
        events = [row for row in result['events'] if row['source_id'] == payment.id
                  and row['source_model'] == 'account.payment']
        self.assertEqual(sum((row['amount'] for row in events), Decimal(0)), Decimal('50'))
        self.assertTrue(all(row['classification'] == 'unconfirmed_bill_classification' for row in events))
        self.assertTrue(result['coverage_complete'])

    def test_cash_journal_multiline_bill_is_counted(self):
        cash = self.env['account.journal'].with_company(self.company).create({
            'name': 'Owner cash till', 'code': 'OCT', 'type': 'cash',
            'company_id': self.company.id,
        })
        self.assertTrue(cash.default_account_id)
        method = cash.outbound_payment_method_line_ids.filtered(
            lambda line: line.payment_method_id.code == 'manual')[:1]
        self.assertTrue(method)
        method.payment_account_id = cash.default_account_id
        bill = self.env['account.move'].with_company(self.company).create({
            'move_type': 'in_invoice', 'partner_id': self.partner.id,
            'journal_id': self.purchase.id, 'invoice_date': '2026-06-18',
            'invoice_line_ids': [Command.create({
                'name': name, 'quantity': 1, 'price_unit': value,
                'account_id': self.expense.id, 'tax_ids': [Command.clear()],
            }) for name, value in [('Bread', 16), ('Milk', 4)]],
        })
        bill.action_post()
        payment = self.env['account.payment.register'].with_context(
            active_model='account.move', active_ids=bill.ids,
        ).create({
            'journal_id': cash.id, 'payment_method_line_id': method.id,
            'amount': 20, 'payment_date': '2026-06-20', 'installments_mode': 'full',
            'payment_difference_handling': 'open',
        })._create_payments()
        result = self.report._owner_cash(self.company, '2026-06-01', '2026-06-30', [])
        events = [row for row in result['events'] if row['source_id'] == payment.id
                  and row['source_model'] == 'account.payment']
        self.assertEqual(sum((row['amount'] for row in events), Decimal(0)), Decimal('20'))
        self.assertTrue(result['coverage_complete'])

    def test_bank_to_cash_transfer_is_not_a_payment(self):
        cash = self.env['account.journal'].with_company(self.company).create({
            'name': 'Owner custody till', 'code': 'OCU', 'type': 'cash',
            'company_id': self.company.id,
        })
        move = self.env['account.move'].with_company(self.company).create({
            'move_type': 'entry', 'journal_id': self.bank.id, 'date': '2026-06-20',
            'line_ids': [
                Command.create({'name': 'Fund custody', 'account_id': cash.default_account_id.id, 'debit': 80}),
                Command.create({'name': 'Fund custody', 'account_id': self.bank.default_account_id.id, 'credit': 80}),
            ],
        })
        move.action_post()
        result = self.report._owner_cash(self.company, '2026-06-01', '2026-06-30', [])
        self.assertFalse(any(row['payment_move_id'] == move.id for row in result['events']))
        self.assertEqual(result['excluded'].get('proven_internal_transfer', 0), 1)
        self.assertTrue(result['coverage_complete'])

    def test_posted_split_expense_uses_distinct_lines_of_one_cash_witness(self):
        other_expense = self.accounts.create({
            'code': '959193', 'name': 'Owner cash second direct expense',
            'account_type': 'expense', 'company_ids': [Command.set(self.company.ids)],
        })
        bank_cash = self.bank.default_account_id
        move = self._posted_manual_cash_move([
            (self.expense, 40), (other_expense, 60), (bank_cash, -100),
        ])
        liquidity = move.line_ids.filtered(lambda line: line.account_id == bank_cash)
        expense_lines = move.line_ids - liquidity

        result = self.report._owner_cash(self.company, '2026-06-01', '2026-06-30', [])
        self.assertTrue(result['coverage_complete'], result['excluded'])
        self.assertEqual(result['liquidity_totals'], {liquidity.id: Decimal('100')})
        self.assertEqual(len(result['events']), 2)
        self.assertEqual({(row['source_model'], row['source_id'], row['payment_line_id'],
                           row['classification']) for row in result['events']}, {
            ('account.move', move.id, liquidity.id, 'operating_account'),
        })
        self.assertEqual({row['line_id']: (row['account_id'], row['amount'])
                          for row in result['events']}, {
            line.id: (line.account_id.id, Decimal(str(line.balance))) for line in expense_lines
        })

    def test_manual_cash_transfer_mixed_with_expense_remains_unproven(self):
        till = self.accounts.create({
            'code': '959193', 'name': 'Owner cash custody till',
            'account_type': 'asset_cash', 'company_ids': [Command.set(self.company.ids)],
        })
        self._posted_manual_cash_move([
            (self.expense, 40), (till, 60), (self.bank.default_account_id, -100),
        ])
        result = self.report._owner_cash(self.company, '2026-06-01', '2026-06-30', [])
        self.assertFalse(result['coverage_complete'])
        self.assertEqual(result['liquidity_totals'], {})
        self.assertEqual(result['events'], [])
        self.assertEqual(result['excluded'].get('unproven_liquidity_outflow'), 1)

    def test_manual_transfer_with_two_exact_pairs_is_not_a_payment(self):
        cash_accounts = self.accounts.create([{
            'code': str(code), 'name': name, 'account_type': 'asset_cash',
            'company_ids': [Command.set(self.company.ids)],
        } for code, name in (
            (959193, 'Owner cash transit'), (959194, 'Owner cash custody'),
            (959195, 'Owner cash collection'),
        )])
        transit, custody, collection = cash_accounts
        self._posted_manual_cash_move([
            (self.bank.default_account_id, -40), (transit, -60),
            (custody, 60), (collection, 40),
        ])
        result = self.report._owner_cash(self.company, '2026-06-01', '2026-06-30', [])
        self.assertTrue(result['coverage_complete'], result['excluded'])
        self.assertEqual(result['liquidity_totals'], {})
        self.assertEqual(result['events'], [])
        self.assertEqual(result['excluded'].get('proven_internal_transfer'), 2)

    def test_opening_advance_reclass_is_not_a_paid_advance(self):
        loan = self.env['account.account'].with_company(self.company).create({
            'code': '959190', 'name': 'Owner cash advances',
            'account_type': 'asset_receivable', 'reconcile': True,
            'company_ids': [Command.set(self.company.ids)],
        })
        clearing = self.env['account.account'].with_company(self.company).create({
            'code': '959191', 'name': 'Owner cash advance clearing',
            'account_type': 'asset_cash',
            'company_ids': [Command.set(self.company.ids)],
        })
        transfer = self.env['account.journal'].with_company(self.company).create({
            'name': 'Owner cash advance transfer', 'code': 'OAT', 'type': 'cash',
            'company_id': self.company.id, 'default_account_id': clearing.id,
        })
        if 'baseer_loan_account_id' in self.company._fields:
            self.company.write({'baseer_loan_account_id': loan.id})
        partner = self.env['res.partner'].with_company(self.company).create({
            'name': 'Owner cash advance partner',
            'property_account_receivable_id': loan.id,
        })
        close = self.env['account.move'].with_company(self.company).create({
            'move_type': 'entry', 'journal_id': self.bank.id, 'date': '2026-06-20',
            'ref': 'Opening reclass without cash movement',
            'line_ids': [
                Command.create({'name': 'Clearing', 'account_id': clearing.id, 'debit': 2000}),
                Command.create({'name': 'Close legacy', 'account_id': loan.id, 'credit': 2000,
                                'partner_id': partner.id}),
            ],
        })
        close.action_post()
        issue = self.env['account.move'].with_company(self.company).create({
            'move_type': 'entry', 'journal_id': transfer.id, 'date': '2026-06-20',
            'ref': 'Imported opening advance, not a new disbursement',
            'line_ids': [
                Command.create({'name': 'Imported advance', 'account_id': loan.id, 'debit': 2000,
                                'partner_id': partner.id}),
                Command.create({'name': 'Clearing', 'account_id': clearing.id, 'credit': 2000,
                                'partner_id': partner.id}),
            ],
        })
        issue.action_post()
        result = self.report._owner_cash(self.company, '2026-06-01', '2026-06-30', [])
        self.assertFalse(any(row['payment_move_id'] in (close.id, issue.id) for row in result['events']))
        self.assertFalse(any(row.get('classification') == 'employee_advance'
                             and row['amount'] == Decimal('2000') for row in result['events']))
        self.assertEqual(result['excluded'].get('proven_noncash_advance_reclass', 0), 1)
        self.assertTrue(result['coverage_complete'])

    def test_native_vendor_payment_with_product_stays_unconfirmed(self):
        line = self._posted_bill_line()
        bill = line.move_id
        self.method.payment_account_id = self.bank.default_account_id
        wizard = self.env['account.payment.register'].with_context(
            active_model='account.move', active_ids=bill.ids,
        ).create({
            'journal_id': self.bank.id,
            'payment_method_line_id': self.method.id,
            'amount': 20,
            'payment_date': '2026-06-20',
            'installments_mode': 'full',
            'payment_difference_handling': 'open',
        })
        payment = wizard._create_payments()
        liquidity = payment.move_id.line_ids.filtered(
            lambda row: row.account_id == self.bank.default_account_id,
        )
        self.assertEqual(len(liquidity), 1)
        result = self.report._owner_cash(
            self.company, '2026-06-01', '2026-06-30', [],
        )
        self.assertTrue(result['coverage_complete'])
        self.assertEqual(result['liquidity_totals'], {liquidity.id: Decimal('20.00')})
        self.assertEqual(len(result['events']), 1)
        event = result['events'][0]
        self.assertEqual(event['line_id'], line.id)
        self.assertEqual(event['classification'], 'unconfirmed_bill_classification')
        self.assertEqual(event['link_status'], 'unconfirmed')
        self.assertNotIn('category_path', event)

    def test_native_vendor_payment_preserves_odoos_allocated_tax_rounding(self):
        self.company.tax_calculation_rounding_method = 'round_globally'
        taxes = self.env['account.tax'].create([{
            'name': f'Owner cash included tax {index}',
            'company_id': self.company.id,
            'type_tax_use': 'purchase',
            'amount': 10,
            'price_include_override': 'tax_included',
        } for index in (1, 2)])
        taxes.invoice_repartition_line_ids.filtered(
            lambda line: line.repartition_type == 'tax',
        ).account_id = self.outstanding
        bill = self.env['account.move'].with_company(self.company).create({
            'move_type': 'in_invoice',
            'partner_id': self.partner.id,
            'journal_id': self.purchase.id,
            'invoice_date': '2026-06-18',
            'invoice_line_ids': [Command.create({
                'name': 'Vendor charge including taxes',
                'price_unit': 100,
                'account_id': self.expense.id,
                'tax_ids': [Command.set(taxes.ids)],
            })],
        })
        bill.action_post()
        bases, _tax_lines = bill._get_rounded_base_and_tax_lines()
        self.assertEqual(bases[0]['tax_details']['delta_total_excluded'], 0.01)
        self.assertEqual(bill.invoice_line_ids.balance, 83.34)

        self.method.payment_account_id = self.bank.default_account_id
        payment = self.env['account.payment.register'].with_context(
            active_model=bill._name, active_ids=bill.ids,
        ).create({
            'journal_id': self.bank.id,
            'payment_method_line_id': self.method.id,
            'payment_date': '2026-06-20',
        })._create_payments()
        liquidity = payment.move_id.line_ids.filtered(
            lambda line: line.account_id == self.bank.default_account_id,
        )
        result = self.report._owner_cash(self.company, '2026-06-01', '2026-06-30', [])
        self.assertTrue(result['coverage_complete'])
        self.assertEqual(result['liquidity_totals'], {liquidity.id: Decimal('100.00')})
        self.assertEqual(len(result['events']), 1)
        self.assertEqual(result['events'][0]['amount'], Decimal('100.00'))
        self.assertEqual(result['events'][0]['line_id'], bill.invoice_line_ids.id)

    def test_fully_paid_vendor_bill_with_credit_keeps_signed_detail_and_cash(self):
        bill = self.env['account.move'].with_company(self.company).create({
            'move_type': 'in_invoice',
            'partner_id': self.partner.id,
            'journal_id': self.purchase.id,
            'invoice_date': '2026-06-18',
            'invoice_line_ids': [
                Command.create({
                    'name': name, 'price_unit': price, 'account_id': self.expense.id,
                    'tax_ids': [Command.clear()],
                })
                for name, price in [('Expense', 492.17), ('Invoice credit', -0.17)]
            ],
        })
        bill.action_post()
        self.method.payment_account_id = self.bank.default_account_id
        payment = self.env['account.payment.register'].with_context(
            active_model=bill._name, active_ids=bill.ids,
        ).create({
            'journal_id': self.bank.id,
            'payment_method_line_id': self.method.id,
            'payment_date': '2026-06-20',
        })._create_payments()
        liquidity = payment.move_id.line_ids.filtered(
            lambda line: line.account_id == self.bank.default_account_id,
        )
        filters = {'company_id': self.company.id, 'date_from': '2026-06-01',
                   'date_to': '2026-06-30', 'journal_ids': []}
        cash = self.report._owner_cash(self.company, filters['date_from'], filters['date_to'], [])
        self.assertTrue(cash['coverage_complete'])
        self.assertEqual(cash['liquidity_totals'], {liquidity.id: Decimal('492.00')})
        self.assertEqual({event['line_id']: event['amount'] for event in cash['events']}, {
            bill.invoice_line_ids.filtered(lambda line: line.price_unit > 0).id: Decimal('492.17'),
            bill.invoice_line_ids.filtered(lambda line: line.price_unit < 0).id: Decimal('-0.17'),
        })
        self.assertEqual({event['classification'] for event in cash['events']},
                         {'unconfirmed_bill_classification'})

        period = self.report.get_owner_snapshot(filters)['periods'][0]
        row_key = 'outflow:unconfirmed_bill_classification'
        detail = self.report.get_owner_details(filters, row_key, period['key'], period['revision'])
        self.assertFalse(detail['changed'])
        self.assertEqual(detail['total_count'], 2)
        formatter = self.env['baseer.profit.loss.report']._format_money
        self.assertEqual(detail['amount'], formatter(Decimal('492.00'), self.company.currency_id))
        credit = next(row for row in detail['events'] if row['negative'])
        self.assertEqual(credit['amount'], formatter(Decimal('-0.17'), self.company.currency_id))
        source = self.report.action_owner_source(filters, row_key, period['key'], period['revision'],
                                                 credit['event_key'])
        self.assertEqual((source['res_model'], source['res_id']), (payment._name, payment.id))

    def test_native_read_facts_keep_events_and_coverage_identical_to_default(self):
        line = self._posted_bill_line()
        bill = line.move_id
        self.method.payment_account_id = self.bank.default_account_id
        other_line = self._posted_bill_line(self.category_leaf_two)
        other_bill = other_line.move_id

        def pay(move, day):
            return self.env['account.payment.register'].with_context(
                active_model='account.move', active_ids=move.ids,
            ).create({
                'journal_id': self.bank.id,
                'payment_method_line_id': self.method.id,
                'amount': move.amount_total,
                'payment_date': day,
                'installments_mode': 'full',
                'payment_difference_handling': 'open',
            })._create_payments()

        payment = pay(bill, '2026-06-20')
        other_payment = pay(other_bill, '2026-06-21')

        def collect(read_facts, prefetch_bills):
            sections = {key: {} for key in (
                'income', 'income_other', 'expense_direct_cost', 'expense',
                'expense_depreciation', 'expense_other',
            )}
            excluded = Counter()
            self.report._native_payment_outflows(
                self.company, '2026-06-01', '2026-06-30', [], sections, excluded,
                read_facts=read_facts, prefetch_bills=prefetch_bills,
            )
            events = [event for section in sections.values()
                      for entry in section.values() for event in entry['events']]
            return events, dict(excluded), self.report._coverage_complete(excluded)

        self.env.invalidate_all()
        baseline = collect(None, False)
        original = type(bill).with_prefetch
        hints = []

        def captured(records, prefetch_ids=None):
            if (records._name == 'account.move' and len(records) == 1
                    and records.ids[0] in (bill.id, other_bill.id)
                    and prefetch_ids and {int(item) for item in prefetch_ids}
                    == {bill.id, other_bill.id}):
                hints.append((records.ids[0], tuple(prefetch_ids)))
            return original(records, prefetch_ids)

        with patch.object(type(bill), 'with_prefetch', new=captured):
            self.env.invalidate_all()
            hinted = collect(None, True)
        self.env.invalidate_all()
        memoized = collect({}, True)
        self.assertEqual(hinted, baseline)
        self.assertEqual(memoized, baseline)
        self.assertEqual({hint[0] for hint in hints}, {bill.id, other_bill.id})
        self.assertTrue(all(len(hint[1]) <= 1000 for hint in hints))
        self.assertEqual({event['source_id'] for event in memoized[0]},
                         {payment.id, other_payment.id})

    def test_record_many_read_facts_keep_default_empty_failure_and_environment_contracts(self):
        """Final native recording may reuse only a successful same-env proof."""
        def sections():
            return {key: {} for key in (
                'income', 'income_other', 'expense_direct_cost', 'expense',
                'expense_depreciation', 'expense_other',
            )}

        original = type(self.expense).check_access
        calls = []
        depth = 0

        def counted(records, operation):
            nonlocal depth
            outer = depth == 0
            depth += 1
            try:
                if outer:
                    calls.append((records.env, tuple(records.ids), operation))
                return original(records, operation)
            finally:
                depth -= 1

        with patch.object(type(self.expense), 'check_access', new=counted):
            # No facts preserves the original check on every record call.
            self.report._record(sections(), 'expense', self.expense, Decimal('1'), 'native')
            self.report._record(sections(), 'expense', self.expense, Decimal('1'), 'native')
            self.assertEqual(len(calls), 2)

            calls.clear()
            facts = {}
            self.report._record(
                sections(), 'expense', self.expense, Decimal('1'), 'native', read_facts=facts)
            self.report._record(
                sections(), 'expense', self.expense, Decimal('1'), 'native', read_facts=facts)
            # A foreign account is re-browsed in the current report env.
            contextual = self.expense.with_context(baseer_owner_record_probe='other-env')
            self.report._record(
                sections(), 'expense', contextual, Decimal('1'), 'native', read_facts=facts)
            # `_record_many` deliberately re-browses in its own report env, so
            # a foreign account record alone remains the same successful fact.
            self.assertEqual(len(calls), 1)
            other_report = self.report.with_context(baseer_owner_record_probe='other-env')
            other_report._record(
                sections(), 'expense', self.expense, Decimal('1'), 'native', read_facts=facts)
            self.assertEqual(len(calls), 2)
            self.assertEqual(
                {id(call[0]) for call in calls},
                {id(self.report.env), id(other_report.env)},
            )
            # Empty entries retain the legacy model-level check rather than
            # silently entering the memoized nonempty path.
            self.report._record_many(sections(), [], read_facts=facts)
            self.assertEqual(calls[-1][1:], ((), 'read'))
            self.assertIs(calls[-1][0], self.report.env)

        facts = {}
        failed = {'once': True}

        def fails_once(records, operation):
            if self.expense.id in records.ids and failed['once']:
                failed['once'] = False
                raise AccessError('deliberate record proof failure')
            return original(records, operation)

        with patch.object(type(self.expense), 'check_access', new=fails_once):
            with self.assertRaises(AccessError):
                self.report._record(
                    sections(), 'expense', self.expense, Decimal('1'), 'native', read_facts=facts)
            self.report._record(
                sections(), 'expense', self.expense, Decimal('1'), 'native', read_facts=facts)
        key = (self.report.env, 'account.account', 'read')
        self.assertEqual(facts[key], {self.expense.id})

    def test_native_bill_prefetch_hidden_peer_falls_back_then_reachable_peer_denies(self):
        """A hidden sibling is never an early permission bypass or silent skip."""
        first_line = self._posted_bill_line()
        second_line = self._posted_bill_line(self.category_leaf_two)
        self.method.payment_account_id = self.bank.default_account_id
        other_bank = self.env['account.journal'].with_company(self.company).create({
            'name': 'Owner cash alternate bank',
            'code': 'OCA',
            'type': 'bank',
            'company_id': self.company.id,
        })
        other_method = other_bank.outbound_payment_method_line_ids.filtered(
            lambda line: line.payment_method_id.code == 'manual',
        )[:1]
        self.assertTrue(other_bank.default_account_id and other_method)
        other_method.payment_account_id = other_bank.default_account_id

        def pay(move, day, journal, method):
            return self.env['account.payment.register'].with_context(
                active_model='account.move', active_ids=move.ids,
            ).create({
                'journal_id': journal.id,
                'payment_method_line_id': method.id,
                'amount': move.amount_total,
                'payment_date': day,
                'installments_mode': 'full',
                'payment_difference_handling': 'open',
            })._create_payments()

        first_payment = pay(first_line.move_id, '2026-06-20', self.bank, self.method)
        second_payment = pay(second_line.move_id, '2026-06-21', other_bank, other_method)
        self.assertLess(first_payment.id, second_payment.id)
        reader = self._reader()
        secured = self.report.with_user(reader).with_context(
            allowed_company_ids=self.company.ids,
        )
        rule = self.env['ir.rule'].create({
            'name': 'Owner native prefetch hidden later bill',
            'model_id': self.env['ir.model']._get('account.move').id,
            'domain_force': "[('id', '!=', %s)]" % second_line.move_id.id,
        })

        def collect(journal_ids, claimed=frozenset()):
            sections = {key: {} for key in (
                'income', 'income_other', 'expense_direct_cost', 'expense',
                'expense_depreciation', 'expense_other',
            )}
            excluded = Counter()
            secured._native_payment_outflows(
                self.company, '2026-06-01', '2026-06-30', journal_ids, sections, excluded,
                claimed_payment_ids=claimed, read_facts={}, prefetch_bills=True,
            )
            events = [event for section in sections.values()
                      for entry in section.values() for event in entry['events']]
            return events, dict(excluded)

        try:
            rule.flush_recordset()
            secured.env.invalidate_all()
            # The peer entered the native census, but its different journal is
            # skipped at the original journal guard before the bill guard.
            # Its hidden bill must make the first bill fall back, not fail.
            events, excluded = collect([self.bank.id])
            self.assertEqual({event['source_id'] for event in events}, {first_payment.id})
            self.assertEqual(
                {key: value for key, value in excluded.items() if value},
                {'unconfirmed_payment_link': 1},
            )

            secured.env.invalidate_all()
            with self.assertRaises(AccessError):
                collect([])

            # The current bill still uses the original scalar check before
            # its lazy hint; no cached peer can make it visible.
            rule.write({
                'domain_force': "[('id', '!=', %s)]" % first_line.move_id.id,
            })
            secured.env.invalidate_all()
            with self.assertRaises(AccessError):
                collect([self.bank.id])
        finally:
            rule.unlink()
            secured.env.invalidate_all()

    def test_owner_cash_fresh_invocation_does_not_reuse_revoked_read_access(self):
        line = self._posted_bill_line()
        bill = line.move_id
        self.method.payment_account_id = self.bank.default_account_id
        payment = self.env['account.payment.register'].with_context(
            active_model='account.move', active_ids=bill.ids,
        ).create({
            'journal_id': self.bank.id,
            'payment_method_line_id': self.method.id,
            'amount': bill.amount_total,
            'payment_date': '2026-06-20',
            'installments_mode': 'full',
            'payment_difference_handling': 'open',
        })._create_payments()
        reader = self._reader()
        secured = self.report.with_user(reader).with_context(
            allowed_company_ids=self.company.ids,
        )
        self.assertTrue(secured._owner_cash(
            self.company, '2026-06-01', '2026-06-30', [])['coverage_complete'])

        targets = (
            ('account.account', self.bank.default_account_id.id),
            ('account.move', payment.move_id.id),
            ('account.journal', self.bank.id),
        )
        for model, record_id in targets:
            rule = self.env['ir.rule'].create({
                'name': 'Owner read-facts fresh %s' % model,
                'model_id': self.env['ir.model']._get(model).id,
                'domain_force': "[('id', '!=', %s)]" % record_id,
            })
            try:
                rule.flush_recordset()
                secured.env.invalidate_all()
                with self.assertRaises(AccessError):
                    secured._owner_cash(self.company, '2026-06-01', '2026-06-30', [])
            finally:
                rule.unlink()
                secured.env.invalidate_all()

    def test_native_raw_identity_mismatch_fails_before_read_facts_acl(self):
        line = self._posted_bill_line()
        bill = line.move_id
        self.method.payment_account_id = self.bank.default_account_id
        payment = self.env['account.payment.register'].with_context(
            active_model='account.move', active_ids=bill.ids,
        ).create({
            'journal_id': self.bank.id,
            'payment_method_line_id': self.method.id,
            'amount': bill.amount_total,
            'payment_date': '2026-06-20',
            'installments_mode': 'full',
            'payment_difference_handling': 'open',
        })._create_payments()
        payable = payment.move_id.line_ids.filtered(
            lambda row: row.account_id == self.payable,
        )
        partials = payable.matched_credit_ids
        cache = self.report._native_payment_identity_census(payment)
        key = ('account_partial_reconcile', 'debit_move_id', payable.id)
        damaged = {'ids': dict(cache['ids']), 'partial_edges': dict(cache['partial_edges'])}
        damaged['ids'][key] = set()
        calls = []
        original = type(self.report)._owner_check_read

        def counted(instance, records, read_facts=None):
            calls.append(records)
            return original(instance, records, read_facts)

        with patch.object(type(self.report), '_owner_check_read', new=counted):
            with self.assertRaises(AccessError):
                self.report._native_payment_cached_visible(
                    damaged, *key, partials, read_facts={})
        self.assertEqual(calls, [])

    def test_hidden_product_category_fails_closed(self):
        line = self._posted_bill_line()
        reader = self._reader()
        secured = self.report.with_user(reader).with_context(
            allowed_company_ids=self.company.ids,
        )
        rule = self.env['ir.rule'].create({
            'name': 'Owner cash hide classified category',
            'model_id': self.env['ir.model']._get('product.category').id,
            'domain_force': "[('id', '!=', %s)]" % self.category_leaf.id,
        })
        try:
            rule.flush_recordset()
            with self.assertRaises(AccessError):
                secured._owner_cash_classification(line, self.company)
        finally:
            rule.unlink()

    def test_read_facts_are_isolated_by_real_odoo_environment_context_user_and_company(self):
        account = self.bank.default_account_id
        reader = self._reader()
        facts, calls = {}, []
        depth = 0
        original = type(account).check_access

        def counted(records, operation):
            # Odoo's real ``check_access`` may call this model hook again while
            # evaluating its own rules.  Count only the outer call emitted by
            # ``_owner_check_read``; the original ACL path still executes.
            nonlocal depth
            outer = depth == 0
            depth += 1
            try:
                if outer:
                    calls.append((records.env, records.ids, operation))
                return original(records, operation)
            finally:
                depth -= 1

        base = account
        context = account.with_context(baseer_owner_read_probe='context')
        user = account.with_user(reader).with_context(allowed_company_ids=self.company.ids)
        company = account.with_context(
            allowed_company_ids=self.company.ids,
            force_company=self.company.id,
            baseer_owner_read_probe='company',
        )
        with patch.object(type(account), 'check_access', new=counted):
            self.report._owner_check_read(base, facts)
            self.report._owner_check_read(base, facts)
            self.report._owner_check_read(context, facts)
            self.report._owner_check_read(user, facts)
            self.report._owner_check_read(company, facts)
        self.assertEqual(len(calls), 4)
        self.assertEqual({call[2] for call in calls}, {'read'})
        self.assertEqual({id(call[0]) for call in calls}, {
            id(base.env), id(context.env), id(user.env), id(company.env),
        })

    def test_hidden_statement_source_fails_closed(self):
        statement = self._statement()
        reader = self._reader()
        secured = self.report.with_user(reader).with_context(
            allowed_company_ids=self.company.ids,
        )
        rule = self.env['ir.rule'].create({
            'name': 'Owner cash hide statement source',
            'model_id': self.env['ir.model']._get('account.bank.statement.line').id,
            'domain_force': "[('id', '!=', %s)]" % statement.id,
        })
        try:
            rule.flush_recordset()
            with self.assertRaises(AccessError):
                secured._owner_cash(self.company, '2026-06-01', '2026-06-30', [])
        finally:
            rule.unlink()


@tagged('post_install', '-at_install', 'operations_owner_access_perf')
class TestOwnerReadFacts(TransactionCase):
    """Small contract tests for the request-local owner read proof memo."""

    class _Records:
        def __init__(self, env, model, ids, calls, failures=None):
            self.env = env
            self._name = model
            self.ids = list(ids)
            self.calls = calls
            self.failures = failures if failures is not None else {}

        def __bool__(self):
            return bool(self.ids)

        def browse(self, ids):
            return self.__class__(self.env, self._name, ids, self.calls, self.failures)

        def check_access(self, operation):
            key = (self.env, self._name, operation, tuple(self.ids))
            self.calls.append(key)
            if self.failures.get(key):
                self.failures[key] -= 1
                raise AccessError('deliberate failed read proof')

    def setUp(self):
        super().setUp()
        self.report = self.env['baseer.operations.report']

    def test_read_facts_are_exact_environment_model_and_identity(self):
        calls, facts = [], {}
        first_env, second_env = object(), object()
        first = self._Records(first_env, 'account.move', [7], calls)
        same = self._Records(first_env, 'account.move', [7], calls)
        other_model = self._Records(first_env, 'account.payment', [7], calls)
        other_environment = self._Records(second_env, 'account.move', [7], calls)

        for records in (first, same, other_model, other_environment):
            self.report._owner_check_read(records, facts)

        self.assertEqual(len(calls), 3)
        self.assertEqual(calls[0][1:3], ('account.move', 'read'))
        self.assertEqual(calls[1][1:3], ('account.payment', 'read'))
        self.assertIs(calls[2][0], second_env)

    def test_read_facts_never_cache_empty_default_or_failed_batch(self):
        calls, facts = [], {}
        env = object()
        failed_key = (env, 'account.move', 'read', (3, 4))
        failures = {failed_key: 1}
        failed = self._Records(env, 'account.move', [3, 4], calls, failures)
        with self.assertRaises(AccessError):
            self.report._owner_check_read(failed, facts)
        self.assertEqual(next(iter(facts.values())), set())
        self.report._owner_check_read(failed, facts)
        self.report._owner_check_read(failed, facts)
        self.assertEqual([call[3] for call in calls], [(3, 4), (3, 4)])

        empty = self._Records(env, 'account.journal', [], calls)
        self.report._owner_check_read(empty, facts)
        self.report._owner_check_read(empty, facts)
        default = self._Records(env, 'account.account', [9], calls)
        self.report._owner_check_read(default)
        self.report._owner_check_read(default)
        self.assertEqual([call[3] for call in calls[-4:]], [(), (), (9,), (9,)])
