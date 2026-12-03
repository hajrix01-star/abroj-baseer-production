import base64
import io
from datetime import datetime, time, timedelta
from decimal import Decimal

import pytz
import xlsxwriter
from xlsxwriter.utility import xl_col_to_name

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, ValidationError

OFFICIAL_FIELDS = frozenset(
    {
        'official_custody',
        'official_custody_date',
        'official_cash',
        'official_counted_cash',
        'official_counted_incomplete',
        'official_counted_cash_note',
        'official_custody_note',
        'official_cash_note',
        'official_fetched_at',
        'official_sessions_count',
    }
)
INPUTS = ('custody_amount', 'purchases_amount', 'cash_sales_amount', 'cash_purchases_amount')
MONEY_COLUMNS = (
    'custody_amount',
    'purchases_amount',
    'rep_remaining',
    'cash_sales_amount',
    'cash_purchases_amount',
    'till_remaining',
    'official_custody',
    'custody_difference',
    'official_cash',
    'cash_difference',
)


class CustodyCashCheck(models.Model):
    _name = 'baseer.custody.cash.check'
    _description = 'Custody and cash reconciliation'
    _check_company_auto = True
    _order = 'date desc, id desc'

    name = fields.Char(default='New', readonly=True, copy=False)
    company_id = fields.Many2one(
        'res.company', required=True, default=lambda self: self.env.company, index=True
    )
    currency_id = fields.Many2one(related='company_id.currency_id')
    date = fields.Date(required=True, default=fields.Date.context_today)
    user_id = fields.Many2one(
        'res.users', default=lambda self: self.env.user, readonly=True, required=True
    )
    representative_partner_id = fields.Many2one(
        'res.partner',
        string='Purchase representative',
        domain="[('is_purchase_representative', '=', True)]",
        check_company=True,
    )
    custody_amount = fields.Monetary(string='Custody amount', required=True, default=0)
    purchases_amount = fields.Monetary(string='Purchases amount', required=True, default=0)
    cash_sales_amount = fields.Monetary(string='Cash sales amount', required=True, default=0)
    cash_purchases_amount = fields.Monetary(
        string='Cash purchases amount', required=True, default=0
    )
    rep_remaining = fields.Monetary(
        string='Remaining with purchase representative', compute='_compute_results', store=True
    )
    official_remaining = fields.Monetary(
        string='Remaining from official custody', compute='_compute_results', store=True
    )
    till_remaining = fields.Monetary(
        string='Cash remaining in till', compute='_compute_results', store=True
    )
    official_custody = fields.Monetary(string='Official custody', readonly=True, copy=False)
    official_custody_date = fields.Date(string='Custody added on', readonly=True, copy=False)
    official_cash = fields.Monetary(string='Official cash in till', readonly=True, copy=False)
    official_counted_cash = fields.Monetary(string='Actual till count', readonly=True, copy=False)
    official_counted_incomplete = fields.Boolean(string='Till count incomplete', readonly=True, copy=False)
    official_counted_cash_note = fields.Char(string='Till count status', readonly=True, copy=False)
    official_custody_note = fields.Char(string='Custody source', readonly=True, copy=False)
    official_cash_note = fields.Char(string='Cash source', readonly=True, copy=False)
    official_fetched_at = fields.Datetime(
        string='Official figures fetched at', readonly=True, copy=False
    )
    official_sessions_count = fields.Integer(string='POS sessions used', readonly=True, copy=False)
    custody_difference = fields.Monetary(
        string='Custody difference', compute='_compute_results', store=True
    )
    cash_difference = fields.Monetary(
        string='Till difference', compute='_compute_results', store=True
    )
    system_cash_match = fields.Monetary(
        string='System cash match', compute='_compute_results', store=True
    )
    notes = fields.Text(string='Notes')

    @api.model
    def _available_representatives(self, company):
        return self.env['res.partner'].sudo().with_company(company).search([
            ('is_purchase_representative', '=', True),
            ('company_id', 'in', [False, company.id]),
            ('is_company', '=', False),
            ('parent_id', '=', False),
            ('active', '=', True),
        ])

    @api.model
    def default_get(self, fields_list):
        values = super().default_get(fields_list)
        if 'company_id' in fields_list:
            values['company_id'] = self.env.company.id
        requested = OFFICIAL_FIELDS.intersection(fields_list)
        defaults = super().default_get(['company_id', 'date', 'representative_partner_id'])
        defaults.update({key: values[key] for key in defaults if key in values})
        defaults['company_id'] = self.env.company.id
        if (defaults.get('company_id') and 'representative_partner_id' not in defaults
                and 'default_representative_partner_id' not in self.env.context):
            reps = self._available_representatives(self.env['res.company'].browse(defaults['company_id']))
            if len(reps) == 1:
                defaults['representative_partner_id'] = reps.id
                if 'representative_partner_id' in fields_list:
                    values['representative_partner_id'] = reps.id
        if requested and defaults.get('company_id') and defaults.get('date'):
            preview = self.new(defaults)
            preview._fetch_official_figures()
            values.update({key: preview[key] for key in requested})
        return values

    @api.depends(*INPUTS, 'official_custody', 'official_cash', 'currency_id')
    def _compute_results(self):
        for record in self:
            rnd = record.currency_id.round if record.currency_id else lambda x: x
            record.rep_remaining = rnd(
                float(
                    Decimal(str(record.custody_amount or 0))
                    - Decimal(str(record.purchases_amount or 0))
                )
            )
            record.official_remaining = rnd(
                float(Decimal(str(record.official_custody or 0)) - Decimal(str(record.purchases_amount or 0)))
            )
            record.till_remaining = rnd(
                float(
                    Decimal(str(record.cash_sales_amount or 0))
                    - Decimal(str(record.cash_purchases_amount or 0))
                )
            )
            record.custody_difference = rnd(record.rep_remaining - record.official_custody)
            record.cash_difference = rnd(record.till_remaining - record.official_cash)
            record.system_cash_match = rnd(
                float(Decimal(str(record.official_cash or 0)) - Decimal(str(record.cash_sales_amount or 0)))
            )

    @api.constrains(*INPUTS)
    def _check_inputs(self):
        for record in self:
            if any((record[name] or 0) < 0 for name in INPUTS):
                raise ValidationError(_('Entered amounts must be zero or greater.'))

    @api.constrains('company_id')
    def _check_authorized_company(self):
        for record in self:
            if record.company_id not in self.env.user.company_ids:
                raise AccessError(_('The company is not available to you.'))

    def _authorize_fetch(self):
        user = self.env.user
        if not (
            self.env.su
            or any(
                user.has_group('baseer_access_roles.' + group)
                for group in (
                    'group_owner',
                    'group_accountant',
                    'group_cashier',
                    'group_pos_cashier',
                )
            )
            or user.has_group('base.group_system')
        ):
            raise AccessError(_('You cannot fetch official figures.'))
        if any(record.company_id not in user.company_ids for record in self):
            raise AccessError(_('The company is not available to you.'))

    def _matching_pos_sessions(self, tz):
        self.ensure_one()
        zone = pytz.timezone(tz or 'UTC')
        day = self.date or fields.Date.context_today(self)
        start = (
            zone.localize(datetime.combine(day, time.min))
            .astimezone(pytz.UTC)
            .replace(tzinfo=None)
        )
        end = (
            zone.localize(datetime.combine(day + timedelta(days=1), time.min))
            .astimezone(pytz.UTC)
            .replace(tzinfo=None)
        )
        sessions = (
            self.env['pos.session']
            .sudo()
            .search(
                [
                    ('company_id', '=', self.company_id.id),
                    ('start_at', '>=', start),
                    ('start_at', '<', end),
                ]
            )
            .filtered(lambda session: session.payment_method_ids.filtered('is_cash_count'))
        )
        return sessions

    def _counted_cash_values(self, sessions):
        self.ensure_one()
        # Monetary fields read SQL NULL as 0.0, so inspect NULL separately;
        # an explicitly counted zero remains a valid closing balance.
        sessions.flush_recordset(['cash_register_balance_end_real', 'state'])
        missing = False
        if sessions:
            self.env.cr.execute(
                'SELECT 1 FROM pos_session WHERE id IN %s AND cash_register_balance_end_real IS NULL LIMIT 1',
                [tuple(sessions.ids)],
            )
            missing = bool(self.env.cr.fetchone())
        incomplete = missing or any(session.state != 'closed' for session in sessions)
        return {
            'official_counted_cash': False if incomplete else self.company_id.currency_id.round(
                sum(s.cash_register_balance_end_real - s.cash_register_balance_start for s in sessions)
            ),
            'official_counted_incomplete': incomplete,
            'official_counted_cash_note': _('A POS session is open or its till has not been counted yet.') if incomplete else False,
        }

    def _fill_counted_cash_snapshot(self):
        for record in self:
            sessions = record._matching_pos_sessions(record.user_id.tz or 'Asia/Riyadh')
            values = record._counted_cash_values(sessions)
            super(CustodyCashCheck, record.sudo()).write(values)

    def _fetch_official_figures(self):
        """Read the advance available balance now and POS cash movement on local start day.

        Custody uses _baseer_representative_available_amount; POS uses cash-register
        theoretical end less start for sessions with an is_cash_count payment method.
        """
        self._authorize_fetch()
        for record in self:
            company = record.company_id
            representatives = record.representative_partner_id.sudo()
            if not representatives:
                representatives = self._available_representatives(company)
            advance = self.env['baseer.procurement.representative.advance'].sudo()
            custody = sum(
                (
                    advance._baseer_representative_available_amount(company, rep)
                    for rep in representatives
                ),
                Decimal('0'),
            )
            latest_funding = advance.search(
                [
                    ('company_id', '=', company.id),
                    ('representative_partner_id', 'in', representatives.ids),
                    ('movement_type', '=', 'funding'),
                    ('state', '=', 'posted'),
                ],
                order='movement_date desc, id desc', limit=1,
            )
            sessions = record._matching_pos_sessions(self.env.user.tz or 'UTC')
            names = ', '.join(sessions[:5].mapped('name'))
            if len(sessions) > 5:
                names += _(' and %(count)s more', count=len(sessions) - 5)
            record.update(
                {
                    **record._counted_cash_values(sessions),
                    'official_custody': company.currency_id.round(float(custody)),
                    'official_custody_date': latest_funding.movement_date or False,
                    'official_cash': company.currency_id.round(
                        sum(
                            s.cash_register_balance_end - s.cash_register_balance_start
                            for s in sessions
                        )
                    ),
                    'official_custody_note': (
                        _('Custody balance at refresh time for one representative.')
                        if record.representative_partner_id
                        else _(
                            'Total representative balances at refresh time — representative count: %(count)s',
                            count=len(representatives),
                        )
                    ),
                    'official_cash_note': (
                        _('POS sessions: %(names)s', names=names)
                        if sessions
                        else _('No POS session on this date.')
                    ),
                    'official_sessions_count': len(sessions),
                    'official_fetched_at': fields.Datetime.now(),
                }
            )

    @api.onchange('date', 'representative_partner_id')
    def _onchange_official_figures(self):
        for record in self:
            if record.company_id and record.date:
                record._fetch_official_figures()

    def _refresh_snapshot(self):
        self.check_access('write')
        self._authorize_fetch()
        for record in self:
            # Compute on a transient copy, then bypass this model's public write guard.
            preview = self.new(
                {
                    'company_id': record.company_id.id,
                    'date': record.date,
                    'representative_partner_id': record.representative_partner_id.id,
                }
            )
            preview._fetch_official_figures()
            values = {key: preview[key] for key in OFFICIAL_FIELDS}
            super(CustodyCashCheck, record.sudo()).write(values)

    @api.model_create_multi
    def create(self, vals_list):
        if any(
            OFFICIAL_FIELDS.intersection(vals) or {'user_id', 'create_uid', 'official_remaining', 'system_cash_match'}.intersection(vals)
            for vals in vals_list
        ):
            raise AccessError(_('Official figures and user cannot be set manually.'))
        for vals in vals_list:
            if vals.get('company_id') and vals['company_id'] != self.env.company.id:
                raise AccessError(_('The company is fixed to the active company.'))
            vals['company_id'] = self.env.company.id
            vals['name'] = (
                self.env['ir.sequence'].next_by_code('baseer.custody.cash.check') or 'New'
            )
        records = super().create(vals_list)
        records._refresh_snapshot()
        return records

    def write(self, vals):
        if OFFICIAL_FIELDS.intersection(vals) or {'user_id', 'create_uid', 'official_remaining', 'system_cash_match'}.intersection(vals):
            raise AccessError(_('Official figures and user cannot be set manually.'))
        if 'company_id' in vals and any(record.company_id.id != vals['company_id'] for record in self):
            raise AccessError(_('The company is fixed to the active company.'))
        result = super().write(vals)
        if {'date', 'company_id', 'representative_partner_id'}.intersection(vals):
            self._refresh_snapshot()
        return result

    @api.model
    def action_new_dialog(self, *args, **kwargs):
        return self._dialog_action(False)

    def action_open_dialog(self, *args, **kwargs):
        self.ensure_one()
        self.check_access('read')
        return self._dialog_action(self.id)

    @api.model
    def _dialog_action(self, record_id):
        view = self.env.ref('baseer_custody_cash_check.view_check_dialog_form')
        return {
            'type': 'ir.actions.act_window',
            'name': _('Custody and cash reconciliation'),
            'res_model': self._name,
            'view_mode': 'form',
            'views': [(view.id, 'form')],
            'view_id': view.id,
            'target': 'new',
            'res_id': record_id,
            'context': {'dialog_size': 'medium'},
        }

    def action_refresh_official(self):
        self._refresh_snapshot()
        return True

    def action_export_pdf(self):
        self.check_access('read')
        return self.env.ref('baseer_custody_cash_check.action_report').report_action(
            self, config=False
        )

    def _export_xlsx_bytes(self):
        self.check_access('read')
        buffer = io.BytesIO()
        book = xlsxwriter.Workbook(buffer, {'in_memory': True})
        sheet = book.add_worksheet('مطابقة العهدة والكاش')
        sheet.right_to_left()
        sheet.freeze_panes(1, 5)
        sheet.set_column(0, 15, 20)
        header = book.add_format({'bold': True, 'bg_color': '#25364B', 'font_color': 'white'})
        number = book.add_format({'num_format': '#,##0.00;[Red]-#,##0.00'})
        datefmt = book.add_format({'num_format': 'yyyy-mm-dd'})
        labels = [
            'المرجع',
            'التاريخ',
            'الشركة',
            'المستخدم',
            'المندوب',
            'قيمة العهدة',
            'قيمة المشتريات',
            'الباقي مع المندوب',
            'قيمة البيع النقدي',
            'قيمة الشراء النقدي',
            'الكاش الباقي في الصندوق',
            'العهدة الرسمية',
            'تاريخ إضافة العهدة',
            'فرق العهدة',
            'النقد الرسمي',
            'فرق الصندوق',
            'ملاحظات',
        ]
        for col, label in enumerate(labels):
            sheet.write(0, col, label, header)
        for row, record in enumerate(self, 1):
            for col, value in enumerate(
                [
                    record.name,
                    record.date,
                    record.company_id.name,
                    record.user_id.name,
                    record.representative_partner_id.name or 'كل المندوبين',
                ]
            ):
                sheet.write(row, col, value, datefmt if col == 1 else None)
            for index, field in enumerate(MONEY_COLUMNS, 5):
                col = index if index <= 11 else index + 1
                sheet.write_number(row, col, record[field], number)
            if record.official_custody_date:
                sheet.write_datetime(row, 12, record.official_custody_date, datefmt)
            shortage = any(
                record[field] < 0
                for field in (
                    'rep_remaining',
                    'till_remaining',
                    'custody_difference',
                    'cash_difference',
                )
            )
            sheet.write(
                row, 16, ' — '.join(filter(None, [record.notes, 'عجز' if shortage else '']))
            )
        row = len(self) + 1
        sheet.write(row, 0, 'الإجمالي', header)
        for index, field in enumerate(MONEY_COLUMNS, 5):
            col = index if index <= 11 else index + 1
            letter = xl_col_to_name(col)
            sheet.write_formula(
                row, col, f'=SUM({letter}2:{letter}{row})', number, sum(self.mapped(field))
            )
        book.close()
        return (
            buffer.getvalue(),
            f'custody-cash-reconciliation-{fields.Date.context_today(self)}.xlsx',
        )

    def action_export_xlsx(self):
        content, filename = self._export_xlsx_bytes()
        attachment = self.env['ir.attachment'].create(
            {
                'name': filename,
                'datas': base64.b64encode(content),
                'mimetype': 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
                'res_model': self._name,
                'res_id': self.id if len(self) == 1 else 0,
            }
        )
        return {
            'type': 'ir.actions.act_url',
            'url': '/web/content/%s?download=true' % attachment.id,
            'target': 'new',
        }
