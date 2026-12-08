from odoo.exceptions import ValidationError
from odoo.tests import tagged
from odoo.tests.common import TransactionCase


@tagged('post_install', '-at_install')
class TestBalanceSheetRetirement(TransactionCase):
    def test_accounting_action_is_the_only_report_provider(self):
        self.assertNotIn('baseer.balance.sheet.report', self.env.registry)
        self.assertNotIn('report.baseer_balance_sheet_report.balance_sheet_pdf', self.env.registry)
        for name in ('action_balance_sheet_pdf', 'balance_sheet_pdf', 'paperformat_balance_sheet'):
            self.assertFalse(self.env.ref('baseer_balance_sheet_report.' + name, raise_if_not_found=False))
        action = self.env.ref('baseer_report_engine.menu_balance_sheet').action
        self.assertEqual(action, self.env.ref('baseer_report_engine.action_balance_sheet'))
        engine = self.env['baseer.report.engine']
        self.assertEqual(engine.get_bootstrap('balance_sheet')['report']['code'], 'balance_sheet')

    def test_legacy_hub_requests_fail_with_validation_error(self):
        filters = {'company_id': self.env.company.id, 'date_from': '2026-11-01',
                   'date_to': '2026-11-30', 'journal_ids': []}
        with self.assertRaisesRegex(ValidationError, 'Select a supported report'):
            self.env['baseer.report.drill'].get_drilldown('balance_sheet', filters, {'kind': 'total'})
        with self.assertRaisesRegex(ValidationError, 'does not support unified export'):
            self.env['baseer.report.export']._export('balance_sheet', filters, 'xlsx')
