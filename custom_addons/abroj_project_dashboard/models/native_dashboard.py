from decimal import Decimal

from odoo import api, fields, models

from .dashboard import money_sum


class BudgetLine(models.Model):
    _inherit = 'abroj.project.budget.line'

    abroj_spent_ratio = fields.Float(string='نسبة الصرف', compute='_compute_abroj_spent_ratio')

    @api.model
    def abroj_kpi_summary(self, domain):
        lines = self.search(domain)
        return {"count": len(lines), **{name: float(money_sum(lines.mapped(name))) for name in ("budget", "total_spent", "remaining_budget")}}

    @api.depends('actual', 'budget')
    def _compute_abroj_spent_ratio(self):
        for line in self:
            line.abroj_spent_ratio = float(Decimal(str(line.actual or 0)) / Decimal(str(line.budget))) if line.budget and line.budget > 0 else 0.0


class Subcontractor(models.Model):
    _inherit = 'abroj.contracting.subcontractor'

    abroj_status = fields.Selection([('open', 'جاري'), ('partial', 'مدفوع جزئياً'), ('settled', 'مسدّد')], string='الحالة', compute='_compute_abroj_status')

    @api.depends('agreed_amount', 'paid', 'remaining')
    def _compute_abroj_status(self):
        for record in self:
            record.abroj_status = 'settled' if record.agreed_amount > 0 and record.remaining <= 0 else 'partial' if record.paid > 0 else 'open'


