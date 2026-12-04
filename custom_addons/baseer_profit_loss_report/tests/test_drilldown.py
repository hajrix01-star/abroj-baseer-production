from decimal import Decimal
from unittest.mock import patch
from odoo import Command
from odoo.exceptions import AccessError, ValidationError
from odoo.tests.common import TransactionCase, tagged
from .test_profit_loss import TestProfitLoss


@tagged('post_install', '-at_install', 'reports_unified_drill')
class TestProfitLossDrill(TransactionCase):
    _entry = TestProfitLoss._entry
    _accountant = TestProfitLoss._accountant

    def setUp(self):
        super().setUp()
        self.company = self.env.company
        self.report = self.env['baseer.profit.loss.report']
        self.filters = {'company_id': self.company.id, 'date_from': '2044-10-01', 'date_to': '2044-10-31', 'journal_ids': [], 'recognition_basis': 'accrual'}
        self.accounts = {}
        for index, kind in enumerate(('asset_cash', 'income', 'expense', 'expense_depreciation'), 1):
            account = self.env['account.account'].create({'code': '9625' + str(index), 'name': 'Drill ' + kind,
                'account_type': kind, 'company_ids': [Command.set(self.company.ids)]})
            self.accounts[kind] = account
        self.balance = self.accounts['asset_cash']
        self.journal = self.env['account.journal'].search([('company_id', '=', self.company.id), ('type', '=', 'general')], limit=1)
        self.sale = self._entry('income', 120, day='2044-10-10')
        self.expense_move = self._entry('expense', 40, day='2044-10-11')
        self._entry('expense_depreciation', 5, day='2044-10-12')
        self.reader = self._accountant()
        self.engine = self.env['baseer.report.drill'].with_user(self.reader)

    def test_every_summary_exact_signed_composition(self):
        report = self.report.with_user(self.reader).get_report(self.filters)
        for row in report['rows']:
            detail = self.engine.get_drilldown('profit_loss', self.filters, {'kind': 'row', 'row_key': row['key'], 'period_key': 'current'})
            self.assertEqual(detail['value'], row['amounts']['current']['amount'])
            self.assertEqual(sum((Decimal(item['cells']['amount'].replace(',', '')) for item in detail['rows']), Decimal('0')),
                             Decimal(detail['value'].replace(',', '')))
        expense = self.engine.get_drilldown('profit_loss', self.filters, {'kind': 'row', 'row_key': 'expense', 'period_key': 'current'})
        self.assertEqual(expense['value'], '45.00')
        self.assertEqual(expense['total_count'], 2)

    def test_account_and_unallocated_channel_provenance(self):
        selector = {'kind': 'account', 'account_id': self.accounts['income'].id, 'period_key': 'current'}
        result = self.engine.get_drilldown('profit_loss', self.filters, selector)
        self.assertEqual(result['value'], '120.00')
        self.assertEqual(self.engine.open_source('profit_loss', self.filters, result['rows'][0]['source'])['res_id'], self.sale.id)
        detail = self.report.with_user(self.reader).get_accounts(self.filters, 'income')
        channel = next(item for item in detail['accounts'] if item['id'] == self.accounts['income'].id)['channels'][0]
        result = self.engine.get_drilldown('profit_loss', self.filters, dict(selector, kind='channel', channel_key=channel['key']))
        self.assertEqual(result['value'], '120.00')
        token = result['rows'][0]['source']
        self.assertEqual(self.engine.open_source('profit_loss', self.filters, token)['res_id'], self.sale.id)
        with self.assertRaises(AccessError):
            self.engine.open_source('profit_loss', self.filters, dict(token, move_id=self.expense_move.id))

    def test_account_detail_reuses_verified_tax_allocation(self):
        report = self.report.with_user(self.reader)
        selector = {'kind': 'account', 'account_id': self.accounts['income'].id, 'period_key': 'current'}
        line = self.sale.line_ids.filtered(lambda item: item.account_id == self.accounts['income'])
        self.assertEqual(len(line), 1)
        # This synthetic tax allocation makes both the value and source line
        # observable, and catches a second call independently of call timing.
        with patch.object(type(report), '_inclusive_adjustments', return_value={line: Decimal('18')}) as tax:
            detail = report._get_drilldown({**self.filters, 'tax_inclusive': True}, selector)
            self.assertEqual(tax.call_count, 1)
        self.assertEqual(detail['value'], '138.00')
        self.assertEqual(detail['rows'][0]['cells']['amount'], '138.00')
        with patch.object(type(report), '_inclusive_adjustments', return_value={line: Decimal('18')}) as tax:
            detail = report._get_drilldown({**self.filters, 'tax_inclusive': False}, selector)
            self.assertEqual(tax.call_count, 1)
        self.assertEqual(detail['value'], '138.00')
        self.assertEqual(detail['rows'][0]['cells']['amount'], '138.00')

    def test_invalid_selectors_company_period_and_zero(self):
        selector = {'kind': 'row', 'row_key': 'net_income', 'period_key': 'current'}
        for invalid in [dict(selector, domain=[]), dict(selector, row_key='missing'), {'kind': 'account', 'account_id': True, 'period_key': 'current'}]:
            with self.assertRaises(ValidationError):
                self.engine.get_drilldown('profit_loss', self.filters, invalid)
        with self.assertRaises(AccessError):
            self.engine.get_drilldown('profit_loss', dict(self.filters, company_id=self.company.id + 999), selector)
        with self.assertRaises(AccessError):
            self.engine.get_drilldown('profit_loss', self.filters, dict(selector, period_key='missing'))
        zero = self.engine.get_drilldown('profit_loss', self.filters, dict(selector, row_key='other_income'))
        self.assertEqual(zero['value'], '0.00')
        self.assertEqual(zero['rows'], [])

    def test_comparison_only_channel_keeps_name_at_zero(self):
        filters = dict(self.filters, comparison={'kind': 'previous_period', 'count': 1, 'order': 'descending'})
        report = self.report.with_user(self.reader)
        channels = {self.accounts['income'].id: {'payment_9': ('Card', Decimal('120'))}}
        # Resolve the selected period once, then look in the comparison period.
        with patch.object(type(report), '_revenue_channels', side_effect=[{}, channels]) as revenue:
            detail = report._get_drilldown(filters, {'kind': 'channel', 'account_id': self.accounts['income'].id,
                'channel_key': 'payment_9', 'period_key': 'current'})
            self.assertEqual(revenue.call_count, 2)
        self.assertIn('Card', detail['title'])
        self.assertEqual(detail['value'], '0.00')
        self.assertEqual(detail['rows'], [])

    def _create_purchase_fixture(self):
        Account = self.env['account.account'].with_company(self.company)
        payable = Account.create({
            'code': '962591', 'name': 'Drill Payable', 'account_type': 'liability_payable',
            'reconcile': True, 'company_ids': [Command.set(self.company.ids)],
        })
        vat_in = Account.create({
            'code': '962592', 'name': 'Drill Input VAT', 'account_type': 'asset_current',
            'company_ids': [Command.set(self.company.ids)],
        })
        partner = self.env['res.partner'].with_company(self.company).create({
            'name': 'Drill Vendor', 'property_account_payable_id': payable.id,
        })
        purchase_journal = self.env['account.journal'].with_company(self.company).create({
            'name': 'Drill Purchase', 'code': 'DRP', 'type': 'purchase', 'company_id': self.company.id,
        })
        purchase_tax = self.env['account.tax'].with_company(self.company).create({
            'name': 'Drill Purchase 15%', 'amount': 15, 'amount_type': 'percent',
            'type_tax_use': 'purchase', 'company_id': self.company.id,
        })
        purchase_tax.invoice_repartition_line_ids.filtered(
            lambda l: l.repartition_type == 'tax',
        ).write({'account_id': vat_in.id})
        return partner, purchase_journal, purchase_tax

    def _bill(self, partner, journal, tax, price, day, account=None, analytic=None):
        line_vals = {
            'name': 'Drill expense bill',
            'quantity': 1,
            'price_unit': price,
            'account_id': (account or self.accounts['expense']).id,
            'tax_ids': [Command.set(tax.ids)],
        }
        if analytic is not None:
            line_vals['analytic_distribution'] = analytic
        move = self.env['account.move'].with_company(self.company).create({
            'move_type': 'in_invoice',
            'partner_id': partner.id,
            'journal_id': journal.id,
            'invoice_date': day,
            'invoice_line_ids': [Command.create(line_vals)],
        })
        move.action_post()
        return move

    def test_expense_category_and_line_drilldown_vat_splits_and_source(self):
        self.env['res.lang']._activate_lang('ar_001')
        partner, purchase_journal, purchase_tax = self._create_purchase_fixture()
        Plan = self.env['account.analytic.plan']
        Analytic = self.env['account.analytic.account'].with_company(self.company)
        plan_rent = Plan.create({'name': 'Drill Rent Plan'})
        plan_ops = Plan.create({'name': 'Drill Ops Plan'})
        aa_rent_main = Analytic.create({'name': 'Main Branch', 'plan_id': plan_rent.id, 'company_id': self.company.id})
        aa_rent_kiosk = Analytic.create({'name': 'Kiosk Branch', 'plan_id': plan_rent.id, 'company_id': self.company.id})
        aa_ops = Analytic.create({'name': 'Ops Unit', 'plan_id': plan_ops.id, 'company_id': self.company.id})

        # 1) Taxed bill (100 + 15% VAT = 115.00) split 60/40 within same plan -> 69.00 + 46.00
        bill_split = self._bill(
            partner, purchase_journal, purchase_tax, 100, '2045-02-05',
            analytic={str(aa_rent_main.id): 60, str(aa_rent_kiosk.id): 40},
        )
        # 2) Taxed bill (200 + 15% VAT = 230.00) 60% ops (138.00) + 40% remainder to 'none' (92.00)
        bill_partial = self._bill(
            partner, purchase_journal, purchase_tax, 200, '2045-02-10',
            analytic={str(aa_ops.id): 60},
        )
        # 3) Unassigned depreciation entry (55.00) -> 'none'
        unassigned = self._entry('expense_depreciation', 55, day='2045-02-12')

        feb_filters = {
            'company_id': self.company.id,
            'date_from': '2045-02-01',
            'date_to': '2045-02-28',
            'journal_ids': [],
            'recognition_basis': 'accrual',
        }
        report = self.report.with_user(self.reader).get_report(feb_filters)
        expense_row = next(row for row in report['rows'] if row['key'] == 'expense')
        self.assertEqual(expense_row['amounts']['current']['amount'], '400.00')

        accounts_payload = self.report.with_user(self.reader).get_accounts(feb_filters, 'expense')
        categories = accounts_payload['categories']
        cat_drill_sum = Decimal('0')
        for cat in categories:
            cat_drill = self.engine.get_drilldown('profit_loss', feb_filters, {
                'kind': 'expense_category', 'category_key': cat['key'], 'period_key': 'current',
            })
            self.assertEqual(cat_drill['value'], cat['amounts']['current']['amount'])
            cat_val = Decimal(cat_drill['value'].replace(',', ''))
            self.assertEqual(
                sum((Decimal(r['cells']['amount'].replace(',', '')) for r in cat_drill['rows']), Decimal('0')),
                cat_val,
            )
            cat_drill_sum += cat_val

            line_drill_sum = Decimal('0')
            for line in cat['lines']:
                line_drill = self.engine.get_drilldown('profit_loss', feb_filters, {
                    'kind': 'expense_line', 'category_key': cat['key'],
                    'line_key': line['key'], 'period_key': 'current',
                })
                self.assertEqual(line_drill['value'], line['amounts']['current']['amount'])
                line_val = Decimal(line_drill['value'].replace(',', ''))
                self.assertEqual(
                    sum((Decimal(r['cells']['amount'].replace(',', '')) for r in line_drill['rows']), Decimal('0')),
                    line_val,
                )
                self.assertIn(cat['name'], line_drill['title'])
                self.assertIn(line['name'], line_drill['title'])
                line_drill_sum += line_val
            self.assertEqual(line_drill_sum, cat_val)
        self.assertEqual(cat_drill_sum, Decimal('400.00'))

        # Same-plan 60/40 split: category has 1 aggregated row (115.00), lines have 69.00 & 46.00
        rent_cat = self.engine.get_drilldown('profit_loss', feb_filters, {
            'kind': 'expense_category', 'category_key': f'plan:{plan_rent.id}', 'period_key': 'current',
        })
        self.assertEqual(rent_cat['value'], '115.00')
        self.assertEqual(rent_cat['total_count'], 1)
        self.assertEqual(rent_cat['rows'][0]['cells']['amount'], '115.00')

        rent_main = self.engine.get_drilldown('profit_loss', feb_filters, {
            'kind': 'expense_line', 'category_key': f'plan:{plan_rent.id}',
            'line_key': f'analytic:{aa_rent_main.id}', 'period_key': 'current',
        })
        rent_kiosk = self.engine.get_drilldown('profit_loss', feb_filters, {
            'kind': 'expense_line', 'category_key': f'plan:{plan_rent.id}',
            'line_key': f'analytic:{aa_rent_kiosk.id}', 'period_key': 'current',
        })
        self.assertEqual(rent_main['value'], '69.00')
        self.assertEqual(rent_kiosk['value'], '46.00')

        # 'none' / account:<expense.id> drills ONLY the 40% remainder (92.00) from bill_partial
        none_exp_line = self.engine.get_drilldown('profit_loss', feb_filters, {
            'kind': 'expense_line', 'category_key': 'none',
            'line_key': f"account:{self.accounts['expense'].id}", 'period_key': 'current',
        })
        self.assertEqual(none_exp_line['value'], '92.00')
        self.assertEqual(none_exp_line['total_count'], 1)
        self.assertEqual(none_exp_line['rows'][0]['cells']['amount'], '92.00')

        ops_cat = self.engine.get_drilldown('profit_loss', feb_filters, {
            'kind': 'expense_category', 'category_key': f'plan:{plan_ops.id}', 'period_key': 'current',
        })
        self.assertEqual(ops_cat['value'], '138.00')
        self.assertEqual(
            Decimal(ops_cat['value']) + Decimal(none_exp_line['value']),
            Decimal('230.00'),
        )

        # Arabic 'none' label
        ar_none = self.engine.with_context(lang='ar_001').get_drilldown('profit_loss', feb_filters, {
            'kind': 'expense_category', 'category_key': 'none', 'period_key': 'current',
        })
        self.assertEqual(ar_none['title'], 'بدون حساب تحليلي')
        self.assertEqual(ar_none['value'], '147.00')

        # User-facing drill stays VAT-inclusive even when tax_inclusive=False is passed
        false_drill = self.report.with_user(self.reader)._get_drilldown(
            {**feb_filters, 'tax_inclusive': False},
            {'kind': 'expense_line', 'category_key': f'plan:{plan_rent.id}',
             'line_key': f'analytic:{aa_rent_main.id}', 'period_key': 'current'},
        )
        self.assertEqual(false_drill['value'], '69.00')

        # Opening source via engine returns act_window for account.move and verifies access
        action = self.engine.open_source('profit_loss', feb_filters, rent_main['rows'][0]['source'])
        self.assertEqual(action['type'], 'ir.actions.act_window')
        self.assertEqual(action['res_model'], 'account.move')
        self.assertEqual(action['res_id'], bill_split.id)
        self.env['account.move'].with_user(self.reader).browse(action['res_id']).check_access('read')

        none_action = self.engine.open_source('profit_loss', feb_filters, none_exp_line['rows'][0]['source'])
        self.assertEqual(none_action['res_id'], bill_partial.id)

        # Tampering with source line_id (line not in this category) is refused
        unassigned_aml = unassigned.line_ids.filtered(lambda l: l.account_id == self.accounts['expense_depreciation'])
        with self.assertRaises(AccessError):
            self.engine.open_source(
                'profit_loss', feb_filters,
                dict(rent_main['rows'][0]['source'], line_id=unassigned_aml.id),
            )

    def test_expense_category_and_line_validation_access_and_comparison_zero(self):
        Plan = self.env['account.analytic.plan']
        Analytic = self.env['account.analytic.account'].with_company(self.company)
        plan_prev = Plan.create({'name': 'Prior Only Plan'})
        aa_prev = Analytic.create({'name': 'Prior Only Analytic', 'plan_id': plan_prev.id, 'company_id': self.company.id})

        move_prev = self.env['account.move'].with_company(self.company).create({
            'date': '2045-01-15',
            'journal_id': self.journal.id,
            'move_type': 'entry',
            'line_ids': [
                Command.create({
                    'name': 'Prior analytic expense',
                    'account_id': self.accounts['expense'].id,
                    'debit': 75.0, 'credit': 0.0,
                    'analytic_distribution': {str(aa_prev.id): 100},
                }),
                Command.create({
                    'name': 'Counterpart',
                    'account_id': self.balance.id,
                    'debit': 0.0, 'credit': 75.0,
                }),
            ],
        })
        move_prev._post(soft=False)

        feb_filters = {
            'company_id': self.company.id,
            'date_from': '2045-02-01',
            'date_to': '2045-02-28',
            'journal_ids': [],
            'recognition_basis': 'accrual',
        }
        invalid_selectors = [
            {'kind': 'expense_category', 'category_key': 'none', 'period_key': 'current', 'extra': 1},
            {'kind': 'expense_category', 'category_key': '', 'period_key': 'current'},
            {'kind': 'expense_category', 'category_key': 'plan:0', 'period_key': 'current'},
            {'kind': 'expense_category', 'category_key': 'plan:-3', 'period_key': 'current'},
            {'kind': 'expense_category', 'category_key': 'plan:01', 'period_key': 'current'},
            {'kind': 'expense_category', 'category_key': 'analytic:1', 'period_key': 'current'},
            {'kind': 'expense_category', 'category_key': 123, 'period_key': 'current'},
            {'kind': 'expense_category', 'category_key': None, 'period_key': 'current'},
            {'kind': 'expense_line', 'category_key': 'none', 'period_key': 'current'},
            {'kind': 'expense_line', 'category_key': 'none', 'line_key': 'account:1', 'period_key': 'current', 'extra': 1},
            {'kind': 'expense_line', 'category_key': 'none', 'line_key': '', 'period_key': 'current'},
            {'kind': 'expense_line', 'category_key': 'none', 'line_key': 'none', 'period_key': 'current'},
            {'kind': 'expense_line', 'category_key': 'none', 'line_key': 'plan:1', 'period_key': 'current'},
            {'kind': 'expense_line', 'category_key': 'none', 'line_key': 'analytic:0', 'period_key': 'current'},
            {'kind': 'expense_line', 'category_key': 'none', 'line_key': 'account:-1', 'period_key': 'current'},
            {'kind': 'expense_line', 'category_key': 'none', 'line_key': 'account:01', 'period_key': 'current'},
            {'kind': 'expense_line', 'category_key': 'none', 'line_key': True, 'period_key': 'current'},
        ]
        for bad in invalid_selectors:
            with self.assertRaises(ValidationError, msg=f'Expected ValidationError for {bad}'):
                self.engine.get_drilldown('profit_loss', feb_filters, bad)

        # Foreign company raises AccessError
        with self.assertRaises(AccessError):
            self.engine.get_drilldown(
                'profit_loss',
                dict(feb_filters, company_id=self.company.id + 999),
                {'kind': 'expense_category', 'category_key': 'none', 'period_key': 'current'},
            )

        # Unknown category or line for this company/period raises AccessError
        for missing in (
            {'kind': 'expense_category', 'category_key': f'plan:{plan_prev.id}', 'period_key': 'current'},
            {'kind': 'expense_category', 'category_key': 'plan:999999', 'period_key': 'current'},
            {'kind': 'expense_line', 'category_key': 'none', 'line_key': 'account:999999', 'period_key': 'current'},
            {'kind': 'expense_line', 'category_key': 'none', 'line_key': f'analytic:{aa_prev.id}', 'period_key': 'current'},
        ):
            with self.assertRaises(AccessError, msg=f'Expected AccessError for {missing}'):
                self.engine.get_drilldown('profit_loss', feb_filters, missing)

        # Comparison-only category/line returns zero result with preserved title
        comp_filters = {
            'company_id': self.company.id,
            'period': {'kind': 'month', 'anchor_date': '2045-02-15', 'direction': 0},
            'comparison': {'kind': 'previous_period', 'count': 1, 'order': 'descending'},
            'journal_ids': [],
            'recognition_basis': 'accrual',
        }
        zero_cat = self.engine.get_drilldown('profit_loss', comp_filters, {
            'kind': 'expense_category', 'category_key': f'plan:{plan_prev.id}', 'period_key': 'current',
        })
        self.assertEqual(zero_cat['title'], 'Prior Only Plan')
        self.assertEqual(zero_cat['value'], '0.00')
        self.assertEqual(zero_cat['rows'], [])

        zero_line = self.engine.get_drilldown('profit_loss', comp_filters, {
            'kind': 'expense_line', 'category_key': f'plan:{plan_prev.id}',
            'line_key': f'analytic:{aa_prev.id}', 'period_key': 'current',
        })
        self.assertIn('Prior Only Plan', zero_line['title'])
        self.assertIn('Prior Only Analytic', zero_line['title'])
        self.assertEqual(zero_line['value'], '0.00')
        self.assertEqual(zero_line['rows'], [])

        # And the comparison period itself returns the actual contribution
        prev_line = self.engine.get_drilldown('profit_loss', comp_filters, {
            'kind': 'expense_line', 'category_key': f'plan:{plan_prev.id}',
            'line_key': f'analytic:{aa_prev.id}', 'period_key': 'previous_1',
        })
        self.assertEqual(prev_line['value'], '75.00')
        self.assertEqual(prev_line['total_count'], 1)
