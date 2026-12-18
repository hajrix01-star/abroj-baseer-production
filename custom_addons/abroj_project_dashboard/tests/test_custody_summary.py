from odoo import Command, fields
from odoo.exceptions import AccessError, UserError
from odoo.tests import TransactionCase, tagged
from odoo.addons.abroj_contracting.models.contracting import FrozenDocument


@tagged('post_install', '-at_install')
class CustodySummaryCase(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        cls.cash_account = cls.env['account.account'].create({'name': 'Custody', 'code': 'CUST61', 'account_type': 'asset_cash'})
        cls.other = cls.env['account.account'].create({'name': 'Custody counterpart', 'code': 'CUST62', 'account_type': 'asset_current'})
        cls.journal = cls.env['account.journal'].create({'name': 'Custody cash', 'code': 'C61', 'type': 'cash', 'company_id': cls.company.id, 'default_account_id': cls.cash_account.id})
        cls.project = cls.env['project.project'].create({'name': 'Custody project', 'company_id': cls.company.id, 'abroj_custody_journal_id': cls.journal.id})
        cls.partner = cls.env['res.partner'].create({'name': 'Custody partner'})

    def move(self, debit, credit):
        move = self.env['account.move'].create({'journal_id': self.journal.id, 'date': fields.Date.today(), 'line_ids': [
            Command.create({'name': 'Custody line', 'account_id': self.cash_account.id, 'debit': debit, 'credit': credit}),
            Command.create({'name': 'Counterpart', 'account_id': self.other.id, 'debit': credit, 'credit': debit}),
        ]})
        move.action_post()
        return move

    def voucher(self, amount, state='draft', **extra):
        voucher = self.env['abroj.contracting.voucher'].create(dict({'project_id': self.project.id, 'partner_id': self.partner.id, 'journal_id': self.journal.id, 'amount': amount, 'kind': 'payment'}, **extra))
        if state != 'draft':
            super(FrozenDocument, voucher).write({'state': state})
        return voucher

    def test_summary_and_movements(self):
        self.move(1000, 0)
        self.move(0, 200)
        cancelled = self.move(0, 300)
        cancelled.button_draft()
        cancelled.button_cancel()
        self.voucher(30)
        self.voucher(40, state='issued')
        self.voucher(90, state='cancelled')
        payment = self.env['account.payment'].create({'payment_type': 'outbound', 'partner_type': 'supplier', 'partner_id': self.partner.id, 'amount': 50, 'journal_id': self.journal.id})
        approved = self.voucher(50, state='issued', journal_id=False)
        super(FrozenDocument, approved).write({'payment_id': payment.id})
        result = self.project._abroj_data()['custody']
        self.assertEqual((result['funded'], result['spent'], result['balance']), (1000, 200, 800))
        self.assertEqual((result['pending_count'], result['pending_amount'], result['expected_balance']), (2, 70, 730))
        self.assertEqual(len(result['movements']), 5)
        self.assertEqual(sum(row.get('pending', False) for row in result['movements']), 2)
        self.assertEqual({row['source'] for row in result['movements']}, {'move', 'voucher'})
        self.assertIn('approved', [row['state'] for row in result['movements']])
        self.assertEqual(sorted((row['in'], row['out']) for row in result['movements'] if row['source'] == 'move'), [(0, 200), (1000, 0)])
        self.assertEqual(sorted(row['out'] for row in result['movements'] if row['source'] == 'voucher'), [30, 40, 50])

    def test_unconfigured_and_security(self):
        self.project.abroj_custody_journal_id = False
        self.assertEqual(self.project._abroj_data()['custody'], {'configured': False})
        user = self.env['res.users'].create({'name': 'Custody user', 'login': 'custody_user_test', 'group_ids': [Command.set([self.env.ref('base.group_user').id, self.env.ref('project.group_project_user').id])]})
        with self.assertRaises(AccessError):
            self.project.with_user(user).write({'abroj_custody_journal_id': self.journal.id})
        self.project.abroj_custody_journal_id = self.journal.id
        self.assertEqual(self.project.with_user(user)._abroj_custody_data(), {'configured': True, 'available': False})
        other_company = self.env['res.company'].create({'name': 'Other custody company'})
        other_journal = self.env['account.journal'].with_company(other_company).create({'name': 'Other cash', 'code': 'OC61', 'type': 'cash', 'company_id': other_company.id})
        with self.assertRaises(UserError):
            with self.env.cr.savepoint():
                self.project.write({'abroj_custody_journal_id': other_journal.id})

    def test_voucher_custody_filter(self):
        other_journal = self.env['account.journal'].create({
            'name': 'Other cash', 'code': 'C63', 'type': 'cash',
            'company_id': self.company.id, 'default_account_id': self.other.id})
        unconfigured = self.env['project.project'].create({
            'name': 'No custody', 'company_id': self.company.id})
        fallback = self.env['project.project'].create({
            'name': 'Account custody', 'company_id': self.company.id,
            'abroj_custody_account_id': self.cash_account.id})
        draft = self.voucher(10)
        issued = self.voucher(20, state='issued')
        cancelled = self.voucher(30, state='cancelled')
        other = self.voucher(40, journal_id=other_journal.id)
        no_config = self.voucher(50, project_id=unconfigured.id)
        fallback_voucher = self.voucher(60, project_id=fallback.id)
        payment = self.env['account.payment'].create({
            'payment_type': 'outbound', 'partner_type': 'supplier',
            'partner_id': self.partner.id, 'amount': 70, 'journal_id': self.journal.id})
        paid = self.voucher(70, journal_id=False)
        super(FrozenDocument, paid).write({'payment_id': payment.id})
        vouchers = draft | issued | cancelled | other | no_config | fallback_voucher | paid
        expected = draft | issued | cancelled | fallback_voucher | paid
        model = self.env['abroj.contracting.voucher']
        self.assertEqual(set(model.search([('id', 'in', vouchers.ids), ('abroj_is_custody', '=', True)]).ids), set(expected.ids))
        self.assertEqual(set(model.search([('id', 'in', vouchers.ids), ('abroj_is_custody', '=', False)]).ids), set((other | no_config).ids))
        self.assertEqual(set(vouchers.filtered('abroj_is_custody').ids), set(expected.ids))
        arch = self.env.ref('abroj_contracting.voucher_search')._get_combined_arch()
        receipt = arch.xpath("//filter[@name='receipt']")[0]
        self.assertEqual(receipt.getnext().get('name'), 'custody')
        self.assertEqual(receipt.getnext().get('string'), 'العهدة')
