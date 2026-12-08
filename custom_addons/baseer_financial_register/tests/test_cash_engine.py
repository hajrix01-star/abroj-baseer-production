from decimal import Decimal
from unittest.mock import patch

from odoo import Command
from odoo.exceptions import AccessError, UserError
from odoo.fields import Domain
from odoo.tests import TransactionCase, tagged
from odoo.tools import OrderedSet


@tagged('post_install', '-at_install')
class BaseerFinancialRegisterCashEngineCase(TransactionCase):
    def test_cash_snapshot_preserves_posted_source_moves_and_exact_totals(self):
        company = self.env['res.company'].create({
            'name': 'Register cash test company',
            'currency_id': self.env.ref('base.SAR').id,
        })
        self.env.user.write({'company_ids': [Command.link(company.id)]})
        env = self.env['account.move'].with_context(allowed_company_ids=company.ids).env
        bank, cash, equity, income, expense = env['account.account'].create([
            {'code': code, 'name': name, 'account_type': kind, 'company_ids': [Command.set(company.ids)]}
            for code, name, kind in [
                ('100110', 'Register bank', 'asset_cash'),
                ('100120', 'Register cash', 'asset_cash'),
                ('300100', 'Register opening', 'equity'),
                ('400100', 'Register sales', 'income'),
                ('500100', 'Register costs', 'expense'),
            ]
        ])
        journal = env['account.journal'].create({
            'name': 'Register cash test journal', 'code': 'RCE', 'type': 'general', 'company_id': company.id,
        })

        def entry(day, debit, credit, amount, posted=True):
            move = env['account.move'].create({
                'company_id': company.id, 'journal_id': journal.id, 'date': day,
                'line_ids': [
                    Command.create({'account_id': debit.id, 'debit': amount}),
                    Command.create({'account_id': credit.id, 'credit': amount}),
                ],
            })
            if posted:
                move._post(soft=False)
            return move

        entry('2041-03-31', bank, equity, 100)
        receipt = entry('2041-04-04', bank, income, 40)
        payment = entry('2041-04-12', expense, bank, 15)
        entry('2041-04-18', cash, bank, 10)
        entry('2041-04-25', bank, income, 200, posted=False)

        def post_lines(day, lines):
            move = env['account.move'].create({
                'company_id': company.id, 'journal_id': journal.id, 'date': day,
                'line_ids': [Command.create(dict(values, account_id=account.id)) for account, values in lines],
            })
            move._post(soft=False)
            return move

        noncash = post_lines('2041-04-14', [
            (bank, {'debit': 0, 'credit': 0}),
            (expense, {'debit': 7}),
            (income, {'credit': 7}),
        ])
        self.assertEqual(noncash.line_ids.filtered(lambda line: line.account_id == bank).mapped('balance'), [0])
        offsetting_cash = post_lines('2041-04-16', [
            (bank, {'debit': 12}), (cash, {'credit': 12}),
            (expense, {'debit': 12}), (income, {'credit': 12}),
        ])

        accountant = env['res.users'].with_context(no_reset_password=True).create({
            'name': 'Register cash accountant', 'login': 'register_cash_engine_accountant',
            'company_id': company.id, 'company_ids': [Command.set(company.ids)],
            'group_ids': [Command.set(self.env.ref('account.group_account_manager').ids)],
        })
        register = env['account.move'].with_user(accountant)
        month, actual_company, payload, rows = register._register_cash_snapshot('2041-04')
        self.assertEqual(month, '2041-04')
        self.assertEqual(actual_company.id, company.id)
        self.assertEqual(rows, {
            receipt.id: {'receipts': Decimal('40'), 'payments': Decimal('0'), 'net': Decimal('40')},
            payment.id: {'receipts': Decimal('0'), 'payments': Decimal('-15'), 'net': Decimal('-15')},
            offsetting_cash.id: {'receipts': Decimal('12'), 'payments': Decimal('-12'), 'net': Decimal('0')},
        })
        expected_totals = {
            'opening_cash_balance': '100.00', 'receipts': '52.00', 'payments': '-27.00',
            'actual_net_movement': '25.00', 'closing_cash_balance': '125.00', 'balance_check': '0.00',
        }
        totals = payload['meta']['exact_totals']
        self.assertEqual({key: totals[key] for key in expected_totals}, expected_totals)

        action = register.action_open_register_cash('2041-04')
        scoped = register.with_context(action['context'])
        action_domain = Domain(action['domain'])
        self.assertEqual(set(scoped.search(action_domain).ids), set(rows))

        visible = scoped._search_register_cash_visible('in', OrderedSet([True]))
        self.assertEqual(set(scoped.search(visible).ids), set(rows))
        with self.assertRaisesRegex(UserError, 'Choose a valid cash movement filter'):
            scoped._search_register_cash_visible('in', OrderedSet([1]))

        for search, expected in (
            (scoped._search_register_cash_receipts, {receipt.id, offsetting_cash.id}),
            (scoped._search_register_cash_payments, {payment.id, offsetting_cash.id}),
        ):
            nonzero = search('not in', OrderedSet([0]))
            self.assertEqual(set(scoped.search(action_domain & nonzero).ids), expected)

        # A valid action must surface a cash-engine failure rather than a rejected domain.
        with patch.object(type(scoped), '_register_cash_snapshot', side_effect=UserError('Cash calculation failed')):
            with self.assertRaisesRegex(UserError, 'Cash calculation failed'):
                scoped.search(action_domain)

        branch_manager = env['res.users'].with_context(no_reset_password=True).create({
            'name': 'Register cash branch manager', 'login': 'register_cash_engine_branch_manager',
            'company_id': company.id, 'company_ids': [Command.set(company.ids)],
            'baseer_access_role': 'cashier',
        })
        with self.assertRaises(AccessError):
            register.with_user(branch_manager)._register_cash_snapshot('2041-04')
