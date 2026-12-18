from odoo import api, fields, models
from odoo.exceptions import AccessError, ValidationError

from .dashboard import money_sum


class ProjectCustody(models.Model):
    _inherit = 'project.project'

    abroj_custody_journal_id = fields.Many2one(
        'account.journal', string='دفتر العهدة', check_company=True,
        domain="[('type', 'in', ['cash', 'bank'])]", ondelete='restrict')
    abroj_custody_account_id = fields.Many2one(
        'account.account', string='حساب العهدة', check_company=True, ondelete='restrict',
        help='إذا ترك فارغاً يستخدم الحساب الافتراضي لدفتر العهدة.')

    @api.model_create_multi
    def create(self, vals_list):
        self._check_custody_write(vals_list)
        return super().create(vals_list)

    def write(self, vals):
        self._check_custody_write([vals])
        return super().write(vals)

    def _check_custody_write(self, values):
        protected = {'abroj_custody_journal_id', 'abroj_custody_account_id'}
        if (any(protected.intersection(vals) for vals in values) and not self.env.su
                and not self.env.user.has_group('project.group_project_manager')
                and not self.env.user.has_group('base.group_system')):
            raise AccessError('لا تملك صلاحية تعديل إعدادات العهدة.')

    @api.constrains('company_id', 'abroj_custody_journal_id', 'abroj_custody_account_id')
    def _check_custody_company(self):
        for project in self:
            journal = project.abroj_custody_journal_id
            account = project.abroj_custody_account_id or journal.default_account_id
            if journal and (journal.company_id != project.company_id or journal.type not in ('cash', 'bank')):
                raise ValidationError('يجب أن يكون دفتر العهدة نقدياً أو بنكياً ومن شركة المشروع.')
            if account and project.company_id not in account.company_ids:
                raise ValidationError('يجب أن يكون حساب العهدة من شركة المشروع.')

    def _abroj_custody_data(self):
        self.ensure_one()
        journal = self.abroj_custody_journal_id
        explicit_account = self.abroj_custody_account_id
        if not explicit_account and not journal:
            return {'configured': False}
        if not all(self.env[model].has_access('read') for model in
                   ('account.move.line', 'account.move', 'account.account', 'account.journal',
                    'abroj.contracting.voucher', 'account.payment')):
            return {'configured': True, 'available': False}
        account = explicit_account or journal.default_account_id
        if not account:
            return {'configured': False}
        lines = self.env['account.move.line'].search([
            ('company_id', '=', self.company_id.id), ('account_id', '=', account.id),
            ('parent_state', '=', 'posted')], order='date desc, id desc')
        vouchers = self.env['abroj.contracting.voucher']
        if journal:
            vouchers = vouchers.search([
                ('company_id', '=', self.company_id.id), ('project_id', '=', self.id),
                ('state', '!=', 'cancelled'), '|', ('journal_id', '=', journal.id),
                ('payment_id.journal_id', '=', journal.id)], order='date desc, id desc')
        pending = vouchers.filtered(lambda v: v.kind == 'payment' and v.state in ('draft', 'issued') and not v.payment_id)
        funded = money_sum(lines.mapped('debit'))
        spent = money_sum(lines.mapped('credit'))
        pending_amount = money_sum(pending.mapped('amount'))
        labels = {'draft': 'مسودة', 'issued': 'صادر بانتظار الاعتماد المحاسبي', 'approved': 'معتمد محاسبيًا'}
        movements = []
        for line in lines:
            movements.append((str(line.date or ''), line.id, {'source': 'move', 'date': str(line.date or ''),
                'name': line.move_id.name, 'label': line.name or line.move_id.ref or '',
                'partner': line.partner_id.name or '', 'kind': 'funding' if line.debit > 0 else 'expense',
                'in': line.debit, 'out': line.credit, 'state': 'posted', 'state_label': 'مرحّل'}))
        for voucher in vouchers:
            movements.append((str(voucher.date or ''), voucher.id, {'source': 'voucher', 'date': str(voucher.date or ''),
                'name': voucher.name, 'label': voucher.memo or voucher.party_id.name or '',
                'partner': voucher.party_id.name or voucher.partner_id.name or '',
                'kind': 'expense' if voucher.kind == 'payment' else 'funding',
                'in': voucher.amount if voucher.kind == 'receipt' else 0,
                'out': voucher.amount if voucher.kind == 'payment' else 0,
                'state': voucher.abroj_stage, 'state_label': labels.get(voucher.abroj_stage, ''),
                'pending': voucher in pending}))
        movements.sort(key=lambda row: (row[0], row[1]), reverse=True)
        return {'configured': True, 'available': True, 'journal': journal.display_name or '',
                'account': account.display_name, 'funded': float(funded), 'spent': float(spent),
                'balance': float(funded - spent), 'pending_amount': float(pending_amount),
                'pending_count': len(pending), 'expected_balance': float(funded - spent - pending_amount),
                'movements': [row[2] for row in movements[:300]]}

    def _abroj_data(self, *args, **kwargs):
        data = super()._abroj_data(*args, **kwargs)
        data['custody'] = self._abroj_custody_data()
        return data


