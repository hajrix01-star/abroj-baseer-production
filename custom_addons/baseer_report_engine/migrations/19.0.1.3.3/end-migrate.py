from odoo import SUPERUSER_ID, api
from odoo.exceptions import UserError
from odoo.tools import SQL


REPORT_MENUS = {
    'baseer_report_engine': (
        'balance_sheet', 'profit_and_loss', 'trial_balance', 'general_ledger',
        'partner_ledger', 'aged_receivable', 'aged_payable', 'cash_flow',
    ),
    'baseer_report_engine_dashboard': ('dashboard',),
    'baseer_report_engine_tobacco': ('tobacco',),
    'baseer_report_engine_vat': ('vat',),
}


def migrate(cr, version):
    env = api.Environment(cr, SUPERUSER_ID, {})
    suffix = ' (جديد)'
    for module, names in REPORT_MENUS.items():
        for name in names:
            for xmlid in (f'{module}.menu_{name}', f'{module}.action_{name}'):
                record = env.ref(xmlid, raise_if_not_found=False)
                if not record:
                    continue
                # Existing translations can survive a normal module update.
                # Remove the old suffix only from the two Arabic locales.
                for lang in ('ar_001', 'ar'):
                    cr.execute(SQL(
                        """
                        UPDATE %s
                           SET name = name || jsonb_build_object(%s::text, left(name ->> %s::text, %s))
                         WHERE id = %s AND right(name ->> %s::text, %s) = %s
                        """,
                        SQL.identifier(record._table), lang, lang, -len(suffix),
                        record.id, lang, len(suffix), suffix,
                    ))
                record.invalidate_recordset(['name'])

    reports = env.ref('account.menu_finance_reports')
    menus = env['ir.ui.menu'].with_context(active_test=False)
    legacy_group = env.ref('baseer_report_engine.menu_new_version', raise_if_not_found=False)
    if legacy_group and menus.search_count([('parent_id', '=', legacy_group.id)], limit=1):
        raise UserError('Move the remaining report menus before removing the old reporting group.')

    empty_heading = [('parent_id', '=', reports.id), ('action', '=', False), ('active', '=', True)]
    old_heading = menus.with_context(lang='en_US').search(
        empty_heading + [('name', 'in', ['النسخة الجديدة', 'New Version'])]
    ) | menus.with_context(lang='ar_001').search(
        empty_heading + [('name', '=', 'النسخة الجديدة')]
    )
    for menu in old_heading:
        if not menu.get_external_id()[menu.id] and not menus.search_count([('parent_id', '=', menu.id)], limit=1):
            menu.active = False
