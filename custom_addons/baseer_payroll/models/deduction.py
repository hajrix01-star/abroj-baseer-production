from collections import defaultdict
from decimal import Decimal

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError

from .common import decimal, lock_employee, money, require_manager, validate_money


PAYROLL_MANAGER = 'om_hr_payroll.group_hr_payroll_manager'
WORKFLOW_FIELDS = {'name', 'state', 'approved_by_id', 'approved_at', 'cancelled_by_id', 'cancelled_at'}


def _lock_deduction_projection(employee):
    lock_employee(employee.env, employee.id, employee.company_id.id)
    # Posting and register approval must retry across a concurrent employee change,
    # even when the other transaction did not yet have a payslip row to lock.
    employee.env.cr.execute('UPDATE hr_employee SET write_date = write_date WHERE id = %s', [employee.id])


class EmployeeDeduction(models.Model):
    _name = 'baseer.hr.deduction'
    _description = 'Employee Deduction'
    _order = 'incident_date desc, id desc'
    _check_company_auto = True

    name = fields.Char(string='Reference', required=True, readonly=True, copy=False)
    company_id = fields.Many2one('res.company', required=True, readonly=True, index=True,
                                 default=lambda self: self.env.company, ondelete='restrict')
    currency_id = fields.Many2one(related='company_id.currency_id')
    employee_id = fields.Many2one('hr.employee', required=True, check_company=True,
                                  index=True, ondelete='restrict')
    incident_date = fields.Date(required=True, default=fields.Date.context_today)
    payroll_month = fields.Date(required=True, index=True)
    reason = fields.Selection([
        ('hygiene', 'Personal hygiene'),
        ('attendance', 'Attendance and punctuality'),
        ('customer_conduct', 'Inappropriate conduct toward customers'),
        ('colleague_conduct', 'Inappropriate conduct toward colleagues'),
        ('other', 'Other'),
    ], required=True)
    details = fields.Text()
    amount = fields.Monetary(required=True)
    state = fields.Selection([
        ('draft', 'Draft'),
        ('approved', 'Approved for draft payroll'),
        ('cancel', 'Cancelled'),
    ], default='draft', required=True, readonly=True, copy=False)
    approved_by_id = fields.Many2one('res.users', readonly=True, copy=False)
    approved_at = fields.Datetime(readonly=True, copy=False)
    cancelled_by_id = fields.Many2one('res.users', readonly=True, copy=False)
    cancelled_at = fields.Datetime(readonly=True, copy=False)

    @api.onchange('incident_date')
    def _onchange_incident_date(self):
        if self.incident_date and not self.payroll_month:
            self.payroll_month = self.incident_date.replace(day=1)

    @api.constrains('company_id', 'employee_id', 'incident_date', 'payroll_month')
    def _check_deduction_scope(self):
        for entry in self:
            if entry.employee_id.company_id != entry.company_id:
                raise ValidationError(_('Choose an employee from the active company.'))
            if entry.payroll_month < entry.incident_date.replace(day=1):
                raise ValidationError(_('Payroll month cannot be earlier than the incident month.'))

    def _check_deduction_amount(self, value):
        value = decimal(value)
        if not 0 < value <= Decimal('999999999999.99'):
            raise ValidationError(_('Enter a positive deduction amount.'))
        validate_money(value)

    @api.model_create_multi
    def create(self, vals_list):
        if not self.env.user.has_group(PAYROLL_MANAGER):
            raise AccessError(_('Payroll manager access is required.'))
        defaults = self.default_get(['incident_date', 'payroll_month', 'amount'])
        entries = []
        for vals in vals_list:
            if WORKFLOW_FIELDS.intersection(vals) or vals.get('company_id', self.env.company.id) != self.env.company.id:
                raise AccessError(_('Deduction status and company are controlled by the payroll workflow.'))
            entry = {**defaults, **vals}
            self._check_deduction_amount(entry.get('amount'))
            incident = fields.Date.to_date(entry.get('incident_date')) or fields.Date.context_today(self)
            payroll_month = fields.Date.to_date(entry.get('payroll_month')) or incident
            entry.update({
                'name': self.env['ir.sequence'].next_by_code('baseer.hr.deduction'),
                'company_id': self.env.company.id,
                'incident_date': incident,
                'payroll_month': payroll_month.replace(day=1),
                'state': 'draft',
                'approved_by_id': False,
                'approved_at': False,
                'cancelled_by_id': False,
                'cancelled_at': False,
            })
            entries.append(entry)
        return super().create(entries)

    def _lock_entries(self):
        require_manager(self)
        if self:
            self.env.cr.execute(
                'SELECT id FROM baseer_hr_deduction WHERE id IN %s ORDER BY id FOR UPDATE',
                [tuple(self.ids)],
            )
            self.invalidate_recordset()

    def write(self, vals):
        self._lock_entries()
        if WORKFLOW_FIELDS.intersection(vals) or 'company_id' in vals:
            raise AccessError(_('Deduction status and company are controlled by the payroll workflow.'))
        if any(entry.state != 'draft' for entry in self):
            raise UserError(_('Only draft deductions can be edited.'))
        if 'amount' in vals:
            self._check_deduction_amount(vals['amount'])
        if vals.get('payroll_month'):
            vals = dict(vals, payroll_month=fields.Date.to_date(vals['payroll_month']).replace(day=1))
        return super().write(vals)

    def unlink(self):
        self._lock_entries()
        if any(entry.state != 'draft' for entry in self):
            raise UserError(_('Only draft deductions can be deleted.'))
        return super().unlink()

    def action_approve(self):
        self._lock_entries()
        drafts = self.filtered(lambda entry: entry.state == 'draft')
        if self.filtered(lambda entry: entry.state == 'cancel'):
            raise UserError(_('A cancelled deduction cannot be approved.'))
        drafts._check_deduction_scope()
        for employee in drafts.employee_id.sorted('id'):
            _lock_deduction_projection(employee)
        for entry in drafts:
            month_end = fields.Date.end_of(entry.payroll_month, 'month')
            if self.env['hr.payslip'].search_count([
                ('employee_id', '=', entry.employee_id.id), ('company_id', '=', entry.company_id.id),
                ('date_from', '<=', month_end), ('date_to', '>=', entry.payroll_month),
                '|', ('state', '=', 'done'), ('move_id', '!=', False),
            ], limit=1):
                raise UserError(_('This month already has a posted payslip. Review it in payroll corrections.'))
        if drafts:
            super(EmployeeDeduction, drafts).write({
                'state': 'approved', 'approved_by_id': self.env.uid, 'approved_at': fields.Datetime.now(),
            })
            self._invalidate_payroll_projection()
        return True

    def action_cancel(self):
        self._lock_entries()
        active = self.filtered(lambda entry: entry.state != 'cancel')
        for employee in active.filtered(lambda entry: entry.state == 'approved').employee_id.sorted('id'):
            _lock_deduction_projection(employee)
        if active:
            super(EmployeeDeduction, active).write({
                'state': 'cancel', 'cancelled_by_id': self.env.uid, 'cancelled_at': fields.Datetime.now(),
            })
            self._invalidate_payroll_projection()
        return True

    def _invalidate_payroll_projection(self):
        self.env['hr.payslip'].invalidate_model([
            'baseer_registered_deduction_ids', 'baseer_registered_deduction', 'baseer_projected_net',
        ])
        self.env['hr.payslip.run'].invalidate_model(['baseer_registered_deduction', 'baseer_projected_net'])