class VoucherCustody(models.Model):
    _inherit = 'abroj.contracting.voucher'

    abroj_is_custody = fields.Boolean(
        string='سند عهدة', compute='_compute_abroj_is_custody',
        search='_search_abroj_is_custody')

    @api.depends('project_id', 'project_id.company_id',
                 'project_id.abroj_custody_journal_id',
                 'project_id.abroj_custody_account_id', 'company_id',
                 'journal_id', 'journal_id.company_id', 'journal_id.default_account_id',
                 'payment_id.journal_id', 'payment_id.journal_id.company_id',
                 'payment_id.journal_id.default_account_id')
    def _compute_abroj_is_custody(self):
        for voucher in self:
            # Only inspect configuration and journal metadata with elevated access.
            record = voucher.sudo()
            project = record.project_id
            journals = record.journal_id | record.payment_id.journal_id
            journals = journals.filtered(lambda j: j.company_id == record.company_id)
            if project.abroj_custody_journal_id:
                voucher.abroj_is_custody = project.abroj_custody_journal_id in journals
            else:
                account = project.abroj_custody_account_id
                voucher.abroj_is_custody = bool(account and journals.filtered(
                    lambda j: j.default_account_id == account))

    @api.model
    def _search_abroj_is_custody(self, operator, value):
        from odoo.fields import Domain

        if operator in ('in', 'not in'):
            values = {bool(item) for item in value}
            if len(values) != 1:
                match_all = bool(values) == (operator == 'in')
                return [] if match_all else [('id', '=', 0)]
            value = values.pop()
            operator = '=' if operator == 'in' else '!='
        if operator not in ('=', '!='):
            raise ValueError('Unsupported custody search operator: %s' % operator)

        projects = self.env['project.project'].sudo().with_context(active_test=False).search([
            '|', ('abroj_custody_journal_id', '!=', False),
            ('abroj_custody_account_id', '!=', False)])
        domains = []
        for project in projects:
            journal = project.abroj_custody_journal_id
            if journal and journal.company_id != project.company_id:
                continue
            if journal:
                journal_domain = [('journal_id', '=', journal.id)]
                payment_domain = [('payment_id.journal_id', '=', journal.id)]
            else:
                account_id = project.abroj_custody_account_id.id
                journal_domain = [('journal_id.default_account_id', '=', account_id),
                                  ('journal_id.company_id', '=', project.company_id.id)]
                payment_domain = [('payment_id.journal_id.default_account_id', '=', account_id),
                                  ('payment_id.journal_id.company_id', '=', project.company_id.id)]
            domains.append(Domain.AND([
                [('project_id', '=', project.id), ('company_id', '=', project.company_id.id)],
                Domain.OR([journal_domain, payment_domain])]))
        domain = Domain.OR(domains) if domains else Domain('id', '=', 0)
        return list(domain if bool(value) == (operator == '=') else ~domain)
