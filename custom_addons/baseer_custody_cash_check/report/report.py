import base64

from odoo import api, fields, models
from odoo.tools.misc import file_path


def font(name):
    with open(
        file_path('baseer_report_layout/static/fonts/IBMPlexSansArabic-%s.ttf' % name), 'rb'
    ) as handle:
        return 'data:font/truetype;base64,' + base64.b64encode(handle.read()).decode()


class CustodyCashReport(models.AbstractModel):
    _name = 'report.baseer_custody_cash_check.report_check'
    _description = 'Custody and cash reconciliation report'

    @api.model
    def _get_report_values(self, docids, data=None):
        docs = self.env['baseer.custody.cash.check'].browse(docids).exists()
        docs.check_access('read')
        return {
            'docs': docs,
            'font_regular': font('Regular'),
            'font_bold': font('Bold'),
            'printed_at': fields.Datetime.context_timestamp(self, fields.Datetime.now()).strftime(
                '%Y-%m-%d %H:%M'
            ),
        }
