import logging

from odoo import SUPERUSER_ID, api
from odoo.addons.baseer_reports_menu.archive_import import import_report_executions


_logger = logging.getLogger(__name__)


def migrate(cr, version):
    env = api.Environment(cr, SUPERUSER_ID, {})
    # Heritage is optional, so this runs after the registry has loaded all installed modules.
    counts = import_report_executions(env, ("baseer_cash_categories",))
    _logger.info("Cash execution archive verified: %s executions, %s files", counts["executions"], counts["files"])
