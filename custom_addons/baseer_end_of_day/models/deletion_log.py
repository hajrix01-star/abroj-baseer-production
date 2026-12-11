from odoo import fields, models


class EndDayDeletionLog(models.Model):
    _name = 'baseer.end.day.deletion.log'
    _description = 'End-of-Day Report Deletion'
    _order = 'deleted_at desc, id desc'
    _rec_name = 'business_date'

    company_id = fields.Many2one('res.company', required=True, readonly=True, index=True, ondelete='restrict')
    business_date = fields.Date(required=True, readonly=True)
    deleted_report_id = fields.Integer(string='Deleted report ID', required=True, readonly=True)
    deleted_by_id = fields.Many2one('res.users', string='Deleted by', readonly=True, ondelete='set null')
    deleted_by_name = fields.Char(string='Deleted by', required=True, readonly=True)
    deleted_at = fields.Datetime(string='Deleted at', required=True, readonly=True, index=True)
    reason = fields.Text(required=True, readonly=True)

    _unique_deleted_report = models.Constraint('UNIQUE(deleted_report_id)', 'This report deletion is already recorded.')
