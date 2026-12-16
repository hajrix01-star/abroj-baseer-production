from collections import defaultdict
from datetime import timedelta
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import logging

from psycopg2.errors import UniqueViolation

from odoo import Command, api, fields, models, tools, _
from odoo.exceptions import AccessError, UserError, ValidationError


ZERO = Decimal(0)
CENT = Decimal('0.01')
MAX_RECONCILIATION_INPUTS = 100
_logger = logging.getLogger(__name__)
_CONFIRMED_EDIT_TOKEN = object()
CONFIRMED_EDIT_FIELDS = frozenset({
    'note', 'deposit_amount', 'skewer_deposit', 'cash_line_ids', 'custody_line_ids', 'terminal_ids',
})
SESSION_INDEX = 'baseer_end_day_report_session_once'
SHAMI_COMPANY_REGISTRY = '2052101254'
SOURCE_CHOICES = {
    'pos.session': 'baseer.end.day.session.choice',
    'pos.payment.method': 'baseer.end.day.method.choice',
}
CHOICE_INPUTS = {
    'session_choice_ids': 'session_ids',
    'card_method_choice_ids': 'card_method_ids',
}
MONTH_FIELDS = [
    'custody_month_deposits', 'custody_month_expenses', 'custody_remaining',
    'purchases_month_total', 'sales_month_total', 'purchases_month_ratio',
    'has_purchases_month_ratio',
]
REPORT_INPUT_FIELDS = frozenset({
    'company_id', 'business_date', 'session_ids', 'card_method_ids', 'deposit_amount', 'skewer_deposit',
    'cash_line_ids', 'custody_line_ids', 'terminal_ids', 'note',
})
TERMINAL_INPUT_FIELDS = frozenset({'name', 'amount', 'method_choice_id'})
EXPENSE_INPUT_FIELDS = frozenset({'type', 'item_id', 'supplier_id', 'employee_id', 'amount',
                                  'weight_kg', 'gas_cylinder_count', 'invoice_reference', 'note', 'client_entry_key', 'receipt_uploads',
                                  'create_vendor_bill',
                                  'receipt_remove_ids'})
REPORT_ENTRY_FIELDS = {
    'terminal_ids': (TERMINAL_INPUT_FIELDS, None),
    'cash_line_ids': (EXPENSE_INPUT_FIELDS, 'cash'),
    'custody_line_ids': (EXPENSE_INPUT_FIELDS, 'custody'),
}


def _decimal(amount):
    return Decimal(str(amount or 0))


def _validate_money(amount, translate, *, positive=False):
    try:
        number = _decimal(amount)
    except (InvalidOperation, ValueError):
        raise ValidationError(translate('Enter a valid amount.')) from None
    if (not number.is_finite() or number < ZERO or (positive and not number)
            or number.as_tuple().exponent < -2):
        raise ValidationError(translate('Enter a valid amount with no more than two decimal places.'))


def _validated_gas_cylinder_count(value, translate):
    if value is None or value is False:
        return 0
    if type(value) is not int or not 0 <= value <= 2_147_483_647:
        raise ValidationError(translate('Enter a valid whole number of gas cylinders.'))
    return value


def _validated_weight(value, translate):
    try:
        weight = _decimal(value)
    except (InvalidOperation, ValueError):
        raise ValidationError(translate('Enter a valid weight with no more than two decimal places.')) from None
    if not weight.is_finite() or weight < ZERO or weight >= 10_000_000 or weight.as_tuple().exponent < -2:
        raise ValidationError(translate('Enter a valid weight with no more than two decimal places.'))
    return weight


def _reconciliation_amount(amount, translate):
    if (not isinstance(amount, str) or not amount or len(amount) > 20
            or any(char not in '0123456789.' for char in amount)):
        raise ValidationError(translate('Provide valid device amounts for the selected payment methods.'))
    _validate_money(amount, translate)
    return _decimal(amount)


def _percentage(numerator, denominator):
    if not denominator:
        return ZERO
    return (numerator * 100 / denominator).quantize(CENT, rounding=ROUND_HALF_UP)


def _currency_amount(currency, amount):
    step = _decimal(currency.rounding) or CENT
    return (_decimal(amount) / step).quantize(Decimal(1), rounding=ROUND_HALF_UP) * step


def _session_business_date(session):
    company = session.company_id
    # An authorized source can carry an exact date from the optional summary add-on.
    summary = session.baseer_summary_id if 'baseer_summary_id' in session._fields else False
    if summary and summary.company_id == company and summary.session_id.id == session.id:
        return summary.business_date
    timezone = company.partner_id.tz or ('Asia/Riyadh' if company.country_id.code == 'SA' else 'UTC')
    timestamp = session.start_at or session.create_date
    return fields.Datetime.context_timestamp(session.with_context(tz=timezone), timestamp).date()


