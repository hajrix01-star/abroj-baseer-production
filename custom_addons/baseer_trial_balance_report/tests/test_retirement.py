from odoo.exceptions import ValidationError
from odoo.tests import tagged
from odoo.tests.common import TransactionCase


@tagged('post_install', '-at_install')
class TestTrialBalanceRetirement(TransactionCase):
    def test_accounting_action_is_the_only_trial_balance_provider(self):
        self.assertNotIn('baseer.trial.balance.report', self.env.registry)
        self.assertFalse(self.env.ref(
            'baseer_trial_balance_report.action_trial_balance_pdf', raise_if_not_found=False,
        ))
        action = self.env.ref('baseer_report_engine.menu_trial_balance').action
        self.assertEqual(action, self.env.ref('baseer_report_engine.action_trial_balance'))
        engine = self.env['baseer.report.engine']
        self.assertEqual(engine.get_bootstrap('trial_balance')['report']['code'], 'trial_balance')

    def test_legacy_hub_requests_fail_with_validation_error(self):
        filters = {'company_id': self.env.company.id, 'date_from': '2026-11-01',
                   'date_to': '2026-11-30', 'journal_ids': []}
        with self.assertRaisesRegex(ValidationError, 'Select a supported report'):
            self.env['baseer.report.drill'].get_drilldown('trial_balance', filters, {'kind': 'total'})
        with self.assertRaisesRegex(ValidationError, 'does not support unified export'):
            self.env['baseer.report.export']._export('trial_balance', filters, 'xlsx')