class Project(models.Model):
    _inherit = 'project.project'

    abroj_analytic_account_id = fields.Many2one(
        'account.analytic.account', related='account_id', readonly=False, string='الحساب التحليلي')

    abroj_custody_balance = fields.Monetary(string='رصيد العهدة المرحّل', currency_field='abroj_currency_id', compute='_compute_abroj_native_dashboard')
    abroj_custody_expected_balance = fields.Monetary(string='صافي العهدة بعد المعلّق', currency_field='abroj_currency_id', compute='_compute_abroj_native_dashboard')
    abroj_voucher_count = fields.Integer(string='السندات', compute='_compute_abroj_native_dashboard')
    abroj_posted_received = fields.Monetary(string='المقبوض المرحّل', currency_field='abroj_currency_id', compute='_compute_abroj_native_dashboard')
    abroj_posted_paid = fields.Monetary(string='المصروف المرحّل', currency_field='abroj_currency_id', compute='_compute_abroj_native_dashboard')
    abroj_contract_remaining = fields.Monetary(string='المتبقي من العقد', currency_field='abroj_currency_id', compute='_compute_abroj_native_dashboard')
    abroj_subcontractor_count = fields.Integer(string='مقاولي الباطن', compute='_compute_abroj_native_dashboard')
    abroj_pending_voucher_count = fields.Integer(string='بانتظار الاعتماد', compute='_compute_abroj_native_dashboard')
    abroj_custody_move_line_ids = fields.Many2many('account.move.line', string='حركات العهدة', compute='_compute_abroj_custody_move_line_ids', groups='account.group_account_readonly,account.group_account_invoice,account.group_account_manager')
    abroj_pending_voucher_ids = fields.Many2many('abroj.contracting.voucher', string='سندات معلّقة', compute='_compute_abroj_pending_voucher_ids')

    def _abroj_native_custody_account(self):
        self.ensure_one()
        if not all(self.env[m].has_access('read') for m in ('account.account', 'account.journal')):
            return self.env['account.account']
        return self.abroj_custody_account_id or self.abroj_custody_journal_id.default_account_id

    def _abroj_native_custody_lines(self):
        self.ensure_one()
        lines = self.env['account.move.line']
        if not all(self.env[m].has_access('read') for m in ('account.move.line', 'account.move', 'account.account')):
            return lines
        account = self._abroj_native_custody_account()
        return lines.search([('account_id', '=', account.id), ('company_id', '=', self.company_id.id), ('parent_state', '=', 'posted')], order='date desc, id desc') if account else lines

    @api.depends('abroj_custody_account_id', 'abroj_custody_journal_id', 'abroj_custody_journal_id.default_account_id', 'company_id')
    def _compute_abroj_custody_move_line_ids(self):
        for project in self:
            project.abroj_custody_move_line_ids = project._abroj_native_custody_lines()

    @api.depends('voucher_ids', 'voucher_ids.state', 'voucher_ids.payment_id')
    def _compute_abroj_pending_voucher_ids(self):
        vouchers = self.env['abroj.contracting.voucher']
        for project in self:
            project.abroj_pending_voucher_ids = vouchers.search([('project_id', '=', project.id), ('company_id', '=', project.company_id.id), ('state', '=', 'issued'), ('payment_id', '=', False)], order='date desc, id desc') if vouchers.has_access('read') else vouchers

    @api.depends('contract_value', 'abroj_contract_value', 'company_id', 'abroj_custody_account_id', 'abroj_custody_journal_id', 'abroj_custody_journal_id.default_account_id', 'voucher_ids', 'voucher_ids.amount', 'voucher_ids.state', 'voucher_ids.kind', 'voucher_ids.payment_id', 'voucher_ids.journal_id', 'subcontractor_ids')
    def _compute_abroj_native_dashboard(self):
        Voucher = self.env['abroj.contracting.voucher']
        Subcontractor = self.env['abroj.contracting.subcontractor']
        for project in self:
            lines = project._abroj_native_custody_lines()
            balance = money_sum(lines.mapped('debit')) - money_sum(lines.mapped('credit'))
            vouchers = Voucher.search([('project_id', '=', project.id), ('company_id', '=', project.company_id.id)]) if Voucher.has_access('read') else Voucher
            posted = vouchers.filtered(lambda v: v.state == 'issued' and v.payment_id)
            received = money_sum(posted.filtered(lambda v: v.kind == 'receipt').mapped('amount'))
            paid = money_sum(posted.filtered(lambda v: v.kind == 'payment').mapped('amount'))
            pending = vouchers.filtered(lambda v: v.kind == 'payment' and v.state in ('draft', 'issued') and not v.payment_id)
            account = project._abroj_native_custody_account()
            if project.abroj_custody_journal_id:
                pending = pending.filtered(lambda v: v.journal_id == project.abroj_custody_journal_id)
            elif account and self.env['account.journal'].has_access('read'):
                pending = pending.filtered(lambda v: v.journal_id.company_id == project.company_id and v.journal_id.default_account_id == account)
            else:
                pending = Voucher
            project.abroj_custody_balance = float(balance)
            project.abroj_custody_expected_balance = float(balance - money_sum(pending.mapped('amount')))
            project.abroj_voucher_count = len(vouchers)
            project.abroj_posted_received = float(received)
            project.abroj_posted_paid = float(paid)
            project.abroj_contract_remaining = float(Decimal(str(project.contract_value or project.abroj_contract_value or 0)) - received)
            project.abroj_subcontractor_count = Subcontractor.search_count([('project_id', '=', project.id), ('company_id', '=', project.company_id.id)]) if Subcontractor.has_access('read') else 0
            project.abroj_pending_voucher_count = len(vouchers.filtered(lambda v: v.state == 'issued' and not v.payment_id))

    def _abroj_native_action(self, name, model, domain, voucher=False):
        self.ensure_one()
        action = {'type': 'ir.actions.act_window', 'name': name, 'res_model': model, 'view_mode': 'list,form', 'domain': domain, 'context': {'create': False, 'edit': False, 'delete': False}}
        if voucher:
            action['search_view_id'] = self.env.ref('abroj_contracting.voucher_search').id
        return action

    def action_open_abroj_custody_moves(self):
        self.ensure_one()
        account = self._abroj_native_custody_account()
        domain = [('account_id', '=', account.id), ('company_id', '=', self.company_id.id), ('parent_state', '=', 'posted')] if account else [('id', '=', 0)]
        return self._abroj_native_action('كشف العهدة', 'account.move.line', domain)

    def action_open_abroj_custody_tab(self):
        action = self.action_open_abroj_custody_moves()
        action['views'] = [(self.env.ref('abroj_project_dashboard.custody_move_list').id, 'list'), (False, 'form')]
        action['search_view_id'] = self.env.ref('abroj_project_dashboard.custody_move_search').id
        return action

    def _abroj_project_tab_action(self, name, model):
        self.ensure_one()
        view = {
            'abroj.contracting.voucher': 'voucher_kpi_list',
            'abroj.contracting.invoice': 'invoice_kpi_list',
            'abroj.contracting.cost': 'cost_kpi_list',
            'abroj.project.budget.line': 'budget_kpi_list',
            'abroj.contracting.subcontractor': 'subcontractor_kpi_list',
        }[model]
        return {'type': 'ir.actions.act_window', 'name': name, 'res_model': model,
                'view_mode': 'list,form', 'views': [(self.env.ref('abroj_project_dashboard.' + view).id, 'list'), (False, 'form')],
                'domain': [('project_id', '=', self.id)], 'context': {'default_project_id': self.id}}

    def action_open_abroj_voucher_tab(self):
        action = self._abroj_project_tab_action('السندات', 'abroj.contracting.voucher')
        action['search_view_id'] = self.env.ref('abroj_contracting.voucher_search').id
        return action

    def action_open_abroj_invoice_tab(self):
        return self._abroj_project_tab_action('فواتير المقاولين', 'abroj.contracting.invoice')

    def action_open_abroj_cost_tab(self):
        return self._abroj_project_tab_action('المصروفات', 'abroj.contracting.cost')

    def action_open_abroj_budget_tab(self):
        return self._abroj_project_tab_action('بنود الميزانية', 'abroj.project.budget.line')

    def action_open_abroj_subcontractor_tab(self):
        return self._abroj_project_tab_action('مقاولو الباطن', 'abroj.contracting.subcontractor')

    def action_open_abroj_vouchers(self):
        return self._abroj_native_action('السندات', 'abroj.contracting.voucher', [('project_id', '=', self.id)], True)

    def action_open_abroj_receipts(self):
        return self._abroj_native_action('دفعات العميل', 'abroj.contracting.voucher', [('project_id', '=', self.id), ('kind', '=', 'receipt'), ('state', '=', 'issued')], True)

    def action_open_abroj_subcontractors(self):
        return self._abroj_native_action('مقاولي الباطن', 'abroj.contracting.subcontractor', [('project_id', '=', self.id)])

    def action_open_abroj_pending_vouchers(self):
        return self._abroj_native_action('سندات بانتظار الاعتماد', 'abroj.contracting.voucher', [('project_id', '=', self.id), ('state', '=', 'issued'), ('payment_id', '=', False)], True)