class EndDayReport(models.Model):
    _name = 'baseer.end.day.report'
    _description = 'End-of-Day Report'
    _order = 'business_date desc, id desc'
    _check_company_auto = True

    name = fields.Char(compute='_compute_name')
    company_id = fields.Many2one('res.company', required=True, index=True,
                                 default=lambda self: self.env.company, ondelete='restrict')
    currency_id = fields.Many2one(related='company_id.currency_id')
    business_date = fields.Date(required=True, index=True, default=fields.Date.context_today)
    session_ids = fields.Many2many('baseer.end.day.session.choice', 'baseer_end_day_report_session_rel',
                                  'report_id', 'session_id', check_company=True)
    card_method_ids = fields.Many2many('baseer.end.day.method.choice', 'baseer_end_day_report_card_rel',
                                      'report_id', 'method_id', string='Card Payment Methods',
                                      check_company=True)
    session_choice_ids = fields.Many2many('baseer.end.day.session.choice', string='POS Sessions',
                                         compute='_compute_session_choices', inverse='_inverse_session_choices')
    card_method_choice_ids = fields.Many2many('baseer.end.day.method.choice', string='Card Payment Methods',
                                             compute='_compute_card_choices', inverse='_inverse_card_choices')
    session_labels = fields.Char(compute='_compute_session_choices')
    state = fields.Selection([('draft', 'Draft'), ('confirmed', 'Confirmed')],
                             default='draft', required=True, readonly=True, copy=False)
    can_delete_draft = fields.Boolean(compute='_compute_can_delete_draft')
    can_delete_confirmed = fields.Boolean(compute='_compute_can_delete_confirmed')
    can_edit_confirmed = fields.Boolean(compute='_compute_can_edit_confirmed')
    correction_revision = fields.Integer(readonly=True, copy=False)
    prepared_by_id = fields.Many2one('res.users', required=True, readonly=True,
                                     default=lambda self: self.env.user, copy=False)
    sales_refreshed_at = fields.Datetime(readonly=True, copy=False)
    note = fields.Text()
    deposit_amount = fields.Monetary(string='Custody Deposit')
    skewer_deposit = fields.Monetary(string='Refundable Skewer Deposit')
    show_skewer_deposit = fields.Boolean(compute='_compute_show_skewer_deposit')
    line_ids = fields.One2many('baseer.end.day.line', 'report_id', readonly=True)
    cash_line_ids = fields.One2many('baseer.end.day.line', 'report_id',
                                   domain=[('type', '=', 'cash')], string='Cash Purchases')
    custody_line_ids = fields.One2many('baseer.end.day.line', 'report_id',
                                      domain=[('type', '=', 'custody')], string='Custody Purchases')
    terminal_ids = fields.One2many('baseer.end.day.terminal', 'report_id')
    payment_line_ids = fields.One2many('baseer.end.day.payment', 'report_id', readonly=True, copy=False)

    sales_total = fields.Monetary(readonly=True, copy=False)
    card_total = fields.Monetary(compute='_compute_terminal_balance')
    terminal_total = fields.Monetary(compute='_compute_terminal_balance')
    card_difference = fields.Monetary(compute='_compute_terminal_balance')
    cash_total = fields.Monetary(compute='_compute_expense_totals', store=True)
    custody_total = fields.Monetary(compute='_compute_expense_totals', store=True)
    purchases_total = fields.Monetary(compute='_compute_expense_totals', store=True)
    purchases_ratio = fields.Float(compute='_compute_purchases_ratio', digits=(16, 2))
    has_purchases_ratio = fields.Boolean(compute='_compute_purchases_ratio')
    custody_month_deposits = fields.Monetary(compute='_compute_month_totals')
    custody_month_expenses = fields.Monetary(compute='_compute_month_totals')
    custody_remaining = fields.Monetary(compute='_compute_month_totals')
    purchases_month_total = fields.Monetary(compute='_compute_month_totals')
    sales_month_total = fields.Monetary(compute='_compute_month_totals')
    purchases_month_ratio = fields.Float(compute='_compute_month_totals', digits=(16, 2))
    has_purchases_month_ratio = fields.Boolean(compute='_compute_month_totals')

    _daily_unique = models.Constraint('UNIQUE(company_id, business_date)',
                                      'An end-of-day report already exists for this company and date.')

    def init(self):
        # The ORM relation's unique pair alone allows the same session in two reports.
        self.env.cr.execute('''
            CREATE UNIQUE INDEX IF NOT EXISTS baseer_end_day_report_session_once
              ON baseer_end_day_report_session_rel (session_id)
        ''')

    @api.depends('business_date')
    def _compute_name(self):
        for report in self:
            report.name = fields.Date.to_string(report.business_date) if report.business_date else False

    @api.model
    def _allows_skewer_deposit(self, company):
        return company.company_registry == SHAMI_COMPANY_REGISTRY

    @api.depends('company_id.company_registry')
    def _compute_show_skewer_deposit(self):
        for report in self:
            report.show_skewer_deposit = self._allows_skewer_deposit(report.company_id)

    @api.model
    def default_get(self, fields_list):
        defaults = super().default_get(fields_list)
        if 'show_skewer_deposit' in fields_list:
            defaults['show_skewer_deposit'] = self._allows_skewer_deposit(self.env.company)
        return defaults

    @api.depends('state', 'company_id')
    @api.depends_context('company', 'uid')
    def _compute_can_delete_draft(self):
        for report in self:
            report.can_delete_draft = (report.state == 'draft' and report.company_id == self.env.company
                                       and report.has_access('unlink'))

    @api.depends('state', 'company_id')
    @api.depends_context('company', 'uid')
    def _compute_can_delete_confirmed(self):
        for report in self:
            report.can_delete_confirmed = (report.state == 'confirmed' and report.company_id == self.env.company
                                           and report.has_access('write'))

    @api.depends('state', 'company_id')
    @api.depends_context('company', 'uid')
    def _compute_can_edit_confirmed(self):
        for report in self:
            report.can_edit_confirmed = report._can_edit_confirmed()

    def _can_edit_confirmed(self):
        self.ensure_one()
        user = self.env.user
        return (self.state == 'confirmed' and self.company_id == self.env.company
                and (user.has_group('account.group_account_invoice') or user.has_group('base.group_system'))
                and self.has_access('write'))

    @api.depends('session_ids')
    def _compute_session_choices(self):
        for report in self:
            report.session_choice_ids = report.session_ids
            report.session_labels = ', '.join(report.session_ids.mapped('name'))

    def _inverse_session_choices(self):
        for report in self:
            report.session_ids = [Command.set(report.session_choice_ids.ids)]

    @api.depends('card_method_ids')
    def _compute_card_choices(self):
        for report in self:
            report.card_method_choice_ids = report.card_method_ids

    def _inverse_card_choices(self):
        for report in self:
            report.card_method_ids = [Command.set(report.card_method_choice_ids.ids)]

    @api.depends('card_method_ids', 'payment_line_ids.amount', 'payment_line_ids.payment_method_id',
                 'terminal_ids.amount', 'terminal_ids.method_choice_id')
    def _compute_terminal_balance(self):
        for report in self:
            attributed = report.terminal_ids.method_choice_id
            methods = attributed
            if not attributed or any(not line.method_choice_id for line in report.terminal_ids):
                methods |= report.card_method_ids
            card = sum((_decimal(line.amount) for line in report.payment_line_ids
                        if line.payment_method_id in methods), ZERO)
            terminals = sum((_decimal(line.amount) for line in report.terminal_ids), ZERO)
            report.card_total = card
            report.terminal_total = terminals
            report.card_difference = terminals - card

    @api.depends('line_ids.amount', 'line_ids.type', 'line_ids.item_id.is_advance')
    def _compute_expense_totals(self):
        for report in self:
            report.cash_total = sum((_decimal(line.amount) for line in report.line_ids if line.type == 'cash'), ZERO)
            report.custody_total = sum((_decimal(line.amount) for line in report.line_ids
                                        if line.type == 'custody'), ZERO)
            report.purchases_total = sum((_decimal(line.amount) for line in report.line_ids
                                           if not line.item_id.is_advance), ZERO)

    @api.depends('purchases_total', 'sales_total')
    def _compute_purchases_ratio(self):
        for report in self:
            sales = _decimal(report.sales_total)
            report.has_purchases_ratio = bool(sales)
            report.purchases_ratio = _percentage(_decimal(report.purchases_total), sales)

    @api.depends('company_id', 'business_date', 'deposit_amount', 'custody_total',
                 'purchases_total', 'sales_total')
    @api.depends_context('company', 'uid')
    def _compute_month_totals(self):
        groups = defaultdict(lambda: self.browse())
        for report in self.filtered(lambda report: report.company_id and report.business_date):
            groups[(report.company_id, report.business_date.replace(day=1))] |= report

        for report in self:
            report.update(dict.fromkeys(MONTH_FIELDS, 0))

        for (company, month_start), reports in groups.items():
            # Confirmed predecessors are read as of the report business date.
            # A later confirmation of an earlier day deliberately updates the
            # view and reprint's cumulative figures, not any saved daily inputs.
            predecessors = self.search_fetch([
                ('company_id', '=', company.id),
                ('business_date', '>=', month_start),
                ('business_date', '<', max(reports.mapped('business_date'))),
                ('state', '=', 'confirmed'),
            ], ['business_date', 'deposit_amount', 'custody_total', 'purchases_total', 'sales_total'])
            for report in reports:
                previous = predecessors.filtered(lambda day: day.business_date < report.business_date)
                deposits = sum(map(_decimal, previous.mapped('deposit_amount')), _decimal(report.deposit_amount))
                expenses = sum(map(_decimal, previous.mapped('custody_total')), _decimal(report.custody_total))
                purchases = sum(map(_decimal, previous.mapped('purchases_total')), _decimal(report.purchases_total))
                sales = sum(map(_decimal, previous.mapped('sales_total')), _decimal(report.sales_total))
                report.custody_month_deposits = deposits
                report.custody_month_expenses = expenses
                report.custody_remaining = deposits - expenses
                report.purchases_month_total = purchases
                report.sales_month_total = sales
                report.has_purchases_month_ratio = bool(sales)
                report.purchases_month_ratio = _percentage(purchases, sales)

    def _invalidate_month_totals(self):
        self.invalidate_model(MONTH_FIELDS, flush=False)

    def _check_active_company(self):
        if any(report.company_id != self.env.company for report in self):
            raise AccessError(_('Switch to the company that owns this report.'))

    def _check_input(self, values):
        if set(values) - REPORT_INPUT_FIELDS:
            raise AccessError(_('Report totals and confirmation are managed by the system.'))
        if 'company_id' in values and values['company_id'] != self.env.company.id:
            raise AccessError(_('Select the active company.'))
        for field in ('deposit_amount', 'skewer_deposit'):
            if field in values:
                _validate_money(values[field], self.env._)
        if _decimal(values.get('skewer_deposit')) and not self._allows_skewer_deposit(self.env.company):
            raise ValidationError(_('Refundable skewer deposit is unavailable for this company.'))

    def _normalize_choice_inputs(self, values):
        result = dict(values)
        for choice, native in CHOICE_INPUTS.items():
            if choice in result:
                if native in result:
                    raise ValidationError(_('Provide a single source selection.'))
                result[native] = result.pop(choice)
        return result

    def _normalize_entry_commands(self, values):
        for field, (allowed_fields, entry_type) in REPORT_ENTRY_FIELDS.items():
            if field not in values:
                continue
            commands = values[field]
            if not isinstance(commands, (list, tuple)):
                raise AccessError(_('Add, edit or remove entries from this report only.'))
            existing_ids = set()
            if self:
                self.invalidate_recordset([field], flush=False)
                existing_ids = set(self[field].ids)
            checked = []
            for command in commands:
                if not isinstance(command, (list, tuple)) or len(command) != 3:
                    raise AccessError(_('Add, edit or remove entries from this report only.'))
                action, entry_id, data = command
                if action in (Command.UPDATE, Command.DELETE, Command.UNLINK):
                    if type(entry_id) is not int or entry_id not in existing_ids:
                        raise AccessError(_('Add, edit or remove entries from this report only.'))
                elif action != Command.CREATE or entry_id != 0:
                    raise AccessError(_('Add, edit or remove entries from this report only.'))
                if action in (Command.CREATE, Command.UPDATE) and (
                    not isinstance(data, dict) or set(data) - allowed_fields
                    or (entry_type and data.get('type', entry_type) != entry_type)
                ):
                    raise AccessError(_('Add, edit or remove entries from this report only.'))
                if action == Command.CREATE and entry_type:
                    data = dict(data, type=entry_type)
                checked.append((action, entry_id, data))
            values[field] = checked

    @api.model
    def _source_selection(self, commands, current_ids=()):
        if commands and not isinstance(commands, (list, tuple)):
            raise ValidationError(_('Select existing sessions or payment methods.'))
        selected = set(current_ids)
        for command in commands or ():
            if not isinstance(command, (list, tuple)) or len(command) != 3:
                raise ValidationError(_('Select existing sessions or payment methods.'))
            action, record_id, ids = command
            if action == Command.SET:
                if not isinstance(ids, (list, tuple)) or any(type(i) is not int or i < 1 for i in ids):
                    raise ValidationError(_('Select existing sessions or payment methods.'))
                selected = set(ids)
            elif action == Command.CLEAR:
                selected.clear()
            elif action == Command.LINK:
                if type(record_id) is not int or record_id < 1:
                    raise ValidationError(_('Select existing sessions or payment methods.'))
                selected.add(record_id)
            elif action == Command.UNLINK:
                if type(record_id) is not int or record_id < 1:
                    raise ValidationError(_('Select existing sessions or payment methods.'))
                selected.discard(record_id)
            else:
                raise AccessError(_('This report can only link existing sessions and payment methods.'))
        return selected

    @api.model
    def _check_source_selection(self, model, selected):
        if not selected:
            return self.env[model].browse()
        company = self.env.company
        choices = self.env[SOURCE_CHOICES[model]].search([
            ('id', 'in', sorted(selected)), ('company_id', '=', company.id),
        ])
        if set(choices.ids) != selected:
            raise AccessError(_('Select sources belonging to the active company.'))
        # Native session models contain fields unrelated to reporting. Read only
        # the validated IDs internally without granting callers native access.
        return self.env[model].sudo().with_context(allowed_company_ids=[company.id]).browse(choices.ids)

    @api.model
    def _check_session_selection(self, selected, business_date, current_report=None):
        sessions = self._check_source_selection('pos.session', selected)
        if sessions and self.sudo().search_count([
            ('company_id', '=', self.env.company.id), ('session_ids', 'in', sessions.ids),
            ('id', '!=', current_report.id if current_report else False),
        ], limit=1):
            raise ValidationError(_('A selected session already belongs to a report.'))
        self._check_session_business_date(sessions, fields.Date.to_date(business_date))
        return sessions

    @api.model
    def _check_session_business_date(self, sessions, business_date):
        for session in sessions:
            if _session_business_date(session) != business_date:
                raise ValidationError(_('Select sessions whose business date matches %s.', business_date))

    def _assert_session_selection(self, expected):
        self.ensure_one()
        # Odoo can silently skip a conflicting M2M insert with ON CONFLICT DO NOTHING.
        # Read the persisted links and fail the whole change if a session was claimed.
        self.invalidate_recordset(['session_ids'])
        if set(self.session_ids.ids) != expected:
            raise ValidationError(_('A selected session already belongs to a report.'))

    def _check_sources(self):
        for report in self:
            report._check_active_company()
            sessions = self._check_source_selection('pos.session', set(report.session_ids.ids))
            methods = self._check_source_selection('pos.payment.method', set(report.card_method_ids.ids))
            actual_method_ids = set(report.payment_line_ids.payment_method_id.ids)
            configs = sessions.config_id.filtered(lambda config: config.company_id == report.company_id)
            allowed_method_ids = actual_method_ids.union(configs.payment_method_ids.ids)
            if sessions and not set(methods.ids).issubset(allowed_method_ids):
                raise ValidationError(_('Card payment methods must belong to the selected sessions.'))
            report._check_terminal_methods(report.terminal_ids.method_choice_id.ids, actual_method_ids)

    @api.model
    def _check_terminal_methods(self, selected, actual):
        if not set(selected).issubset(actual):
            raise ValidationError(_('Assign each terminal to a payment method used in the selected sessions.'))

    def _lock_report_rows(self):
        self.check_access('write')
        self._check_active_company()
        if self:
            self.env.cr.execute('''
                SELECT id FROM baseer_end_day_report WHERE id IN %s ORDER BY id FOR UPDATE
            ''', [tuple(self.ids)])
            if len(self.env.cr.fetchall()) != len(self.ids):
                raise UserError(_('This report is no longer available.'))
            self.invalidate_recordset(['state'])

    def _lock_for_edit(self):
        # Child edits, confirmation and deletion share the same row lock.
        self._lock_report_rows()
        if len(self) == 1 and self.env.context.get('baseer_eod_confirmed_edit_token') == (_CONFIRMED_EDIT_TOKEN, self.id):
            return
        if any(report.state != 'draft' for report in self):
            raise UserError(_('A confirmed end-of-day report cannot be changed.'))

    @api.model_create_multi
    def create(self, vals_list):
        company = self.env.company
        payloads, expected_sessions, terminal_commands = [], [], []
        for vals in vals_list:
            vals = self._normalize_choice_inputs(vals)
            self._check_input(vals)
            default_fields = ('business_date', 'deposit_amount', 'skewer_deposit', 'session_ids', 'card_method_ids')
            defaults = self.default_get([field for field in default_fields if field not in vals])
            values = {**defaults, **vals}
            self._check_input(values)
            self.browse()._normalize_entry_commands(values)
            sessions = self._source_selection(values.get('session_ids'))
            methods = self._source_selection(values.get('card_method_ids'))
            self._check_session_selection(sessions, values.get('business_date'))
            self._check_source_selection('pos.payment.method', methods)
            expected_sessions.append(sessions)
            terminal_commands.append(values.pop('terminal_ids', []))
            payloads.append(dict(values, company_id=company.id, state='draft', prepared_by_id=self.env.uid,
                                 session_ids=[Command.set(sorted(sessions))],
                                 card_method_ids=[Command.set(sorted(methods))],
                                 sales_total=0, payment_line_ids=[], sales_refreshed_at=False))
        try:
            with self.env.cr.savepoint():
                reports = super().create(payloads)
                for report, expected, commands in zip(reports, expected_sessions, terminal_commands):
                    report._assert_session_selection(expected)
                    if commands:
                        super(EndDayReport, report).write({'terminal_ids': commands})
                    report._refresh_sales_snapshot()
        except UniqueViolation as error:
            if error.diag.constraint_name == SESSION_INDEX:
                raise ValidationError(_('A selected session already belongs to a report.')) from None
            raise
        reports._invalidate_month_totals()
        return reports

    def write(self, vals):
        vals = self._normalize_choice_inputs(vals)
        self._check_input(vals)
        if 'company_id' in vals and any(report.company_id.id != vals['company_id'] for report in self):
            raise AccessError(_('The company of a report cannot be changed.'))
        try:
            with self.env.cr.savepoint():
                self._lock_for_edit()
                self._normalize_entry_commands(vals)
                terminal_commands = vals.pop('terminal_ids', [])
                expected_sessions = {}
                if 'session_ids' in vals:
                    expected_sessions = {
                        report.id: self._source_selection(vals['session_ids'], report.session_ids.ids)
                        for report in self
                    }
                if 'session_ids' in vals or 'business_date' in vals:
                    for report in self:
                        self._check_session_selection(
                            expected_sessions.get(report.id, set(report.session_ids.ids)),
                            vals.get('business_date', report.business_date), report,
                        )
                if 'card_method_ids' in vals:
                    for report in self:
                        methods = self._source_selection(vals['card_method_ids'], report.card_method_ids.ids)
                        self._check_source_selection('pos.payment.method', methods)
                result = super().write(vals)
                if terminal_commands:
                    super().write({'terminal_ids': terminal_commands})
                if 'session_ids' in vals or terminal_commands:
                    for report in self:
                        if report.id in expected_sessions:
                            report._assert_session_selection(expected_sessions[report.id])
                        if report.state == 'confirmed':
                            report._check_sources()
                        else:
                            report._refresh_sales_snapshot()
                elif 'card_method_ids' in vals:
                    self._check_sources()
        except UniqueViolation as error:
            if error.diag.constraint_name == SESSION_INDEX:
                raise ValidationError(_('A selected session already belongs to a report.')) from None
            raise
        self._invalidate_month_totals()
        return result

    def unlink(self):
        with self.env.cr.savepoint():
            self.check_access('unlink')
            self._lock_for_edit()
            return self._unlink_with_receipt_photos()

    def _unlink_with_receipt_photos(self):
        self.line_ids._remove_receipt_photos()
        result = super().unlink()
        self._invalidate_month_totals()
        return result

    def action_delete_confirmed(self, reason):
        self.ensure_one()
        if not isinstance(reason, str) or len(reason) > 400 or not reason.strip():
            raise ValidationError(_('Enter a deletion reason of 1 to 400 characters.'))
        with self.env.cr.savepoint():
            if not self.exists():
                raise UserError(_('This report is no longer available.'))
            self._lock_report_rows()
            if self.state != 'confirmed':
                raise UserError(_('Only an approved report can be deleted using this action.'))
            actor = self.env.user
            company = self.company_id
            authorized = self.with_context({'allowed_company_ids': [company.id]}).sudo()
            authorized.env['baseer.end.day.deletion.log'].create({
                'company_id': company.id,
                'business_date': self.business_date,
                'deleted_report_id': self.id,
                'deleted_by_id': actor.id,
                'deleted_by_name': actor.name,
                'deleted_at': fields.Datetime.now(),
                'reason': reason.strip(),
            })
            authorized._unlink_with_receipt_photos()
        return True

    @api.model
    def _read_pos_totals(self, sessions):
        if not sessions:
            return ZERO, []
        # Use one database snapshot for the sales total and payment totals.
        self.env['pos.order'].flush_model(['state', 'amount_total', 'session_id', 'company_id', 'config_id'])
        self.env['pos.payment'].flush_model(['pos_order_id', 'payment_method_id', 'amount'])
        self.env.cr.execute('''
            WITH selected_orders AS (
                SELECT o.id, o.amount_total
                  FROM pos_order o JOIN pos_session s ON s.id = o.session_id
                 WHERE o.session_id IN %s AND o.company_id = %s
                   AND o.config_id = s.config_id AND o.state NOT IN ('draft', 'cancel')
            )
            SELECT NULL AS method_id, COALESCE(SUM(amount_total::numeric), 0) FROM selected_orders
            UNION ALL
            SELECT p.payment_method_id AS method_id, SUM(p.amount::numeric)
              FROM pos_payment p JOIN selected_orders o ON o.id = p.pos_order_id
             GROUP BY p.payment_method_id
             ORDER BY method_id NULLS FIRST
        ''', [tuple(sessions.ids), self.env.company.id])
        rows = self.env.cr.fetchall()
        return rows[0][1], rows[1:]

    @api.model
    def _bank_terminal_method_ids(self, method_ids):
        company = self.env.company
        methods = self.env['pos.payment.method'].sudo().with_context(
            allowed_company_ids=[company.id], active_test=False,
        ).search([
            ('id', 'in', list(method_ids)), ('company_id', '=', company.id),
            ('journal_id.type', '=', 'bank'),
        ])
        bank_names = {'bank', 'بنك'}
        languages = {'en_US', 'ar_001'}.intersection(code for code, _name in self.env['res.lang'].get_installed())
        return {method.id for lang in languages for method in methods.with_context(lang=lang)
                if (method.name or '').strip().casefold() in bank_names}

    @api.model
    def _reconciliation_payload(self, sales, payments, settlements, *, has_open_sessions=False,
                                saved=False):
        methods = self.env['baseer.end.day.method.choice'].search_read([
            ('id', 'in', [method_id for method_id, _amount in payments]),
            ('company_id', '=', self.env.company.id),
        ], ['name'])
        names = {method['id']: method['name'] for method in methods}
        if not saved and len(names) != len(payments):
            raise AccessError(_('Select sources belonging to the active company.'))
        bank_method_ids = self._bank_terminal_method_ids(names)
        currency = self.env.company.currency_id
        result = []
        for method_id, amount in payments:
            recorded = _currency_amount(currency, amount)
            settled = settlements.get(method_id)
            result.append({
                'id': method_id,
                'name': names.get(method_id) or _('Unknown payment method'),
                'accepts_devices': method_id in bank_method_ids,
                'recorded': float(recorded),
                'settled': float(settled) if settled is not None else None,
                'difference': float(settled - recorded) if settled is not None else None,
            })
        return {
            'sales_total': float(_currency_amount(currency, sales)),
            'currency': currency.name,
            'methods': result,
            'has_open_sessions': has_open_sessions,
        }

    @api.model
    def preview_reconciliation(self, business_date, session_ids, devices=None, report_id=None):
        """Preview scoped POS totals without creating or updating a report or session."""
        report = None
        if report_id is None or report_id is False:
            self.check_access('create')
        else:
            report = self._browse_reconciliation_report(report_id, 'read')
            if report.state != 'draft':
                raise UserError(_('Read the saved reconciliation for a confirmed report.'))
        if (not isinstance(session_ids, (list, tuple)) or len(session_ids) > MAX_RECONCILIATION_INPUTS
                or any(type(session_id) is not int or session_id < 1 for session_id in session_ids)):
            raise ValidationError(_('Select existing sessions or payment methods.'))
        sessions = self._check_session_selection(set(session_ids), business_date, report)
        settlements = self._preview_settlements(devices)
        sales, payments = self._read_pos_totals(sessions)
        return self._reconciliation_payload(
            sales, payments, settlements, has_open_sessions=any(session.state != 'closed' for session in sessions),
        )

    @api.model
    def _browse_reconciliation_report(self, report_id, operation):
        if type(report_id) is not int or report_id < 1:
            raise AccessError(_('Select an available end-of-day report.'))
        report = self.browse(report_id).exists()
        if not report:
            raise AccessError(_('Select an available end-of-day report.'))
        report.check_access(operation)
        report._check_active_company()
        return report

    @api.model
    def save_reconciliation_report(self, values, report_id=False, confirm=True, expected_devices=None):
        """Commit the report inputs and confirmation together or roll them all back."""
        if not isinstance(values, dict) or type(confirm) is not bool:
            raise ValidationError(_('Provide valid end-of-day report values.'))
        with self.env.cr.savepoint():
            report_id, values = self.env['baseer.end.day.line']._recover_receipt_submission(report_id, values)
            if report_id is False or report_id is None:
                if expected_devices not in (None, []):
                    raise ValidationError(_('Provide valid end-of-day report values.'))
                report = self.create(values)
            else:
                report = self._browse_reconciliation_report(report_id, 'write')
                if expected_devices is not None:
                    report._lock_for_edit()
                    report._check_expected_devices(values.get('terminal_ids'), expected_devices)
                report.write(values)
            if confirm:
                report.action_confirm()
            return report.id

    def save_confirmed_correction(self, values, expected_revision, expected_devices, draft_bill_id=False):
        self.ensure_one()
        if (not isinstance(values, dict) or set(values) - CONFIRMED_EDIT_FIELDS
                or type(expected_revision) is not int or expected_revision < 0
                or (draft_bill_id is not False and (type(draft_bill_id) is not int or draft_bill_id < 1))):
            raise ValidationError(_('Provide valid confirmed report corrections.'))
        with self.env.cr.savepoint():
            self._lock_report_rows()
            if not self._can_edit_confirmed():
                raise AccessError(_('Only accounting or management can edit a confirmed report in the active company.'))
            self.invalidate_recordset(['correction_revision', 'line_ids'], flush=False)
            if self.correction_revision != expected_revision:
                raise UserError(_('This report changed while you were editing. Reopen the report before saving.'))

            values = dict(values)
            self._normalize_entry_commands(values)
            terminals = values.get('terminal_ids', ())
            self._check_expected_devices(terminals, expected_devices)
            if any((action == Command.CREATE or action == Command.UPDATE and 'method_choice_id' in data)
                   and not data.get('method_choice_id') for action, _entry_id, data in terminals):
                raise ValidationError(_('Assign each terminal to a payment method used in the selected sessions.'))

            edited_line_ids = {
                entry_id for field in ('cash_line_ids', 'custody_line_ids')
                for action, entry_id, _data in values.get(field, ()) if action != Command.CREATE
            }
            if self.env['baseer.end.day.line'].sudo().browse(edited_line_ids).vendor_bill_ids:
                raise UserError(_('A purchase linked to a vendor bill cannot be edited here.'))

            editing = self.with_context(baseer_eod_confirmed_edit_token=(_CONFIRMED_EDIT_TOKEN, self.id))
            if draft_bill_id:
                # The selected edit role can remove a draft tied to this report from within the report.
                bill = self.sudo().line_ids.vendor_bill_ids.filtered(lambda move: move.id == draft_bill_id)
                if not bill:
                    raise UserError(_('The linked vendor bill is no longer available.'))
                original_line = bill.baseer_eod_line_id
                bill._unlink_end_day_drafts(_('Only a vendor bill draft that has never been posted can be deleted.'))
                original_line.with_context(editing.env.context)._clear_vendor_bill_request()
            if not values and not draft_bill_id:
                return self.id

            original_line_ids = self.line_ids
            editing.write(values)
            (editing.line_ids - original_line_ids)._prepare_end_day_vendor_bills()
            revision = self.correction_revision + 1
            super(EndDayReport, self).write({'correction_revision': revision})
            report_id, actor_id, company_id = self.id, self.env.uid, self.company_id.id
            self.env.cr.postcommit.add(lambda: _logger.info(
                'End-of-day report %s correction %s by user %s in company %s (deleted draft bill %s)',
                report_id, revision, actor_id, company_id, draft_bill_id,
            ))
            return report_id

    def _check_expected_devices(self, commands, expected_devices):
        self.ensure_one()
        if not isinstance(expected_devices, (list, tuple)) or len(expected_devices) > MAX_RECONCILIATION_INPUTS:
            raise ValidationError(_('Provide valid end-of-day report values.'))
        addresses = {
            command[1] for command in commands
            if isinstance(command, (list, tuple)) and len(command) == 3
            and command[0] in (Command.UPDATE, Command.DELETE, Command.UNLINK) and type(command[1]) is int
        } if isinstance(commands, (list, tuple)) else set()
        if not addresses:
            return
        expected = {}
        for device in expected_devices:
            if not isinstance(device, dict) or set(device) != {'id', 'amount', 'method_id'}:
                raise ValidationError(_('Provide valid end-of-day report values.'))
            entry_id, method_id = device['id'], device['method_id']
            if (type(entry_id) is not int or entry_id < 1 or entry_id in expected
                    or (method_id is not False and (type(method_id) is not int or method_id < 1))):
                raise ValidationError(_('Provide valid end-of-day report values.'))
            expected[entry_id] = (_reconciliation_amount(device['amount'], self.env._), method_id)
        self.invalidate_recordset(['terminal_ids'], flush=False)
        terminals = self.terminal_ids.filtered(lambda entry: entry.id in addresses)
        terminals.invalidate_recordset(['amount', 'method_choice_id'], flush=False)
        actual = {entry.id: (_decimal(entry.amount), entry.method_choice_id.id) for entry in terminals}
        if actual.keys() != addresses or any(actual[entry_id] != expected.get(entry_id) for entry_id in addresses):
            raise UserError(_('A device changed while you were editing. Reopen the draft before saving.'))

    @api.model
    def _preview_settlements(self, devices):
        if devices is None:
            devices = []
        if not isinstance(devices, (list, tuple)) or len(devices) > MAX_RECONCILIATION_INPUTS:
            raise ValidationError(_('Provide valid device amounts for the selected payment methods.'))
        settlements = defaultdict(lambda: ZERO)
        for device in devices:
            if not isinstance(device, dict) or set(device) != {'method_id', 'amount'}:
                raise ValidationError(_('Provide valid device amounts for the selected payment methods.'))
            method_id, amount = device['method_id'], device['amount']
            if type(method_id) is not int or method_id < 1:
                raise ValidationError(_('Provide valid device amounts for the selected payment methods.'))
            settlements[method_id] += _reconciliation_amount(amount, self.env._)
        self._check_source_selection('pos.payment.method', set(settlements))
        return settlements

    def get_saved_reconciliation(self):
        self.ensure_one()
        self.check_access('read')
        self._check_active_company()
        settlements = defaultdict(lambda: ZERO)
        for terminal in self.terminal_ids.filtered('method_choice_id'):
            settlements[terminal.method_choice_id.id] += _decimal(terminal.amount)
        payments = [(line.payment_method_id.id, line.amount) for line in self.payment_line_ids]
        return self._reconciliation_payload(self.sales_total, payments, settlements, saved=True)

    def _refresh_sales_snapshot(self):
        self.ensure_one()
        self._check_active_company()
        sessions = self._check_source_selection('pos.session', set(self.session_ids.ids))
        self._check_session_business_date(sessions, self.business_date)
        sales, payments = self._read_pos_totals(sessions)

        snapshot = self.env['baseer.end.day.payment'].sudo()
        self.payment_line_ids.sudo().unlink()
        snapshot.create([{
            'report_id': self.id,
            'payment_method_id': method_id,
            'amount': _currency_amount(self.currency_id, amount),
        } for method_id, amount in payments])
        super(EndDayReport, self).write({
            'sales_total': _currency_amount(self.currency_id, sales),
            'sales_refreshed_at': fields.Datetime.now() if self.session_ids else False,
        })
        self._check_sources()
        self._invalidate_month_totals()

    def action_refresh_sales(self):
        self.ensure_one()
        with self.env.cr.savepoint():
            self._lock_for_edit()
            self._refresh_sales_snapshot()

    def action_confirm(self):
        self.ensure_one()
        with self.env.cr.savepoint():
            self._lock_for_edit()
            if not self.session_ids:
                raise UserError(_('Select at least one POS session before confirming.'))
            if any(not line.method_choice_id for line in self.terminal_ids) and not self.card_method_ids:
                raise UserError(_('Select the session payment methods settled by the card terminals.'))
            self.line_ids._check_purchase_invoice_photo(confirming=True)
            self._refresh_sales_snapshot()
            self.line_ids._prepare_end_day_vendor_bills()
            super(EndDayReport, self).write({'state': 'confirmed'})
            self._invalidate_month_totals()


