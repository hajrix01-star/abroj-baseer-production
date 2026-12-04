from odoo import SUPERUSER_ID, api

OLD_NAME = 'تكلفة الأكل'
NEW_NAME = 'تكلفة المواد'


def migrate(cr, version):
    env = api.Environment(cr, SUPERUSER_ID, {})
    category = env.ref('baseer_dashboard2.category_food_cost', raise_if_not_found=False)
    if not category:
        return
    langs = ['en_US'] + env['res.lang'].search([]).mapped('code')
    for lang in dict.fromkeys(langs):
        rec = category.with_context(lang=lang)
        if rec.name == OLD_NAME:
            rec.name = NEW_NAME
