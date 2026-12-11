from odoo import _, api, fields, models
from odoo.exceptions import UserError


class EndDayInvoiceCounter(models.Model):
    _name = 'baseer.end.day.invoice.counter'
    _description = 'End-of-day invoice annual counter'
    _log_access = False

    issue_year = fields.Integer(required=True)
    last_number = fields.Integer(required=True)

    _unique_year = models.Constraint('UNIQUE(issue_year)', 'This invoice year already has a counter.')
    _number_range = models.Constraint('CHECK(last_number BETWEEN 1 AND 99999)',
                                      'An invoice number must fit five digits.')


class EndDayInvoiceNumber(models.Model):
    _name = 'baseer.end.day.invoice.number'
    _description = 'End-of-day purchase invoice number reservation'
    _log_access = False

    company_id = fields.Many2one('res.company', required=True, ondelete='restrict')
    origin_key = fields.Char(required=True)
    issue_date = fields.Date(required=True)
    issue_year = fields.Integer(required=True)
    number = fields.Integer(required=True)

    _unique_origin = models.Constraint('UNIQUE(company_id, origin_key)',
                                       'This expense already has an invoice number.')
    _unique_number = models.Constraint('UNIQUE(issue_year, number)', 'This invoice number has already been assigned.')
    _number_range = models.Constraint('CHECK(number BETWEEN 1 AND 99999)', 'An invoice number must fit five digits.')

    @api.model
    def _for_expense(self, company, origin_key):
        return self.sudo().search([('company_id', '=', company.id), ('origin_key', '=', origin_key)], limit=1)

    @api.model
    def _reserve_for_expense(self, company, origin_key, issue_date):
        reservation = self._for_expense(company, origin_key)
        if reservation:
            return reservation

        issue_year = issue_date.year
        # Atomic even for the first invoice of a year. Concurrent writers in
        # Odoo's repeatable-read transactions are retried by the RPC service.
        self.env.cr.execute("""
            INSERT INTO baseer_end_day_invoice_counter (issue_year, last_number)
            VALUES (%s, 1)
            ON CONFLICT (issue_year) DO UPDATE
                SET last_number = baseer_end_day_invoice_counter.last_number + 1
                WHERE baseer_end_day_invoice_counter.last_number < 99999
            RETURNING last_number
        """, [issue_year])
        issued = self.env.cr.fetchone()
        if not issued:
            raise UserError(_('All five-digit purchase invoice numbers for this year have been assigned.'))

        # The origin constraint also protects an entry submitted concurrently
        # with different years, which would touch different counter rows.
        self.env.cr.execute("""
            INSERT INTO baseer_end_day_invoice_number (company_id, origin_key, issue_date, issue_year, number)
            VALUES (%s, %s, %s, %s, %s)
            ON CONFLICT (company_id, origin_key) DO UPDATE SET origin_key = EXCLUDED.origin_key
            RETURNING id
        """, [company.id, origin_key, issue_date, issue_year, issued[0]])
        return self.sudo().browse(self.env.cr.fetchone()[0])


class EndDayLineInvoiceNumber(models.Model):
    _inherit = 'baseer.end.day.line'

    def _invoice_origin_key(self):
        self.ensure_one()
        return self.client_entry_key or f'line:{self.id}'

    @api.model_create_multi
    def create(self, vals_list):
        lines = super().create(vals_list)
        reservations = self.env['baseer.end.day.invoice.number']
        for line in lines:
            reservations._reserve_for_expense(line.company_id, line._invoice_origin_key(), line.report_id.business_date)
        return lines