class EndDayItem(models.Model):
    _name = 'baseer.end.day.item'
    _description = 'End-of-Day Report Item'
    _order = 'name, id'

    name = fields.Char(required=True, index=True)
    english_name = fields.Char()
    company_id = fields.Many2one('res.company', required=True, index=True,
                                 default=lambda self: self.env.company, ondelete='restrict')
    is_advance = fields.Boolean(string='Employee Advance')
    active = fields.Boolean(default=True)
    default_supplier_id = fields.Many2one('res.partner', string='Default supplier', ondelete='set null')
    track_weight_kg = fields.Boolean(string='Record weight in kg')
    track_gas_cylinders = fields.Boolean(string='Record gas cylinder count')

    _name_unique = models.Constraint('UNIQUE(company_id, name)',
                                      'An item with this name already exists in this company.')

    @api.model
    def _search_display_name(self, operator, value):
        if operator in ('not ilike', 'not like', '!=', 'not in'):
            return [('name', operator, value), ('english_name', operator, value)]
        return ['|', ('name', operator, value), ('english_name', operator, value)]

    @api.model_create_multi
    def create(self, vals_list):
        company_id = self.env.company.id
        if any(vals.get('company_id', company_id) != company_id for vals in vals_list):
            raise AccessError(_('Select the active company.'))
        values = [dict(vals, company_id=company_id) for vals in vals_list]
        if not self.has_access('write'):
            if any(vals.get('default_supplier_id') or vals.get('track_weight_kg')
                   or vals.get('track_gas_cylinders') for vals in values):
                raise AccessError(_('Only authorized users can configure expense items.'))
            for vals in values:
                vals.update(default_supplier_id=False, track_weight_kg=False, track_gas_cylinders=False)
        return super().create(values)

    def write(self, vals):
        if 'company_id' in vals or 'is_advance' in vals:
            raise UserError(_('The company and advance type of an item cannot be changed.'))
        return super().write(vals)

    @api.constrains('default_supplier_id', 'track_weight_kg', 'track_gas_cylinders', 'is_advance')
    def _check_item_defaults(self):
        for item in self:
            if item.is_advance and (item.default_supplier_id or item.track_weight_kg):
                raise ValidationError(_('Employee advances do not use a supplier or weight.'))
            if item.is_advance and item.track_gas_cylinders:
                raise ValidationError(_('Employee advances do not use a gas cylinder count.'))
            supplier = item.default_supplier_id
            if supplier:
                supplier.check_access('read')
                if not supplier.exists() or not supplier.active or (
                    supplier.company_id and supplier.company_id != item.company_id
                ):
                    raise ValidationError(_('Select an active supplier available to the company.'))


