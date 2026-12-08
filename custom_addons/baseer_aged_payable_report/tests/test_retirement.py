from odoo.exceptions import ValidationError
from odoo.tests import tagged
from odoo.tests.common import TransactionCase


@tagged('post_install', '-at_install')
class TestAgedPayableRetirement(TransactionCase):
    def test_accounting_action_is_the_only_report_provider(self):
        self.assertNotIn('baseer.aged.payable.report', self.env.registry)
        self.assertNotIn('report.baseer_aged_payable_report.aged_payable_pdf', self.env.registry)
        for name in ('action_aged_payable_pdf', 'aged_payable_pdf', 'paperformat_aged_payable'):
            self.assertFalse(self.env.ref('baseer_aged_payable_report.' + name, raise_if_not_found=False))
        action = self.env.ref('baseer_report_engine.menu_aged_payable').action
        self.assertEqual(action, self.env.ref('baseer_report_engine.action_aged_payable'))
        engine = self.env['baseer.report.engine']
        self.assertEqual(engine.get_bootstrap('aged_payable')['report']['code'], 'aged_payable')

    def test_legacy_hub_requests_fail_with_validation_error(self):
        filters = {'company_id': self.env.company.id, 'date_from': '2026-11-01',
                   'date_to': '2026-11-30', 'journal_ids': []}
        with self.assertRaisesRegex(ValidationError, 'Select a supported report'):
            self.env['baseer.report.drill'].get_drilldown('aged_payable', filters, {'kind': 'total'})
        with self.assertRaisesRegex(ValidationError, 'does not support unified export'):
            self.env['baseer.report.export']._export('aged_payable', filters, 'xlsx')
