from odoo import _, api, models
from odoo.exceptions import AccessError


class AccountJournal(models.Model):
    _inherit = 'account.journal'

    @api.model
    @api.readonly
    def baseer_open_accounting_dashboard(self):
        menu = self.env.ref('account.menu_board_journal_1')
        action = self.env.ref('account.open_account_journal_dashboard_kanban')
        visible = self.env['ir.ui.menu'].load_menus(False).get(menu.id)
        if not visible or visible['action_model'] != action._name or visible['action_id'] != action.id:
            raise AccessError(_('You cannot access the accounting dashboard.'))
        self.check_access('read')
        return self.env['ir.actions.actions']._for_xml_id('account.open_account_journal_dashboard_kanban')
