from pathlib import Path
from xml.etree import ElementTree

from odoo import Command
from odoo.exceptions import AccessError, ValidationError
from odoo.tests.common import TransactionCase, tagged


@tagged('post_install', '-at_install')

def without_delivery_apps(report):
    dashboard = dict(report['dashboard'])
    dashboard.pop('delivery_apps', None)
    return {**report, 'dashboard': dashboard}


class TestFinancialDashboard(TransactionCase):
    def test_financial_dashboard_is_a_distinct_finance_dashboard(self):
        dashboard = self.env.ref('baseer_financial_dashboard.dashboard_financial_performance')
        self.assertEqual(dashboard.baseer_dashboard_kind, 'financial_dashboard')
        self.assertEqual(
            dashboard.dashboard_group_id,
            self.env.ref('spreadsheet_dashboard.spreadsheet_dashboard_group_finance'),
        )

    def test_dashboard_contract_keeps_reports_and_tabs_separate(self):
        module = Path(__file__).resolve().parents[1]
        manifest = (module / '__manifest__.py').read_text(encoding='utf-8')
        template = ElementTree.parse(module / 'static/src/financial_dashboard.xml')
        source = (module / 'static/src/financial_dashboard.js').read_text(encoding='utf-8')
        self.assertIn("'baseer_profit_loss_report'", manifest)
        self.assertIn("'baseer_operations_report'", manifest)
        self.assertIn('role="tablist"', (module / 'static/src/financial_dashboard.xml').read_text(encoding='utf-8'))
        self.assertIn('role="tabpanel"', (module / 'static/src/financial_dashboard.xml').read_text(encoding='utf-8'))
        self.assertEqual(template.getroot().tag, 'templates')
        self.assertIn('IsolatedFinancialProfitLoss', source)
        self.assertIn('SalesPaymentsDashboard', source)
        self.assertIn('t-component="activeComponent"', (module / 'static/src/financial_dashboard.xml').read_text(encoding='utf-8'))

    def test_sales_payments_dashboard_uses_the_isolated_source_and_export(self):
        module = Path(__file__).resolve().parents[1]
        source = (module / 'static/src/financial_sales_payments.js').read_text(encoding='utf-8')
        template = (module / 'static/src/financial_dashboard.xml').read_text(encoding='utf-8')
        self.assertIn('extends BaseerOperationsPreview', source)
        self.assertIn('baseer.financial.dashboard.operations', source)
        self.assertIn('/baseer/financial-dashboard/export', source)
        self.assertIn('t-inherit="baseer_operations_report.Preview"', template)
        self.assertIn('t-inherit-mode="primary"', template)
        self.assertIn('t-set="salesDashboardData"', template)
        self.assertNotIn('t-set="dashboard"', template)
        self.assertIn('data-owner-row', template)
        self.assertIn('hasUnclassifiedOutflows', template)

    def test_dashboard_integration_preserves_existing_dashboard_boundaries(self):
        module = Path(__file__).resolve().parents[1]
        integration = (module / 'static/src/financial_dashboard.xml').read_text(encoding='utf-8')
        # Finance guards wrap rather than overwrite the shared nodes. This
        # survives later extension replacement regardless of asset order.
        # Five replacements protect the shared dashboard nodes; the sixth is
        # the primary-inherited sales canvas used only by this dashboard.
        self.assertEqual(integration.count('position="replace"'), 6)
        self.assertEqual(integration.count('<t t-if="!isBaseerFinancialDashboard">'), 5)
        self.assertEqual(integration.count('!isBaseerProcurementOperationsDashboard'), 5)

    def test_projection_matches_report_without_overriding_it(self):
        company = self.env.company
        account_model = self.env['account.account'].with_company(company)
        def find_or_create(kind, code):
            return account_model.search([('company_ids', 'in', company.id), ('account_type', '=', kind)], limit=1) or account_model.create({
                'code': code, 'name': 'Financial dashboard test ' + kind, 'account_type': kind,
                'company_ids': [Command.set(company.ids)],
            })
        income = find_or_create('income', '959011')
        other = find_or_create('income_other', '959012')
        expense = find_or_create('expense', '959013')
        balance = account_model.search([('company_ids', 'in', company.id), ('account_type', '=', 'asset_current'), ('reconcile', '=', False)], limit=1)
        journal = self.env['account.journal'].search([('company_id', '=', company.id), ('type', '=', 'general')], limit=1)
        self.assertTrue(income and other and expense and balance and journal)
        for account, amount in ((income, 120), (income, -20), (other, 7), (expense, -30)):
            credit = max(amount, 0)
            debit = max(-amount, 0)
            move = self.env['account.move'].with_company(company).create({
                'date': '2041-05-10', 'journal_id': journal.id, 'move_type': 'entry',
                'line_ids': [
                    Command.create({'name': 'P&L', 'account_id': account.id, 'debit': debit, 'credit': credit}),
                    Command.create({'name': 'balance', 'account_id': balance.id, 'debit': credit, 'credit': debit}),
                ],
            })
            move._post(soft=False)
        filters = {'company_id': company.id, 'date_from': '2041-01-01', 'date_to': '2041-12-31', 'journal_ids': [], 'recognition_basis': 'accrual'}
        report = self.env['baseer.profit.loss.report'].get_report(filters)
        result = self.env['baseer.financial.dashboard.report'].get_dashboard_report(filters)
        self.assertEqual(result['rows'], report['rows'])
        self.assertEqual(result['gross_profit'], report['gross_profit'])
        self.assertEqual(result['net_profit'], report['net_profit'])
        self.assertEqual(self.env['baseer.profit.loss.report'].get_report(filters), report)
        cards = {item['key']: item for item in result['dashboard']['cards']}
        self.assertEqual(cards['income']['value']['amount'], '100.00')
        self.assertEqual(cards['gross_margin']['value']['display'], '100.00%')
        self.assertEqual(cards['expense']['value']['amount'], '30.00')
        self.assertEqual(cards['net_income']['value']['amount'], '77.00')
        self.assertEqual(result['dashboard']['waterfall'][3]['amount']['amount'], '7.00')
        empty = self.env['baseer.financial.dashboard.report'].get_dashboard_report({**filters, 'date_from': '2042-01-01', 'date_to': '2042-12-31'})
        self.assertFalse(next(item for item in empty['dashboard']['cards'] if item['key'] == 'gross_margin')['value']['available'])

    def test_projection_rejects_unauthorized_user_and_company(self):
        company = self.env.company
        user = self.env['res.users'].create({
            'name': 'Dashboard employee', 'login': 'isolated-dashboard-employee',
            'group_ids': [Command.set([self.env.ref('base.group_user').id])],
            'company_id': company.id, 'company_ids': [Command.set(company.ids)],
        })
        filters = {'company_id': company.id, 'date_from': '2041-01-01', 'date_to': '2041-12-31', 'journal_ids': [], 'recognition_basis': 'accrual'}
        with self.assertRaises(AccessError):
            self.env['baseer.financial.dashboard.report'].with_user(user).get_dashboard_report(filters)
        foreign = self.env['res.company'].create({'name': 'Dashboard forbidden company'})
        with self.assertRaises(AccessError):
            self.env['baseer.financial.dashboard.report'].with_context(allowed_company_ids=company.ids).get_dashboard_report({**filters, 'company_id': foreign.id})
        journal = self.env['account.journal'].with_company(foreign).create({
            'name': 'Foreign dashboard journal', 'code': 'FDJ', 'type': 'general', 'company_id': foreign.id,
        })
        with self.assertRaises(AccessError):
            self.env['baseer.financial.dashboard.report'].get_dashboard_report({**filters, 'journal_ids': [journal.id]})

    def test_projection_checks_dashboard_audience_company_and_comparison_bound(self):
        company = self.env.company
        dashboard = self.env.ref('baseer_financial_dashboard.dashboard_financial_performance')
        filters = {'company_id': company.id, 'date_from': '2041-01-01', 'date_to': '2041-12-31', 'journal_ids': [], 'recognition_basis': 'accrual'}
        report = self.env['baseer.financial.dashboard.report']
        with self.assertRaises(ValidationError):
            report.get_dashboard_report({**filters, 'comparison': {'kind': 'previous_periods', 'count': 2}})
        dashboard.write({'is_published': False})
        with self.assertRaises(AccessError):
            report.get_dashboard_report(filters)
        dashboard.write({'is_published': True, 'baseer_dashboard_kind': 'sales_summary'})
        with self.assertRaises(AccessError):
            report.get_dashboard_report(filters)
        dashboard.write({'baseer_dashboard_kind': 'financial_dashboard'})
        other = self.env['res.company'].create({'name': 'Dashboard restricted company'})
        dashboard.write({'company_ids': [Command.set(other.ids)]})
        with self.assertRaises(AccessError):
            report.get_dashboard_report(filters)
        dashboard.write({'company_ids': [Command.clear()]})
        accountant = self.env['res.users'].create({
            'name': 'Restricted dashboard accountant', 'login': 'restricted-dashboard-accountant',
            'group_ids': [Command.set([self.env.ref('base.group_user').id, self.env.ref('account.group_account_readonly').id])],
            'company_id': company.id, 'company_ids': [Command.set(company.ids)],
        })
        dashboard.write({'group_ids': [Command.set(self.env.ref('base.group_system').ids)]})
        with self.assertRaises(AccessError):
            report.with_user(accountant).get_dashboard_report(filters)

    def test_authorized_accountant_reads_permitted_posted_entries(self):
        company = self.env.company
        accountant = self.env['res.users'].create({
            'name': 'Financial dashboard accountant', 'login': 'financial-dashboard-allowed-accountant',
            'group_ids': [Command.set([self.env.ref('base.group_user').id, self.env.ref('account.group_account_readonly').id])],
            'company_id': company.id, 'company_ids': [Command.set(company.ids)],
        })
        accounts = self.env['account.account'].with_company(company)
        income = accounts.search([('company_ids', 'in', company.id), ('account_type', '=', 'income')], limit=1)
        balance = accounts.search([('company_ids', 'in', company.id), ('account_type', '=', 'asset_current'), ('reconcile', '=', False)], limit=1)
        journal = self.env['account.journal'].search([('company_id', '=', company.id), ('type', '=', 'general')], limit=1)
        self.assertTrue(income and balance and journal)
        move = self.env['account.move'].with_company(company).create({
            'date': '2043-02-03', 'journal_id': journal.id, 'move_type': 'entry',
            'line_ids': [
                Command.create({'name': 'Allowed income', 'account_id': income.id, 'credit': 75, 'debit': 0}),
                Command.create({'name': 'Counterpart', 'account_id': balance.id, 'debit': 75, 'credit': 0}),
            ],
        })
        move._post(soft=False)
        filters = {'company_id': company.id, 'date_from': '2043-02-01', 'date_to': '2043-02-28', 'journal_ids': [], 'recognition_basis': 'accrual'}
        context = {'allowed_company_ids': company.ids}
        engine = self.env['baseer.profit.loss.report'].with_user(accountant).with_context(**context)
        projection = self.env['baseer.financial.dashboard.report'].with_user(accountant).with_context(**context)
        expected = engine.get_report(filters)
        actual = projection.get_dashboard_report(filters)
        self.assertEqual(actual['rows'], expected['rows'])
        self.assertEqual(actual['net_profit'], expected['net_profit'])
        cards = {item['key']: item for item in actual['dashboard']['cards']}
        self.assertEqual(cards['income']['value']['amount'], '75.00')

    def test_dashboard_company_limit_applies_to_allowed_multicompany_user(self):
        company = self.env.company
        other = self.env['res.company'].create({'name': 'Dashboard allowed second company'})
        accountant = self.env['res.users'].create({
            'name': 'Multicompany dashboard accountant', 'login': 'financial-dashboard-multicompany',
            'group_ids': [Command.set([self.env.ref('base.group_user').id, self.env.ref('account.group_account_readonly').id])],
            'company_id': company.id, 'company_ids': [Command.set((company | other).ids)],
        })
        dashboard = self.env.ref('baseer_financial_dashboard.dashboard_financial_performance')
        dashboard.write({'company_ids': [Command.set(company.ids)]})
        report = self.env['baseer.financial.dashboard.report'].with_user(accountant).with_context(
            allowed_company_ids=[company.id, other.id],
        )
        filters = {'company_id': company.id, 'date_from': '2043-02-01', 'date_to': '2043-02-28', 'journal_ids': [], 'recognition_basis': 'accrual'}
        self.assertEqual(report.get_dashboard_report(filters)['company']['id'], company.id)
        with self.assertRaises(AccessError):
            report.get_dashboard_report({**filters, 'company_id': other.id})

    def test_projection_compares_margins_and_handles_negative_revenue(self):
        company = self.env.company
        accounts = self.env['account.account'].with_company(company)

        def find_or_create(kind, code):
            return accounts.search([('company_ids', 'in', company.id), ('account_type', '=', kind)], limit=1) or accounts.create({
                'code': code, 'name': 'Dashboard comparison ' + kind, 'account_type': kind,
                'company_ids': [Command.set(company.ids)],
            })

        income = find_or_create('income', '959021')
        cost = find_or_create('expense_direct_cost', '959022')
        balance = accounts.search([('company_ids', 'in', company.id), ('account_type', '=', 'asset_current'), ('reconcile', '=', False)], limit=1)
        journal = self.env['account.journal'].search([('company_id', '=', company.id), ('type', '=', 'general')], limit=1)
        self.assertTrue(balance and journal)
        for day, account, debit, credit in (
            ('2045-01-05', income, 0, 100), ('2045-01-05', cost, 50, 0),
            ('2045-02-05', income, 0, 200), ('2045-02-05', cost, 60, 0),
            ('2045-03-05', income, 25, 0),
        ):
            move = self.env['account.move'].with_company(company).create({
                'date': day, 'journal_id': journal.id, 'move_type': 'entry',
                'line_ids': [
                    Command.create({'name': 'Dashboard source', 'account_id': account.id, 'debit': debit, 'credit': credit}),
                    Command.create({'name': 'Counterpart', 'account_id': balance.id, 'debit': credit, 'credit': debit}),
                ],
            })
            move._post(soft=False)

        filters = {
            'company_id': company.id,
            'period': {'kind': 'month', 'anchor_date': '2045-02-01', 'direction': 0},
            'comparison': {'kind': 'previous_periods', 'count': 1, 'order': 'descending'},
            'journal_ids': [],
            'recognition_basis': 'accrual',
        }
        original = self.env['baseer.profit.loss.report']
        projection = self.env['baseer.financial.dashboard.report']
        actual = projection.get_dashboard_report(filters)
        expected = original.get_report(filters)
        self.assertEqual(actual['rows'], expected['rows'])
        self.assertEqual(actual['periods'], expected['periods'])
        self.assertEqual(actual['net_profit'], expected['net_profit'])
        cards = {card['key']: card for card in actual['dashboard']['cards']}
        self.assertEqual(cards['gross_margin']['value']['display'], '70.00%')
        self.assertEqual(cards['gross_margin']['change']['display'], '20.00 pp')
        self.assertEqual(cards['gross_margin']['change']['tone'], 'positive')
        self.assertEqual(cards['net_income']['value']['amount'], '140.00')
        bridge = {step['key']: step['amount']['amount'] for step in actual['dashboard']['waterfall']}
        self.assertEqual(bridge, {
            'income': '200.00', 'cost_of_sales': '-60.00', 'expense': '0.00',
            'net_other_income': '0.00', 'net_income': '140.00',
        })

        negative_filters = {**filters, 'period': {'kind': 'month', 'anchor_date': '2045-03-01', 'direction': 0}}
        negative = projection.get_dashboard_report(negative_filters)
        negative_original = original.get_report(negative_filters)
        self.assertEqual(negative['rows'], negative_original['rows'])
        self.assertEqual(negative['net_profit'], negative_original['net_profit'])
        negative_cards = {card['key']: card for card in negative['dashboard']['cards']}
        self.assertFalse(negative_cards['gross_margin']['value']['available'])
        self.assertFalse(negative_cards['gross_margin']['change']['available'])
        self.assertEqual(negative_cards['net_income']['value']['amount'], '-25.00')
        negative_bridge = {step['key']: step['amount']['amount'] for step in negative['dashboard']['waterfall']}
        self.assertEqual(negative_bridge['income'], '-25.00')
        self.assertEqual(negative_bridge['net_income'], '-25.00')

    def test_dashboard_report_is_always_vat_inclusive_with_shares_reconciliation_and_breakdown(self):
        company = self.env.company
        Account = self.env['account.account'].with_company(company)
        income = Account.create({
            'code': '959051', 'name': 'Dashboard VAT income', 'account_type': 'income',
            'company_ids': [Command.set(company.ids)],
        })
        expense = Account.create({
            'code': '959052', 'name': 'Dashboard VAT expense', 'account_type': 'expense',
            'company_ids': [Command.set(company.ids)],
        })
        receivable = Account.create({
            'code': '959053', 'name': 'Dashboard VAT receivable', 'account_type': 'asset_receivable',
            'reconcile': True, 'company_ids': [Command.set(company.ids)],
        })
        payable = Account.create({
            'code': '959054', 'name': 'Dashboard VAT payable', 'account_type': 'liability_payable',
            'reconcile': True, 'company_ids': [Command.set(company.ids)],
        })
        vat_out = Account.create({
            'code': '959055', 'name': 'Dashboard output VAT', 'account_type': 'liability_current',
            'company_ids': [Command.set(company.ids)],
        })
        vat_in = Account.create({
            'code': '959056', 'name': 'Dashboard input VAT', 'account_type': 'asset_current',
            'company_ids': [Command.set(company.ids)],
        })
        partner = self.env['res.partner'].with_company(company).create({
            'name': 'Dashboard VAT partner',
            'property_account_receivable_id': receivable.id,
            'property_account_payable_id': payable.id,
        })
        sale_journal = self.env['account.journal'].with_company(company).create({
            'name': 'Dashboard VAT Sale', 'code': 'DVS', 'type': 'sale', 'company_id': company.id,
        })
        purchase_journal = self.env['account.journal'].with_company(company).create({
            'name': 'Dashboard VAT Purchase', 'code': 'DVP', 'type': 'purchase', 'company_id': company.id,
        })
        sale_tax = self.env['account.tax'].with_company(company).create({
            'name': 'Dashboard Sale 15%', 'amount': 15, 'amount_type': 'percent',
            'type_tax_use': 'sale', 'company_id': company.id,
        })
        sale_tax.invoice_repartition_line_ids.filtered(
            lambda l: l.repartition_type == 'tax',
        ).write({'account_id': vat_out.id})
        purchase_tax = self.env['account.tax'].with_company(company).create({
            'name': 'Dashboard Purchase 15%', 'amount': 15, 'amount_type': 'percent',
            'type_tax_use': 'purchase', 'company_id': company.id,
        })
        purchase_tax.invoice_repartition_line_ids.filtered(
            lambda l: l.repartition_type == 'tax',
        ).write({'account_id': vat_in.id})
        plan = self.env['account.analytic.plan'].create({'name': 'Dashboard Rent Plan'})
        analytic = self.env['account.analytic.account'].with_company(company).create({
            'name': 'Dashboard Main Branch Rent', 'plan_id': plan.id, 'company_id': company.id,
        })
        inv = self.env['account.move'].with_company(company).create({
            'move_type': 'out_invoice', 'partner_id': partner.id, 'journal_id': sale_journal.id,
            'invoice_date': '2048-06-10',
            'invoice_line_ids': [Command.create({
                'name': 'Sale', 'quantity': 1, 'price_unit': 200,
                'account_id': income.id, 'tax_ids': [Command.set(sale_tax.ids)],
            })],
        })
        inv.action_post()
        bill = self.env['account.move'].with_company(company).create({
            'move_type': 'in_invoice', 'partner_id': partner.id, 'journal_id': purchase_journal.id,
            'invoice_date': '2048-06-12',
            'invoice_line_ids': [Command.create({
                'name': 'Rent', 'quantity': 1, 'price_unit': 100,
                'account_id': expense.id, 'tax_ids': [Command.set(purchase_tax.ids)],
                'analytic_distribution': {str(analytic.id): 100},
            })],
        })
        bill.action_post()

        filters = {'company_id': company.id, 'date_from': '2048-06-01', 'date_to': '2048-06-30', 'journal_ids': [], 'recognition_basis': 'accrual'}
        pl_report = self.env['baseer.profit.loss.report'].get_report(filters)
        dash_report = self.env['baseer.financial.dashboard.report'].get_dashboard_report(filters)
        dash_false = self.env['baseer.financial.dashboard.report'].get_dashboard_report(
            {**filters, 'tax_inclusive': False},
        )
        self.assertEqual(without_delivery_apps(dash_report), pl_report)
        self.assertEqual(without_delivery_apps(dash_false), pl_report)

        rows = {row['key']: row for row in dash_report['rows']}
        self.assertEqual(rows['income']['amounts']['current']['amount'], '230.00')
        self.assertEqual(rows['expense']['amounts']['current']['amount'], '115.00')
        self.assertEqual(rows['expense']['shares']['current']['display'], '50.00%')
        self.assertEqual(rows['expense']['shares']['current']['ratio'], '0.5000')
        self.assertEqual(rows['net_income']['amounts']['current']['amount'], '115.00')
        self.assertEqual(rows['net_income']['shares']['current']['display'], '50.00%')

        cards = {card['key']: card for card in dash_report['dashboard']['cards']}
        self.assertEqual(cards['income']['value']['amount'], '230.00')
        self.assertNotIn('share', cards['income'])
        self.assertEqual(cards['expense']['value']['amount'], '115.00')
        self.assertEqual(cards['expense']['share']['display'], '50.00%')
        self.assertEqual(cards['net_income']['share']['display'], '50.00%')

        waterfall = {step['key']: step for step in dash_report['dashboard']['waterfall']}
        self.assertEqual(waterfall['expense']['share']['display'], '-50.00%')
        self.assertEqual(waterfall['net_income']['share']['display'], '50.00%')

        breakdown = dash_report['dashboard']['expense_breakdown']
        self.assertEqual(len(breakdown), 1)
        self.assertEqual(breakdown[0]['key'], f'plan:{plan.id}')
        self.assertEqual(breakdown[0]['amount']['amount'], '115.00')
        self.assertEqual(breakdown[0]['share']['display'], '50.00%')
        self.assertEqual(breakdown[0]['visual_width'], 100)

        self.assertTrue(dash_report['reconciliation']['ok'])
        self.assertEqual(dash_report['reconciliation']['periods'][0]['difference'], '0.00')
        self.assertEqual(dash_report['reconciliation']['periods'][0]['report_net'], '115.00')

        accounts = self.env['baseer.financial.dashboard.report'].get_accounts(filters, 'expense')
        self.assertEqual(accounts['total_amount'], '115.00')
        self.assertEqual(accounts['total_shares']['current']['display'], '50.00%')
        self.assertEqual(len(accounts['categories']), 1)
        self.assertEqual(accounts['categories'][0]['key'], f'plan:{plan.id}')

    def test_dashboard_default_payment_basis_matches_pl_and_includes_reference_row(self):
        company = self.env.company
        Account = self.env['account.account'].with_company(company)
        expense = Account.create({
            'code': '959061', 'name': 'Dashboard PayBasis Expense', 'account_type': 'expense',
            'company_ids': [Command.set(company.ids)],
        })
        cash = Account.create({
            'code': '959062', 'name': 'Dashboard PayBasis Cash', 'account_type': 'asset_cash',
            'company_ids': [Command.set(company.ids)],
        })
        payable = Account.create({
            'code': '959063', 'name': 'Dashboard PayBasis Payable', 'account_type': 'liability_payable',
            'reconcile': True, 'company_ids': [Command.set(company.ids)],
        })
        vat_in = Account.create({
            'code': '959064', 'name': 'Dashboard PayBasis Input VAT', 'account_type': 'asset_current',
            'company_ids': [Command.set(company.ids)],
        })
        partner = self.env['res.partner'].with_company(company).create({
            'name': 'Dashboard PayBasis Vendor',
            'property_account_payable_id': payable.id,
        })
        purchase_journal = self.env['account.journal'].with_company(company).create({
            'name': 'Dashboard PayBasis Purchase', 'code': 'DPP', 'type': 'purchase',
            'company_id': company.id,
        })
        bank_journal = self.env['account.journal'].with_company(company).create({
            'name': 'Dashboard PayBasis Bank', 'code': 'DPB', 'type': 'bank',
            'company_id': company.id, 'default_account_id': cash.id,
        })
        purchase_tax = self.env['account.tax'].with_company(company).create({
            'name': 'Dashboard PayBasis Purchase 15%', 'amount': 15, 'amount_type': 'percent',
            'type_tax_use': 'purchase', 'company_id': company.id,
        })
        purchase_tax.invoice_repartition_line_ids.filtered(
            lambda l: l.repartition_type == 'tax',
        ).write({'account_id': vat_in.id})

        bill = self.env['account.move'].with_company(company).create({
            'move_type': 'in_invoice', 'partner_id': partner.id, 'journal_id': purchase_journal.id,
            'invoice_date': '1998-10-10', 'date': '1998-10-10',
            'invoice_line_ids': [Command.create({
                'name': 'October Bill', 'quantity': 1, 'price_unit': 100,
                'account_id': expense.id, 'tax_ids': [Command.set(purchase_tax.ids)],
            })],
        })
        bill.action_post()

        method_line = bank_journal.outbound_payment_method_line_ids.filtered(
            lambda line: line.payment_method_id.code == 'manual',
        )[:1] or bank_journal.outbound_payment_method_line_ids[:1]
        if method_line:
            method_line.payment_account_id = cash
        payment = self.env['account.payment'].with_company(company).create({
            'date': '1998-11-12', 'amount': 115, 'payment_type': 'outbound',
            'partner_type': 'supplier', 'partner_id': partner.id,
            'journal_id': bank_journal.id, 'company_id': company.id,
            'currency_id': company.currency_id.id, 'payment_method_line_id': method_line.id,
        })
        payment.action_post()
        (bill.line_ids.filtered(lambda l: l.account_id == payable)
         | payment.move_id.line_ids.filtered(lambda l: l.account_id == payable)).reconcile()

        oct_filters = {
            'company_id': company.id, 'date_from': '1998-10-01',
            'date_to': '1998-10-31', 'journal_ids': [],
        }
        nov_filters = {
            'company_id': company.id, 'date_from': '1998-11-01',
            'date_to': '1998-11-30', 'journal_ids': [],
        }

        pl = self.env['baseer.profit.loss.report']
        dash = self.env['baseer.financial.dashboard.report']
        oct_pl = pl.get_report(oct_filters)
        oct_dash = dash.get_dashboard_report(oct_filters)
        self.assertEqual(without_delivery_apps(oct_dash), oct_pl)
        self.assertEqual(oct_dash['recognition_basis'], 'payment')
        oct_keys = [row['key'] for row in oct_dash['rows']]
        net_idx = oct_keys.index('net_income')
        self.assertEqual(oct_keys[net_idx + 1], 'unpaid_vendor_bills')
        oct_rows = {row['key']: row for row in oct_dash['rows']}
        self.assertEqual(oct_rows['expense']['amounts']['current']['amount'], '0.00')
        self.assertEqual(oct_rows['unpaid_vendor_bills']['amounts']['current']['amount'], '115.00')
        self.assertTrue(oct_dash['reconciliation']['ok'])

        nov_pl = pl.get_report(nov_filters)
        nov_dash = dash.get_dashboard_report(nov_filters)
        self.assertEqual(without_delivery_apps(nov_dash), nov_pl)
        nov_rows = {row['key']: row for row in nov_dash['rows']}
        self.assertEqual(nov_rows['expense']['amounts']['current']['amount'], '115.00')
        self.assertEqual(nov_rows['unpaid_vendor_bills']['amounts']['current']['amount'], '0.00')
        self.assertTrue(nov_dash['reconciliation']['ok'])