class EndDayEntry(models.AbstractModel):
    _name = 'baseer.end.day.entry.mixin'
    _description = 'End-of-Day Report Entry Protection'
    _check_company_auto = True
    _entry_input_fields = frozenset()

    report_id = fields.Many2one('baseer.end.day.report', required=True, index=True,
                                 ondelete='cascade')
    company_id = fields.Many2one(related='report_id.company_id', store=True, index=True)
    currency_id = fields.Many2one(related='report_id.currency_id')

    def _check_entry_inputs(self, values):
        if set(values) - self._entry_input_fields - {'report_id'}:
            raise AccessError(_('Only editable entry fields can be changed.'))

    @api.model_create_multi
    def create(self, vals_list):
        with self.env.cr.savepoint():
            default_report = self.default_get(['report_id']).get('report_id')
            for vals in vals_list:
                self._check_entry_inputs(vals)
            report_ids = {vals.get('report_id', default_report) for vals in vals_list}
            if not report_ids or False in report_ids or None in report_ids:
                raise ValidationError(_('Choose an end-of-day report first.'))
            self.env['baseer.end.day.report'].browse(list(report_ids))._lock_for_edit()
            entries = super().create(vals_list)
            entries.report_id._invalidate_month_totals()
            return entries

    def write(self, vals):
        self._check_entry_inputs(vals)
        if 'report_id' in vals and any(entry.report_id.id != vals['report_id'] for entry in self):
            raise AccessError(_('An entry cannot be moved to another report.'))
        with self.env.cr.savepoint():
            self.report_id._lock_for_edit()
            result = super().write(vals)
            self.report_id._invalidate_month_totals()
            return result

    def unlink(self):
        with self.env.cr.savepoint():
            reports = self.report_id
            reports._lock_for_edit()
            result = super().unlink()
            reports._invalidate_month_totals()
            return result


