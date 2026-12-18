from lxml import etree

from odoo import Command, fields
from odoo.tests import TransactionCase, tagged
from odoo.addons.abroj_contracting.models.contracting import FrozenDocument


@tagged('post_install', '-at_install')
class CustodyDescriptionCase(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        Account = cls.env['account.account']
        cls.cash_account = Account.create({'name': 'Description cash', 'code': 'DSC61', 'account_type': 'asset_cash'})
        cls.payable = Account.create({'name': 'Description payable', 'code': 'DSC62', 'account_type': 'liability_payable', 'reconcile': True})
        cls.expense = Account.create({'name': 'Description expense', 'code': 'DSC63', 'account_type': 'expense'})
        cls.partner = cls.env['res.partner'].create({'name': 'Description supplier', 'property_account_payable_id': cls.payable.id})
        cls.cash = cls.env['account.journal'].create({'name': 'Description cash', 'code': 'DSC', 'type': 'cash', 'default_account_id': cls.cash_account.id})
        cls.cash.outbound_payment_method_line_ids.payment_account_id = cls.cash_account
        cls.purchase = cls.env['account.journal'].create({'name': 'Description purchase', 'code': 'DSP', 'type': 'purchase'})
        cls.project = cls.env['project.project'].create({'name': 'Description project', 'partner_id': cls.partner.id, 'abroj_custody_journal_id': cls.cash.id})

    def payment_line(self, memo='PAY/2026/001'):
        payment = self.env['account.payment'].create({
            'payment_type': 'outbound', 'partner_type': 'supplier', 'partner_id': self.partner.id,
            'amount': 100, 'journal_id': self.cash.id, 'memo': memo,
            'destination_account_id': self.payable.id,
            'payment_method_line_id': self.cash.outbound_payment_method_line_ids[:1].id,
        })
        payment._generate_journal_entry()
        payment.action_post()
        line = payment.move_id.line_ids.filtered(lambda item: item.account_id == self.cash_account)[:1]
        line.name = 'Manual Payment: PAY/2026/001'
        return payment, line

    def bill(self, payment):
        bill = self.env['account.move'].create({
            'move_type': 'in_invoice', 'partner_id': self.partner.id, 'journal_id': self.purchase.id,
            'invoice_date': fields.Date.today(), 'ref': 'Supplier invoice 42',
            'invoice_line_ids': [Command.create({'name': 'Building materials', 'quantity': 1, 'price_unit': 100,
                                               'account_id': self.expense.id, 'tax_ids': [Command.clear()]})],
        })
        bill.action_post()
        (bill.line_ids | payment.move_id.line_ids).filtered(lambda line: line.account_id == self.payable).reconcile()
        self.assertIn(bill, payment.reconciled_bill_ids)
        return bill

    def voucher(self, payment, memo):
        voucher = self.env['abroj.contracting.voucher'].create({
            'project_id': self.project.id, 'partner_id': self.partner.id, 'journal_id': self.cash.id,
            'amount': 100, 'kind': 'payment', 'memo': memo,
        })
        super(FrozenDocument, voucher).write({'payment_id': payment.id})
        return voucher

    def test_funding_label(self):
        line = self.env['account.move.line'].new({'name': 'تغذية عهدة المهندس حسام 15/12'})
        self.assertEqual(line.abroj_custody_description, 'تغذية عهدة المهندس حسام 15/12')

    def test_bill_and_voucher_precedence(self):
        payment, line = self.payment_line()
        self.bill(payment)
        line.invalidate_recordset(['abroj_custody_description'])
        self.assertEqual(line.abroj_custody_description, 'Building materials')
        self.voucher(payment, 'AGENT: فاتورة المورد 42')
        line.invalidate_recordset(['abroj_custody_description'])
        self.assertEqual(line.abroj_custody_description, 'AGENT: فاتورة المورد 42')

    def test_voucher_without_bill(self):
        payment, line = self.payment_line()
        self.voucher(payment, 'AGENT: مصروف المشروع')
        self.assertEqual(line.abroj_custody_description, 'AGENT: مصروف المشروع')

    def test_fallbacks(self):
        payment, line = self.payment_line('AGENT: invoice 51449')
        self.assertEqual(line.abroj_custody_description, 'AGENT: invoice 51449')
        payment.memo = 'PAY/2026/001'
        payment.move_id.ref = 'Project expense reference'
        line.invalidate_recordset(['abroj_custody_description'])
        self.assertEqual(line.abroj_custody_description, 'Project expense reference')
        payment.move_id.ref = False
        line.invalidate_recordset(['abroj_custody_description'])
        self.assertEqual(line.abroj_custody_description, 'PAY/2026/001')

    def test_unified_view(self):
        self.env['account.analytic.plan'].create({'name': 'Description extra plan'})
        view = self.env.ref('abroj_contracting.project_form')
        arch = etree.fromstring(self.env['project.project'].get_view(view_id=view.id, view_type='form')['arch'].encode())
        lists = arch.xpath("//field[@name='abroj_custody_move_line_ids']/list")
        self.assertEqual(len(lists), 1)
        custody = lists[0]
        self.assertEqual(custody.xpath("./field[@name='abroj_custody_description']/@string"), ['الوصف'])
        self.assertFalse(custody.xpath("./field[@name='name']"))
        self.assertEqual(custody.xpath("./field[@name='partner_id']/@string"), ['المورد / الطرف'])
        self.assertEqual([custody.get(key) for key in ('create', 'edit', 'delete')], ['0'] * 3)
        self.assertEqual(custody.getparent().get('readonly'), '1')
        self.assertFalse(arch.xpath("//field[starts-with(@name, 'x_plan')][ancestor::list[parent::field]]"))
        combined = view._get_combined_arch()
        self.assertEqual(combined.xpath('//sheet/*[1]/@name'), ['account_id'])
