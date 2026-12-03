from odoo import SUPERUSER_ID, api


def migrate(cr, version):
    env = api.Environment(cr, SUPERUSER_ID, {})
    env['baseer.custody.cash.check'].search([])._fill_counted_cash_snapshot()