class EndDayLine(models.Model):
    _name = 'baseer.end.day.line'
    _description = 'End-of-Day Expense Line'
    _inherit = 'baseer.end.day.entry.mixin'
    _order = 'id'
    _entry_input_fields = EXPENSE_INPUT_FIELDS

    type = fields.Selection([('cash', 'Cash'), ('custody', 'Custody')], required=True, default='cash')
    item_id = fields.Many2one('baseer.end.day.item', required=True, check_company=True,
                              ondelete='restrict')
    is_advance = fields.Boolean(related='item_id.is_advance')
    track_weight_kg = fields.Boolean(related='item_id.track_weight_kg')
    weight_kg = fields.Float(string='Weight (kg)', digits=(12, 2))
    track_gas_cylinders = fields.Boolean(related='item_id.track_gas_cylinders')
    gas_cylinder_count = fields.Integer(string='Gas cylinders')
    supplier_id = fields.Many2one('res.partner', check_company=True, ondelete='restrict')
    employee_id = fields.Many2one('hr.employee.public', check_company=True, ondelete='restrict')
    invoice_reference = fields.Char()
    note = fields.Char()
    amount = fields.Monetary(required=True)

    @api.model_create_multi
    def create(self, vals_list):
        prepared = []
        for vals in vals_list:
            _validate_money(vals.get('amount', self.env.context.get('default_amount', 0)), self.env._, positive=True)
            weight = _validated_weight(vals.get('weight_kg', self.env.context.get('default_weight_kg', 0)), self.env._)
            item = self.env['baseer.end.day.item'].browse(vals.get('item_id') or self.env.context.get('default_item_id'))
            if weight:
                self._check_tracked_weight(item)
            count = _validated_gas_cylinder_count(
                vals.get('gas_cylinder_count', self.env.context.get('default_gas_cylinder_count')), self.env._,
            )
            if count:
                self._check_tracked_gas_cylinders(item)
            if 'supplier_id' not in vals and item:
                supplier = item.default_supplier_id
                if supplier and supplier.has_access('read') and supplier.active and (
                    not supplier.company_id or supplier.company_id == self.env.company
                ):
                    vals = dict(vals, supplier_id=supplier.id)
            prepared.append(vals)
        return super().create(prepared)

    def write(self, vals):
        if 'amount' in vals:
            _validate_money(vals['amount'], self.env._, positive=True)
        if 'weight_kg' in vals or 'item_id' in vals:
            weight = _validated_weight(vals.get('weight_kg'), self.env._) if 'weight_kg' in vals else None
            for line in self:
                item = self.env['baseer.end.day.item'].browse(vals['item_id']) if 'item_id' in vals else line.item_id
                previous = _decimal(line.weight_kg)
                updated = previous if weight is None else weight
                if updated and (item != line.item_id or previous != updated):
                    self._check_tracked_weight(item)
        if 'gas_cylinder_count' in vals or 'item_id' in vals:
            count = (_validated_gas_cylinder_count(vals['gas_cylinder_count'], self.env._)
                     if 'gas_cylinder_count' in vals else None)
            for line in self:
                item = self.env['baseer.end.day.item'].browse(vals['item_id']) if 'item_id' in vals else line.item_id
                updated = line.gas_cylinder_count if count is None else count
                if updated and (item != line.item_id or updated != line.gas_cylinder_count):
                    self._check_tracked_gas_cylinders(item)
        return super().write(vals)

    @api.model
    def _check_tracked_gas_cylinders(self, item):
        if not item or not item.track_gas_cylinders or item.is_advance:
            raise ValidationError(_('This item is not configured to record a gas cylinder count.'))

    @api.model
    def _check_tracked_weight(self, item):
        if not item or not item.track_weight_kg or item.is_advance:
            raise ValidationError(_('This item is not configured to record a weight.'))

    @api.constrains('type', 'item_id', 'employee_id', 'supplier_id')
    def _check_party(self):
        for line in self:
            if line.item_id.is_advance:
                if (line.type != 'cash' or not line.employee_id or not line.employee_id.active
                        or line.employee_id.company_id != line.company_id or line.supplier_id):
                    raise ValidationError(_('Select an active employee for a cash advance.'))
                line.employee_id.check_access('read')
            elif line.employee_id:
                raise ValidationError(_('An employee is only used for an employee advance.'))
            if line.supplier_id:
                line.supplier_id.check_access('read')
                if line.supplier_id.company_id and line.supplier_id.company_id != line.company_id:
                    raise AccessError(_('Select a supplier available to the active company.'))


