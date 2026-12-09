"""Navigation and read-only rendering for native sales dashboards."""
import json

from odoo import api, models


RESTAURANT_DASHBOARD = 'spreadsheet_dashboard_pos_restaurant.spreadsheet_dashboard_pos_restaurant'
RESTAURANT_CATEGORY_CHART = 'bb13976b-be42'
RESTAURANT_CATEGORY_PIVOT = '46b474b9-dc26-424c-b423-ac9209ba9899'
LEGACY_RESTAURANT_CATEGORY_DOMAIN = [
    '&', ['state', '!=', 'cancel'], ['config_id', 'in', [4, 5]],
]

OPERATIONS_DASHBOARDS = (
    ('spreadsheet_dashboard_sale.spreadsheet_dashboard_sales',
     'Sales order performance', 'أداء أوامر البيع', 10),
    ('spreadsheet_dashboard_pos_hr.spreadsheet_dashboard_pos',
     'Direct point of sale performance', 'أداء نقاط البيع المباشر', 20),
    (RESTAURANT_DASHBOARD,
     'Restaurant point of sale performance', 'أداء نقاط بيع المطاعم', 30),
)


class SpreadsheetDashboard(models.Model):
    _inherit = 'spreadsheet.dashboard'

    def _get_serialized_readonly_dashboard(self):
        serialized = super()._get_serialized_readonly_dashboard()
        restaurant = self.env.ref(RESTAURANT_DASHBOARD, raise_if_not_found=False)
        if self != restaurant:
            return serialized

        payload = json.loads(serialized)
        snapshot = payload['snapshot']
        category_pivot = snapshot.get('pivots', {}).get(RESTAURANT_CATEGORY_PIVOT)
        if not category_pivot or category_pivot.get('model') != 'report.pos.order':
            return serialized
        if category_pivot.get('rows') != [{'fieldName': 'pos_categ_id'}]:
            return serialized

        for sheet in snapshot['sheets']:
            for figure in sheet.get('figures', []):
                chart = figure.get('data', {}).get('chartDefinitions', {}).get(RESTAURANT_CATEGORY_CHART)
                if not chart or chart.get('type') != 'odoo_treemap':
                    continue
                search = chart['searchParams']
                if search.get('domain') != LEGACY_RESTAURANT_CATEGORY_DOMAIN:
                    continue
                # Share the scope of Top 15 while keeping the normal chart RPC
                # and its existing global date and category filter mappings.
                search['domain'] = category_pivot['domain']
                search['groupBy'] = ['pos_categ_id']
                chart['metaData']['groupBy'] = ['pos_categ_id']
                return json.dumps(payload)
        return serialized

    @api.model
    def _baseer_reorganize_dashboard_navigation(self):
        """Apply the navigation policy during module install/upgrade.

        Restaurant dashboards are optional in a generic Odoo database, so a
        missing native XML ID is deliberately skipped.  The method is
        idempotent and writes only navigation metadata on records that differ.
        """
        operations = self.env.ref(
            'baseer_sales_dashboard.dashboard_group_sales_operations',
            raise_if_not_found=False,
        )
        if not operations:
            return
        installed_arabic_languages = self.env['res.lang'].search([
            ('code', 'in', ('ar', 'ar_001')),
        ]).mapped('code')
        for xmlid, english_name, arabic_name, sequence in OPERATIONS_DASHBOARDS:
            dashboard = self.env.ref(xmlid, raise_if_not_found=False)
            if not dashboard:
                continue
            values = {}
            if dashboard.with_context(lang='en_US').name != english_name:
                values['name'] = english_name
            if dashboard.dashboard_group_id != operations:
                values['dashboard_group_id'] = operations.id
            if dashboard.sequence != sequence:
                values['sequence'] = sequence
            if values:
                dashboard.with_context(lang='en_US').write(values)
            for language in installed_arabic_languages:
                translated = dashboard.with_context(lang=language)
                if translated.name != arabic_name:
                    translated.write({'name': arabic_name})
