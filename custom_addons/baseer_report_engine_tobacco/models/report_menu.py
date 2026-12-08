from odoo import api, models
from odoo.addons.baseer_pos_tobacco_report.models.tobacco_report_wizard import POS_GROUPS
from odoo.addons.baseer_report_engine.models.engine import ACCOUNTING_GROUPS


class IrUiMenu(models.Model):
    _inherit = 'ir.ui.menu'

    @api.model
    def _visible_menu_ids(self, debug=False):
        visible = super()._visible_menu_ids(debug=debug)
        menu = self.env.ref('baseer_report_engine_tobacco.menu_tobacco', raise_if_not_found=False)
        if menu and menu.id in visible and not any(
            self.env.user.has_group(group) for group in ACCOUNTING_GROUPS + POS_GROUPS
        ):
            return visible - {menu.id}
        return visible