class EndDayTerminal(models.Model):
    _name = 'baseer.end.day.terminal'
    _description = 'End-of-Day Card Terminal'
    _inherit = 'baseer.end.day.entry.mixin'
    _order = 'id'
    _entry_input_fields = TERMINAL_INPUT_FIELDS

    name = fields.Char(required=True)
    amount = fields.Monetary(string='Settlement Amount', required=True)
    method_choice_id = fields.Many2one('baseer.end.day.method.choice', string='Payment Method',
                                       check_company=True, ondelete='restrict')

    _terminal_unique = models.Constraint('UNIQUE(report_id, name)',
                                         'This terminal is already recorded on the report.')

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            _validate_money(vals.get('amount', self.env.context.get('default_amount', 0)), self.env._)
        with self.env.cr.savepoint():
            entries = super().create(vals_list)
            entries._check_method_sources(check_entry_count=True)
            return entries

    def write(self, vals):
        if 'amount' in vals:
            _validate_money(vals['amount'], self.env._)
        with self.env.cr.savepoint():
            result = super().write(vals)
            self._check_method_sources(check_entry_count='method_choice_id' in vals or 'name' in vals)
            return result

    def _check_method_sources(self, *, check_entry_count):
        for report, entries in self.filtered('method_choice_id').grouped('report_id').items():
            if report.state == 'confirmed':
                recorded = set(report.payment_line_ids.payment_method_id.ids)
            else:
                sessions = report._check_source_selection('pos.session', set(report.session_ids.ids))
                _sales, payments = report._read_pos_totals(sessions)
                recorded = {method_id for method_id, _amount in payments}
            method_ids = set(entries.method_choice_id.ids)
            report._check_terminal_methods(method_ids, recorded)
            if check_entry_count:
                entries._check_direct_settlements(report, method_ids)

    def _check_direct_settlements(self, report, method_ids):
        direct_method_ids = method_ids - report._bank_terminal_method_ids(method_ids)
        lines_by_method = report.terminal_ids.grouped(lambda line: line.method_choice_id.id)
        for method_id in sorted(direct_method_ids):
            entries = lines_by_method[method_id]
            if len(entries) > 1:
                raise ValidationError(_('Only one settlement amount can be entered for a non-bank payment method.'))
            # The existing unique report/name constraint also serializes concurrent direct inputs.
            name = f'Payment settlement {method_id}'
            if entries.name != name:
                super(EndDayTerminal, entries).write({'name': name})


