from odoo import api, fields, models
from odoo.fields import Domain
from odoo.http import request
from odoo.tools import SQL


class ReportExecutionArchive(models.Model):
    _name = "baseer.report.execution.archive"
    _description = "Report Execution Archive"
    _order = "executed_at desc, source_id desc"

    source_id = fields.Integer(string="Heritage Execution ID", required=True, readonly=True)
    report_code = fields.Char(required=True, readonly=True, index=True)
    name = fields.Char(required=True, readonly=True)
    executed_by_id = fields.Many2one("res.users", string="Executed By", readonly=True)
    executed_at = fields.Datetime(required=True, readonly=True, index=True)
    company_ids = fields.Many2many("res.company", readonly=True)
    company_scope_size = fields.Integer(required=True, readonly=True)
    scope_accessible = fields.Boolean(compute="_compute_scope_accessible", search="_search_scope_accessible")
    state = fields.Selection(
        [("running", "Running"), ("done", "Done"), ("error", "Error")], required=True, readonly=True,
    )
    result_format = fields.Selection(
        [("json", "JSON"), ("xlsx", "XLSX"), ("pdf", "PDF")], required=True, readonly=True,
    )
    duration_ms = fields.Integer(string="Duration (ms)", readonly=True)
    row_count = fields.Integer(readonly=True)
    move_version = fields.Integer(string="Move Version at Start", readonly=True)
    options_snapshot = fields.Text(required=True, readonly=True)
    options_hash = fields.Char(readonly=True)
    result_hash = fields.Char(readonly=True)
    source_payload_hash = fields.Char(string="Source Payload Hash", readonly=True)
    error_message = fields.Text(readonly=True)
    source_reused_id = fields.Integer(string="Cached Heritage Execution ID", readonly=True)
    file_ids = fields.One2many(
        "baseer.report.execution.archive.file", "archive_id", string="Archived Files", readonly=True,
    )
    has_original_output = fields.Boolean(compute="_compute_has_original_output")

    _source_unique = models.Constraint("UNIQUE(source_id)", "The Heritage execution is already archived.")

    @api.depends("file_ids.kind")
    def _compute_has_original_output(self):
        for archive in self:
            archive.has_original_output = any(file.kind == "output" for file in archive.file_ids)

    @api.depends("company_ids", "company_scope_size")
    @api.depends_context("allowed_company_ids")
    def _compute_scope_accessible(self):
        allowed = set(self._archive_company_scope())
        for archive in self:
            company_ids = set(archive.with_context(active_test=False).company_ids.ids)
            archive.scope_accessible = (
                bool(company_ids) and len(company_ids) == archive.company_scope_size and company_ids <= allowed
            )

    @api.model
    def _archive_company_scope(self):
        if self.env.context.get("allowed_company_ids") or not request:
            return tuple(self.env.companies.ids)
        # Standard binary URLs are plain HTTP and don't carry the web client's RPC context.
        active_cookie = request.httprequest.cookies.get("cids")
        if not active_cookie:
            return (self.env.company.id,)
        try:
            selected = tuple(int(company_id) for company_id in active_cookie.replace(",", "-").split("-"))
        except ValueError:
            return ()
        return selected if set(selected) <= set(self.env.user._get_company_ids()) else ()

    @api.model
    def _search_scope_accessible(self, operator, value):
        if operator not in ("=", "!=") or type(value) is not bool:
            return NotImplemented
        allowed = self._archive_company_scope()
        companies = self._fields["company_ids"]
        relation = SQL.identifier(companies.relation)
        link = SQL.identifier("scope", companies.column1)
        company = SQL.identifier("scope", companies.column2)

        def to_sql(model, alias, query):
            return SQL(
                "%s > 0 AND (SELECT count(*) FROM %s scope WHERE %s = %s) = %s"
                " AND NOT EXISTS (SELECT 1 FROM %s scope WHERE %s = %s AND %s NOT IN %s)",
                SQL.identifier(alias, "company_scope_size"),
                relation, link, SQL.identifier(alias, "id"), SQL.identifier(alias, "company_scope_size"),
                relation, link, SQL.identifier(alias, "id"), company, allowed or (0,),
            )

        scoped = Domain.custom(to_sql=to_sql, predicate=lambda record: record.scope_accessible)
        return scoped if (operator == "=") == value else ~scoped


class ReportExecutionArchiveFile(models.Model):
    _name = "baseer.report.execution.archive.file"
    _description = "Archived Report File"
    _order = "source_id"

    archive_id = fields.Many2one("baseer.report.execution.archive", required=True, readonly=True, ondelete="cascade")
    source_id = fields.Integer(required=True, readonly=True)
    name = fields.Char(required=True, readonly=True)
    kind = fields.Selection(
        [("payload", "Report Data Snapshot"), ("output", "Original Export"), ("other", "Supporting File")],
        required=True, readonly=True,
    )
    sha256 = fields.Char(string="SHA-256", required=True, readonly=True)
    file_size = fields.Integer(readonly=True)
    data = fields.Binary(string="Download", attachment=True, required=True, readonly=True)

    _source_unique = models.Constraint("UNIQUE(source_id)", "The Heritage file is already archived.")