class PayslipDeductionPreview(models.Model):
    _inherit = 'hr.payslip'

    baseer_registered_deduction_ids = fields.Many2many(
        'baseer.hr.deduction', string='Registered deductions', compute='_compute_deduction_projection',
        groups=PAYROLL_MANAGER,
    )
    baseer_registered_deduction = fields.Monetary(
        string='Registered deductions', compute='_compute_deduction_projection', groups=PAYROLL_MANAGER,
    )
    baseer_projected_net = fields.Monetary(
        string='Projected net after registered deductions', compute='_compute_deduction_projection',
        groups=PAYROLL_MANAGER,
    )

    def _registered_deductions_by_period(self):
        sources = self.env['baseer.hr.deduction']
        matching = defaultdict(lambda: sources)
        months = {slip.date_to.replace(day=1) for slip in self if slip.date_to}
        if not months:
            return matching
        entries = sources.search([
            ('company_id', '=', self.env.company.id), ('employee_id', 'in', self.employee_id.ids),
            ('payroll_month', 'in', sorted(months)), ('state', '=', 'approved'),
        ])
        for entry in entries:
            matching[(entry.employee_id.id, entry.payroll_month)] |= entry
        return matching

    @api.depends('baseer_managed', 'state', 'move_id', 'baseer_needs_refresh', 'baseer_net',
                 'company_id', 'employee_id', 'date_to')
    @api.depends_context('company')
    def _compute_deduction_projection(self):
        drafts = self.filtered(
            lambda slip: slip.baseer_managed and slip.state == 'draft' and not slip.move_id
            and slip.company_id == self.env.company and slip.date_to
        )
        sources = drafts._registered_deductions_by_period()
        for slip in self:
            entries = (sources[(slip.employee_id.id, slip.date_to.replace(day=1))]
                       if slip in drafts else self.env['baseer.hr.deduction'])
            subtotal = sum((money(entry.amount) for entry in entries), Decimal(0))
            slip.baseer_registered_deduction_ids = entries
            slip.baseer_registered_deduction = subtotal
            slip.baseer_projected_net = 0 if slip.baseer_needs_refresh else money(slip.baseer_net) - subtotal

    def _check_registered_deductions_before_posting(self):
        drafts = self.filtered(lambda slip: slip.baseer_managed and slip.state == 'draft' and slip.date_to)
        for employee in drafts.employee_id.sorted('id'):
            _lock_deduction_projection(employee)
        sources = drafts._registered_deductions_by_period()
        if any(sources.values()):
            raise UserError(_('Registered deductions are available in draft payroll only. Review their accounting before posting.'))


class PayrollRunDeductionPreview(models.Model):
    _inherit = 'hr.payslip.run'

    baseer_registered_deduction = fields.Monetary(
        string='Registered deductions', compute='_compute_deduction_projection', groups=PAYROLL_MANAGER,
    )
    baseer_projected_net = fields.Monetary(
        string='Projected net after registered deductions', compute='_compute_deduction_projection',
        groups=PAYROLL_MANAGER,
    )

    @api.depends('slip_ids.baseer_registered_deduction', 'slip_ids.baseer_projected_net')
    @api.depends_context('company')
    def _compute_deduction_projection(self):
        for run in self:
            run.baseer_registered_deduction = sum((money(slip.baseer_registered_deduction) for slip in run.slip_ids), Decimal(0))
            run.baseer_projected_net = sum((money(slip.baseer_projected_net) for slip in run.slip_ids), Decimal(0))
