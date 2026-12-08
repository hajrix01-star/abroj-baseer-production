from odoo import Command, SUPERUSER_ID, api


def migrate(cr, version):
    env = api.Environment(cr, SUPERUSER_ID, {'active_test': False})
    if 'baseer.dashboard2.settings' not in env:
        return

    for settings in env['baseer.dashboard2.settings'].search([]):
        company = settings.company_id
        if (
            company.baseer_delivery_pos_cutover_date != settings.pos_cutover_date
            or set(company.baseer_delivery_commission_account_ids.ids) != set(settings.app_commission_account_ids.ids)
        ):
            company.write({
                'baseer_delivery_pos_cutover_date': settings.pos_cutover_date,
                'baseer_delivery_commission_account_ids': [Command.set(settings.app_commission_account_ids.ids)],
            })

    source = env['baseer.dashboard2.channel.map'].search([('active', '=', True), ('kind', '=', 'app')])
    target = env['baseer.financial.delivery.mapping']
    imported_ids = set(target.search([('legacy_map_id', 'in', source.ids)]).mapped('legacy_map_id'))
    target.create([
        {
            'company_id': mapping.company_id.id,
            'source': mapping.source,
            'pos_payment_method_id': mapping.pos_payment_method_id.id,
            'account_id': mapping.account_id.id,
            'journal_id': mapping.journal_id.id,
            'app_key': mapping.channel_id.key,
            'legacy_map_id': mapping.id,
        }
        for mapping in source if mapping.id not in imported_ids
    ])
