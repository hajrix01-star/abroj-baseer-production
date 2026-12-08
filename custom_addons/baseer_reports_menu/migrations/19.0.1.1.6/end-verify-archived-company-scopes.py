import logging

from odoo import SUPERUSER_ID, api
from odoo.addons.baseer_reports_menu.archive_import import import_report_executions


_logger = logging.getLogger(__name__)


def migrate(cr, version):
    counts = import_report_executions(api.Environment(cr, SUPERUSER_ID, {}))
    _logger.info("Heritage archive company scopes verified: %s runs, %s files", counts["executions"], counts["files"])
