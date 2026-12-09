from odoo import SUPERUSER_ID, api


def migrate(cr, version):
    env = api.Environment(cr, SUPERUSER_ID, {})
    dashboard = env.ref('baseer_sales_dashboard.dashboard_sales_summary', raise_if_not_found=False)
    if dashboard:
        translations = {'en_US': 'Sales'}
        for code, _ in env['res.lang'].get_installed():
            if code in ('ar', 'ar_001'):
                translations[code] = 'المبيعات'
        dashboard.update_field_translations('name', translations)
