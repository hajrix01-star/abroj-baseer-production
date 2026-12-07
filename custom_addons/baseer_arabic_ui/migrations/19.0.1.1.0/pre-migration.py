from odoo import SUPERUSER_ID, api
from odoo.addons.baseer_arabic_ui import pre_init_hook


def migrate(cr, version):
    pre_init_hook(api.Environment(cr, SUPERUSER_ID, {}))
