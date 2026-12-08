from odoo import Command

from .models.cash_report import _LEGACY_REPORT_MODEL, _READER_GROUP


def post_init_hook(env):
    if _LEGACY_REPORT_MODEL not in env:
        return

    viewer = env['baseer.cash.report.viewer']
    users = env['res.users'].search([('active', '=', True), ('share', '=', False)])
    readers = users.filtered(
        lambda user: viewer.with_user(user).with_context({})._legacy_can_read(allow_inactive_adapter=False)
    )
    if readers:
        readers.write({'group_ids': [Command.link(env.ref(_READER_GROUP).id)]})
