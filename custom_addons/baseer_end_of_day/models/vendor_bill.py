from odoo import SUPERUSER_ID, _, api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError


BILL_SOURCE_FIELDS = frozenset({
    'baseer_eod_line_id', 'baseer_eod_report_id', 'baseer_eod_sessions', 'baseer_eod_expense_type',
})
LINKED_EXPENSE_FIELDS = frozenset({
    'type', 'item_id', 'supplier_id',
    'amount', 'invoice_reference', 'weight_kg', 'gas_cylinder_count', 'note',
})


class EndDayVendorBillCompany(models.Model):
    _inherit = 'res.company'

    baseer_eod_auto_vendor_bill = fields.Boolean(
        string='Automatically create draft vendor bills', default=True, groups='base.group_system',
        help="Applies when you save a purchase item in this company's end-of-day report. "
             "Accounting can select the supplier on the draft before posting.",
    )


class EndDayVendorBill(models.Model):
    _inherit = 'account.move'

    baseer_eod_line_id = fields.Many2one(
        'baseer.end.day.line', string='End-of-day expense', readonly=True, copy=False,
        check_company=True, ondelete='restrict', index='btree_not_null',
    )
    baseer_eod_report_id = fields.Many2one(
        related='baseer_eod_line_id.report_id', string='End-of-day report',
    )
    baseer_eod_sessions = fields.Char(related='baseer_eod_report_id.session_labels', string='POS sessions')
    baseer_eod_expense_type = fields.Selection(related='baseer_eod_line_id.type', string='Payment source')

    _unique_end_day_line = models.Constraint(
        'UNIQUE(baseer_eod_line_id)', 'This expense already has an end-of-day vendor bill.',
    )
    _end_day_vendor_bill_type = models.Constraint(
        "CHECK(baseer_eod_line_id IS NULL OR move_type = 'in_invoice')",
        'An end-of-day expense must link to a vendor bill.',
    )

    @api.model_create_multi
    def create(self, vals_list):
        if not self.env.su and (
            any(f'default_{name}' in self.env.context for name in BILL_SOURCE_FIELDS)
            or any(BILL_SOURCE_FIELDS.intersection(vals) for vals in vals_list)
        ):
            raise AccessError(_('The end-of-day source is set by the report.'))
        return super().create(vals_list)

    def write(self, vals):
        if BILL_SOURCE_FIELDS.intersection(vals):
            raise AccessError(_('The end-of-day source is set by the report.'))
        return super().write(vals)

    @api.constrains('company_id', 'baseer_eod_line_id')
    def _check_end_day_bill_company(self):
        for move in self.sudo():
            if move.baseer_eod_line_id and move.company_id != move.baseer_eod_line_id.company_id:
                raise ValidationError(_('A vendor bill and its end-of-day report must use the same company.'))

    @api.ondelete(at_uninstall=False)
    def _unlink_except_end_day_vendor_bills(self):
        if any(move.baseer_eod_line_id for move in self):
            raise UserError(_('Cancel a vendor bill from the end-of-day report to keep its source link.'))

    def action_open_baseer_eod_report(self):
        self.ensure_one()
        self.check_access('read')
        if self.company_id != self.env.company or not self.baseer_eod_report_id:
            raise AccessError(_('Open the end-of-day report in its active company.'))
        report = self.baseer_eod_report_id
        report.check_access('read')
        report._check_active_company()
        return {
            **self.env.ref('baseer_end_of_day.action_end_day_report')._get_action_dict(),
            'views': [(self.env.ref('baseer_end_of_day.view_end_day_report_form').id, 'form')],
            'res_id': report.id,
        }


class EndDayVendorBillAttachment(models.Model):
    _inherit = 'ir.attachment'

    baseer_eod_photo_digest = fields.Char(readonly=True, copy=False, groups='base.group_system')


