from odoo import SUPERUSER_ID, api


def migrate(cr, version):
    env = api.Environment(cr, SUPERUSER_ID, {'active_test': False})
    dashboard = env.ref('baseer_sales_dashboard.dashboard_executive_center', raise_if_not_found=False)
    action = env.ref('baseer_sales_dashboard.action_executive_home', raise_if_not_found=False)

    if dashboard:
        if dashboard._name != 'spreadsheet.dashboard' or dashboard.baseer_dashboard_kind != 'executive_center':
            raise RuntimeError('The retired dashboard identifier points to a different dashboard.')
        other_actions = env['ir.actions.client'].search([('tag', '=', 'action_spreadsheet_dashboard')])
        if any(isinstance(client.params, dict) and str(client.params.get('dashboard_id')) == str(dashboard.id)
               for client in other_actions if client != action):
            raise RuntimeError('A separate action still references the retired dashboard.')
        if env['spreadsheet.dashboard.share'].search_count([('dashboard_id', '=', dashboard.id)], limit=1):
            raise RuntimeError('The retired dashboard has a shared copy that must be reviewed.')
        attachments = env['ir.attachment'].with_context(skip_res_field_check=True).search([
            ('res_model', '=', 'spreadsheet.dashboard'),
            ('res_id', '=', dashboard.id),
        ])
        if any(file.res_field != 'spreadsheet_binary_data' or file.type != 'binary' or file.public
               for file in attachments):
            raise RuntimeError('The retired dashboard has attachments outside its private workbook.')

    if action:
        if (action._name != 'ir.actions.client' or action.tag != 'action_spreadsheet_dashboard'
                or not isinstance(action.params, dict) or set(action.params) != {'dashboard_id'}
                or (dashboard and action.params['dashboard_id'] != dashboard.id)):
            raise RuntimeError('The retired action identifier points to an unexpected action.')
        if env['ir.ui.menu'].search_count([('action', '=', f'ir.actions.client,{action.id}')], limit=1):
            raise RuntimeError('A separate menu still references the retired action.')
        native = env.ref('spreadsheet_dashboard.ir_actions_dashboard_action')
        env['res.users'].search([('action_id', '=', action.id)]).write({'action_id': native.id})
        action.unlink()

    if dashboard:
        dashboard.unlink()
        attachments.exists().unlink()
