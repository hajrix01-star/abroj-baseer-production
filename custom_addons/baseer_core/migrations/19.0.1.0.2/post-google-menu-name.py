from odoo import SUPERUSER_ID, api


def migrate(cr, version):
    env = api.Environment(cr, SUPERUSER_ID, {})
    installed = dict(env["res.lang"].get_installed())
    translations = {code: False for code in ("ar", "ar_001") if code in installed}
    if translations:
        env.ref("baseer_core.menu_google").update_field_translations("name", translations)
