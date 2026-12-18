import re

from odoo import api, fields, models
from odoo.exceptions import AccessError


_MANUAL = 'Manual Payment:'


def _meaningful(value):
    text = (value or '').strip()
    return bool(text and not text.startswith(_MANUAL) and not re.fullmatch(r'PAY/\S+', text))


class AccountMoveLine(models.Model):
    _inherit = 'account.move.line'

    abroj_custody_description = fields.Char(string='الوصف', compute='_compute_abroj_custody_description')

    @api.depends('name', 'payment_id', 'move_id.origin_payment_id', 'move_id.ref')
    def _compute_abroj_custody_description(self):
        Payment = self.env['account.payment']
        Move = self.env['account.move']
        payments = Payment
        payment_by_line = {}
        if Payment.has_access('read') and Move.has_access('read'):
            try:
                for line in self:
                    payment_by_line[line.id] = line.payment_id or line.move_id.origin_payment_id
                payments = Payment.browse([p.id for p in payment_by_line.values() if p])
            except AccessError:
                payment_by_line = {}
                payments = Payment

        voucher_memos = {}
        if payments and 'abroj.contracting.voucher' in self.env:
            Voucher = self.env['abroj.contracting.voucher']
            if Voucher.has_access('read'):
                try:
                    vouchers = Voucher.search([('payment_id', 'in', payments.ids)])
                    # Search order determines the first memo within each state group.
                    if 'state' in Voucher._fields:
                        vouchers = vouchers.sorted(key=lambda voucher: voucher.state in ('cancel', 'cancelled'))
                    for voucher in vouchers:
                        if (voucher.memo or '').strip():
                            voucher_memos.setdefault(voucher.payment_id.id, voucher.memo)
                except AccessError:
                    voucher_memos = {}

        bill_descriptions = {}
        if payments and Move.has_access('read') and self.has_access('read'):
            try:
                bills = payments.mapped('reconciled_bill_ids')
                # Fetch related records together before iterating through payments.
                bills.mapped('invoice_line_ids')
                for payment in payments:
                    descriptions = []
                    for bill in payment.reconciled_bill_ids.filtered(lambda move: move.move_type in ('in_invoice', 'in_refund')):
                        names = [line.name for line in bill.invoice_line_ids if line.display_type == 'product' and (line.name or '').strip()]
                        description = ' / '.join(names) or (bill.ref if _meaningful(bill.ref) else False)
                        if description:
                            descriptions.append(description)
                    bill_descriptions[payment.id] = ' — '.join(descriptions)
            except AccessError:
                bill_descriptions = {}

        for line in self:
            name = line.name or ''
            if name.strip() and not name.strip().startswith(_MANUAL):
                line.abroj_custody_description = name
                continue
            payment = payment_by_line.get(line.id)
            memo = False
            if payment:
                try:
                    memo = payment.memo if _meaningful(payment.memo) else False
                except AccessError:
                    pass
            try:
                ref = line.move_id.ref if Move.has_access('read') and _meaningful(line.move_id.ref) else False
            except AccessError:
                ref = False
            stripped = name.strip()
            if stripped.startswith(_MANUAL):
                stripped = stripped[len(_MANUAL):].lstrip()
            line.abroj_custody_description = (
                (payment and voucher_memos.get(payment.id)) or
                (payment and bill_descriptions.get(payment.id)) or memo or ref or stripped or name
            )