class EndDayVendorBillLine(models.Model):
    _inherit = 'baseer.end.day.line'

    create_vendor_bill = fields.Boolean(string='Create vendor bill draft', copy=False, readonly=True)
    vendor_bill_ids = fields.One2many('account.move', 'baseer_eod_line_id', groups='base.group_system')
    vendor_bill_status = fields.Selection([
        ('none', 'No vendor bill'), ('pending', 'Needs accounting review'),
        ('draft', 'Vendor bill draft'), ('posted', 'Vendor bill posted'), ('cancel', 'Vendor bill cancelled'),
    ], compute='_compute_vendor_bill_status')
    vendor_bill_can_open = fields.Boolean(compute='_compute_vendor_bill_status')
    vendor_bill_can_prepare = fields.Boolean(compute='_compute_vendor_bill_status')

    @api.depends('create_vendor_bill', 'company_id.baseer_eod_auto_vendor_bill',
                 'supplier_id.active', 'item_id.is_advance', 'vendor_bill_ids.state')
    @api.depends_context('uid', 'company')
    def _compute_vendor_bill_status(self):
        can_create = self.env['account.move'].has_access('create')
        for line in self:
            bill = line._end_day_vendor_bill()
            pending = not bill and line.create_vendor_bill and line._allows_new_vendor_bill()
            line.vendor_bill_status = bill.state if bill else 'pending' if pending else 'none'
            line.vendor_bill_can_open = bool(bill and bill.with_user(self.env.uid).has_access('read'))
            line.vendor_bill_can_prepare = bool(can_create and pending)

    @api.model_create_multi
    def create(self, vals_list):
        with self.env.cr.savepoint():
            # Older clients can still send the former checkbox or its default context.
            lines = super().create([dict(vals, create_vendor_bill=False) for vals in vals_list])
            lines._prepare_end_day_vendor_bills()
            return lines

    def write(self, vals):
        vals = dict(vals)
        vals.pop('create_vendor_bill', None)
        needs_sync = (LINKED_EXPENSE_FIELDS | {'receipt_uploads', 'receipt_remove_ids'}).intersection(vals)
        with self.env.cr.savepoint():
            previous_sources = {}
            if needs_sync:
                self.check_access('write')
                self.report_id._lock_for_edit()
                self._check_linked_bill_changes(vals)
                if {'item_id', 'supplier_id'}.intersection(vals):
                    previous_sources = {line.id: (line.item_id.id, line.supplier_id.id) for line in self}
            result = super().write(vals)
            if needs_sync:
                self.filtered(lambda line: line.create_vendor_bill or (
                    line.id in previous_sources
                    and previous_sources[line.id] != (line.item_id.id, line.supplier_id.id)
                ))._prepare_end_day_vendor_bills()
            return result

    def unlink(self):
        self.check_access('unlink')
        self.report_id._lock_for_edit()
        self._check_vendor_bill_delete()
        return super().unlink()

    def _check_vendor_bill_delete(self):
        if any(line._end_day_vendor_bill() for line in self):
            raise UserError(_('An expense linked to a vendor bill cannot be deleted from the report.'))

    def _end_day_vendor_bill(self):
        self.ensure_one()
        return self.sudo().vendor_bill_ids

    def _check_linked_bill_changes(self, vals):
        for line in self:
            bill = line._end_day_vendor_bill()
            if not bill:
                continue
            for name in LINKED_EXPENSE_FIELDS.intersection(vals):
                current = line._fields[name].convert_to_write(line[name], line)
                if (current or False) != (vals[name] or False):
                    raise UserError(_('Review this expense in the linked vendor bill.'))
            if vals.get('receipt_uploads') or vals.get('receipt_remove_ids'):
                self._lock_vendor_bill_for_receipts(bill)
                if bill.state != 'draft':
                    raise UserError(_('Only a draft vendor bill can receive changes to its receipt photos.'))

    def _vendor_bill_defaults(self):
        self.ensure_one()
        company = self.company_id
        supplier = self.supplier_id
        if supplier:
            supplier.check_access('read')
            if not supplier.active:
                return _('Select an active supplier for this expense.'), False
        journals = self.env['account.journal'].sudo().with_company(company)
        journal = journals.search([
            ('company_id', '=', company.id), ('type', '=', 'purchase'), ('active', '=', True),
            ('currency_id', 'in', [False, company.currency_id.id]),
        ], order='sequence, id', limit=1)
        if not journal:
            return _('Configure a purchase journal in the company currency.'), False
        ref = (self.invoice_reference or '').strip()
        # References can be reused or edited in Accounting. The source-line constraint
        # is the authoritative duplicate guard; this check catches existing matching references.
        if ref and supplier and self.env['account.move'].sudo().search_count([
            ('company_id', '=', company.id), ('move_type', '=', 'in_invoice'),
            ('commercial_partner_id', '=', supplier.commercial_partner_id.id),
            ('ref', '=', ref), ('state', '!=', 'cancel'),
        ], limit=1):
            return _('This supplier reference is already used on a vendor bill. Review it in Accounting.'), False
        return False, (journal, ref)

    def _allows_new_vendor_bill(self):
        self.ensure_one()
        if self.is_advance or not self.company_id.sudo().baseer_eod_auto_vendor_bill:
            return False
        supplier = self.supplier_id
        return not supplier or (
            supplier.has_access('read') and supplier.active
            and (not supplier.company_id or supplier.company_id == self.company_id)
        )

    def _prepare_end_day_vendor_bills(self, *, require_ready=False):
        for line in self:
            line.report_id._check_active_company()
            bill = line._end_day_vendor_bill()
            if not bill:
                if not line._allows_new_vendor_bill():
                    if require_ready:
                        raise UserError(_('Automatic vendor bill drafts are disabled or this expense is not eligible.'))
                    if line.create_vendor_bill and line.is_advance:
                        super(EndDayVendorBillLine, line).write({'create_vendor_bill': False})
                    continue
                line._check_purchase_invoice_photo()
                if not line.create_vendor_bill:
                    super(EndDayVendorBillLine, line).write({'create_vendor_bill': True})
                problem, defaults = line._vendor_bill_defaults()
                if problem:
                    if require_ready:
                        raise UserError(problem)
                    continue
                bill = line._create_end_day_vendor_bill(*defaults, require_ready=require_ready)
                if not bill:
                    continue
                line.invalidate_recordset(['vendor_bill_ids'])
            line._sync_vendor_bill_photos(bill)

    def _create_end_day_vendor_bill(self, journal, ref, *, require_ready):
        self.ensure_one()
        company = self.company_id
        origin = _('End-of-Day Report %(date)s', date=self.report_id.business_date)
        moves = self.env['account.move'].with_context({
            'allowed_company_ids': [company.id], 'lang': self.env.lang,
        }).sudo()
        values = {
            'company_id': company.id,
            'journal_id': journal.id,
            'currency_id': company.currency_id.id,
            'move_type': 'in_invoice',
            'state': 'draft',
            'auto_post': 'no',
            'partner_id': self.supplier_id.id,
            'ref': ref or False,
            'invoice_origin': origin,
            'baseer_eod_line_id': self.id,
            'invoice_line_ids': [],
        }
        try:
            with self.env.cr.savepoint():
                bill = moves.create(values)
        except AccessError:
            raise
        except UserError:
            if require_ready:
                raise
            return moves.browse()
        if (
            bill.state != 'draft' or bill.auto_post != 'no'
            or bill.company_id != company or bill.currency_id != company.currency_id
            or bill.line_ids or not bill.currency_id.is_zero(bill.amount_total)
        ):
            raise ValidationError(_('The vendor bill must be an empty draft in the report company.'))
        return bill

    def _lock_vendor_bill_for_receipts(self, bill):
        self.env.cr.execute('SELECT id FROM account_move WHERE id = %s FOR UPDATE', [bill.id])
        if not self.env.cr.fetchone():
            raise UserError(_('The linked vendor bill is no longer available.'))
        bill.invalidate_recordset(['state'])

    def _sync_vendor_bill_photos(self, bill):
        self.ensure_one()
        if bill.company_id != self.company_id or bill.baseer_eod_line_id != self:
            raise AccessError(_('Receipt photos can only be copied to the vendor bill linked to this expense.'))
        self._lock_vendor_bill_for_receipts(bill)
        if bill.state != 'draft':
            return
        photos = {photo.digest: photo for photo in self.sudo().receipt_photo_ids.with_context(bin_size=False)}
        # Documents drops sudo for source checks. Use the system identity only
        # for private copies linked to this already validated draft and company.
        attachments = self.env['ir.attachment'].with_user(SUPERUSER_ID).with_context(
            {'allowed_company_ids': [self.company_id.id], 'lang': self.env.lang}
        )
        generated = attachments.search([
            ('res_model', '=', 'account.move'), ('res_id', '=', bill.id), ('baseer_eod_photo_digest', '!=', False),
        ])
        removed = generated.filtered(lambda attachment: attachment.baseer_eod_photo_digest not in photos)
        present = set((generated - removed).mapped('baseer_eod_photo_digest'))
        removed.unlink()
        attachments.create([
            {'name': _('Receipt photo %(number)s.jpg', number=offset), 'type': 'binary',
             'datas': photo.image, 'mimetype': 'image/jpeg', 'public': False, 'company_id': self.company_id.id,
             'res_model': 'account.move', 'res_id': bill.id, 'baseer_eod_photo_digest': digest}
            for offset, (digest, photo) in enumerate(photos.items(), 1) if digest not in present
        ])

    def action_open_vendor_bill(self):
        self.ensure_one()
        self.check_access('read')
        self.report_id._check_active_company()
        bill = self._end_day_vendor_bill().with_user(self.env.uid)
        if not bill:
            raise UserError(_('This expense does not have a vendor bill yet.'))
        bill.check_access('read')
        return {'type': 'ir.actions.act_window', 'res_model': 'account.move',
                'res_id': bill.id, 'views': [(False, 'form')], 'target': 'current'}

    def action_prepare_vendor_bill(self):
        self.ensure_one()
        self.check_access('read')
        self.env['account.move'].check_access('create')
        with self.env.cr.savepoint():
            self.report_id._lock_report_rows()
            if not self.create_vendor_bill:
                raise UserError(_('This expense has no pending vendor bill.'))
            self._prepare_end_day_vendor_bills(require_ready=True)
            return self.action_open_vendor_bill()


class EndDayVendorBillReport(models.Model):
    _inherit = 'baseer.end.day.report'

    def write(self, vals):
        if 'business_date' in vals:
            self._lock_for_edit()
            new_date = fields.Date.to_date(vals['business_date'])
            for report in self.filtered(lambda report: report.business_date != new_date):
                if report.sudo().line_ids.vendor_bill_ids:
                    raise UserError(_('The business date cannot change after a vendor bill has been created.'))
        return super().write(vals)

    def _unlink_with_receipt_photos(self):
        self.line_ids._check_vendor_bill_delete()
        return super()._unlink_with_receipt_photos()
