from odoo import SUPERUSER_ID, api


def migrate(cr, version):
    """Retire the seeded POS cashier card now that it has a sidebar link."""
    env = api.Environment(cr, SUPERUSER_ID, {})
    item = env.ref('baseer_basser_workspace.workspace_item_pos_cashier_end_day_report', raise_if_not_found=False)
    if item and item.active:
        item.write({'active': False})
