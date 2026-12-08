import logging

from odoo import SUPERUSER_ID, api
from odoo.addons.baseer_reports_menu.archive_import import import_report_executions
from odoo.exceptions import ValidationError


_logger = logging.getLogger(__name__)


def migrate(cr, version):
    env = api.Environment(cr, SUPERUSER_ID, {})
    # Heritage is optional, so this runs after the registry has loaded all installed modules.
    if "eh.account.report.execution" not in env and env["ir.module.module"].search_count([
        ("name", "=", "eh_account_base"), ("state", "in", ("installed", "to upgrade")),
    ]):
        raise ValidationError("The installed Heritage report audit model is unavailable to the cash archive migration.")
    counts = import_report_executions(env, ("baseer_cash_categories",))
    _logger.info("Cash execution archive verified: %s executions, %s files", counts["executions"], counts["files"])