class EndDayPayment(models.Model):
    _name = 'baseer.end.day.payment'
    _description = 'End-of-Day POS Payment Snapshot'
    _order = 'id'
    _check_company_auto = True

    report_id = fields.Many2one('baseer.end.day.report', required=True, index=True,
                                 ondelete='cascade')
    company_id = fields.Many2one(related='report_id.company_id', store=True, index=True)
    currency_id = fields.Many2one(related='report_id.currency_id')
    payment_method_id = fields.Many2one('baseer.end.day.method.choice', required=True, check_company=True,
                                        ondelete='restrict')
    payment_method_label = fields.Char(compute='_compute_payment_method_label')
    amount = fields.Monetary(required=True)

    _payment_unique = models.Constraint('UNIQUE(report_id, payment_method_id)',
                                        'The payment method already appears in this report snapshot.')

    @api.depends('payment_method_id')
    @api.depends_context('lang')
    def _compute_payment_method_label(self):
        for line in self:
            line.payment_method_label = line.payment_method_id.name


class EndDaySessionChoice(models.Model):
    _name = 'baseer.end.day.session.choice'
    _description = 'End-of-Day Session Lookup'
    _auto = False
    _log_access = False
    _order = 'id desc'

    name = fields.Char(readonly=True)
    company_id = fields.Many2one('res.company', readonly=True)
    business_date = fields.Date(compute='_compute_business_date')

    def init(self):
        tools.drop_view_if_exists(self.env.cr, self._table)
        self.env.cr.execute('''
            CREATE VIEW baseer_end_day_session_choice AS
            SELECT session.id, session.name, config.company_id
              FROM pos_session session JOIN pos_config config ON config.id = session.config_id
        ''')

    @api.model
    def lookup_for_report_day(self, day, query=''):
        self.check_access('read')
        day = fields.Date.to_date(day)
        if not day:
            return []

        company = self.env.company
        # The coarse UTC window covers every company time zone. The existing
        # business-date resolver remains the final authority for each match.
        lower = fields.Datetime.to_datetime(day - timedelta(days=1))
        upper = fields.Datetime.to_datetime(day + timedelta(days=2))
        sessions = self.env['pos.session'].sudo().with_context(allowed_company_ids=[company.id])
        dates = [
            [('start_at', '>=', lower), ('start_at', '<', upper)],
            [('start_at', '=', False), ('create_date', '>=', lower), ('create_date', '<', upper)],
        ]
        if 'baseer_summary_id' in sessions._fields:
            dates.append([('baseer_summary_id.business_date', '=', day)])
        domain = ['|'] * (len(dates) - 1)
        for window in dates:
            domain += ['&'] * (len(window) - 1) + window
        scope = [('company_id', '=', company.id)]
        if query:
            scope.append(('name', 'ilike', query.strip()[:80]))
        matches = sessions.search(scope + domain, order='id desc')
        ids = [session.id for session in matches if _session_business_date(session) == day]
        return self.search_read(
            [('id', 'in', ids[:40]), ('company_id', '=', company.id)], ['name', 'business_date'],
        )

    @api.depends_context('company', 'uid')
    def _compute_business_date(self):
        self.check_access('read')
        company = self.env.company
        if any(choice.company_id != company for choice in self):
            raise AccessError(_('Select sources belonging to the active company.'))
        sessions = self.env['pos.session'].sudo().with_context(allowed_company_ids=[company.id]).browse(self.ids)
        dates = {session.id: _session_business_date(session) for session in sessions}
        for choice in self:
            choice.business_date = dates.get(choice.id)

    @api.depends('name', 'business_date')
    def _compute_display_name(self):
        for choice in self:
            choice.display_name = f'{choice.name} · {choice.business_date}' if choice.business_date else choice.name


class EndDayMethodChoice(models.Model):
    _name = 'baseer.end.day.method.choice'
    _description = 'End-of-Day Payment Method Lookup'
    _auto = False
    _log_access = False
    _order = 'name, id'

    name = fields.Char(readonly=True, translate=True)
    company_id = fields.Many2one('res.company', readonly=True)

    def init(self):
        tools.drop_view_if_exists(self.env.cr, self._table)
        self.env.cr.execute('''
            CREATE VIEW baseer_end_day_method_choice AS
            SELECT id, name, company_id FROM pos_payment_method
        ''')
