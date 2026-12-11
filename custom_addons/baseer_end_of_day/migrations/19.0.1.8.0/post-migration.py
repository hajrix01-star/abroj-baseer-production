from odoo import SUPERUSER_ID, api


def migrate(cr, version):
    env = api.Environment(cr, SUPERUSER_ID, {})
    items = env['baseer.end.day.item'].search([
        ('name', '=', 'غاز'),
        ('english_name', '=ilike', 'Gas'),
        ('is_advance', '=', False),
    ])
    items.write({'track_gas_cylinders': True})
