from unittest.mock import patch

from odoo.exceptions import UserError
from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestCashEngineCapacity(TransactionCase):
    def test_cash_capacity_boundaries_are_independent(self):
        engine = self.env['baseer.cash.movement.engine'].with_context(lang='en_US')

        state = {'visits': 20000, 'budget': {'used': 0}}
        engine._check_budget(state)
        self.assertEqual(state['budget'], {'used': 20000})
        state['visits'] += 1
        with self.assertRaisesRegex(UserError, '20,000-visit limit'):
            engine._check_budget(state)

        budget = {'used': 39999}
        engine._consume_budget(budget, 1)
        self.assertEqual(budget, {'used': 40000})
        with self.assertRaisesRegex(UserError, '40,000 read and trace records'):
            engine._consume_budget(budget, 1)

        moves = engine.env['account.move.line']
        at_limit = moves.browse(range(1, 10001))
        over_limit = moves.browse(range(1, 10002))
        with patch.object(type(moves), 'search', side_effect=(at_limit, over_limit)) as search:
            self.assertEqual(engine._bounded('account.move.line', []), at_limit)
            search.assert_called_with([], order='id', limit=10001)
            with self.assertRaisesRegex(UserError, '10,000 records'):
                engine._bounded('account.move.line', [])
        self.assertEqual(engine._BASEER_ROW_LIMIT, 1000)
