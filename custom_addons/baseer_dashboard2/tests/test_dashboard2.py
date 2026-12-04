from datetime import date

from odoo.exceptions import AccessError, ValidationError, UserError
from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestDashboard2(TransactionCase):
    def test_month_labels(self):
        from ..models.month_names import english_months, month_label
        self.assertEqual(month_label(date(2026, 10, 1)), 'October')
        self.assertEqual(month_label('2026-11', short=True, year=True), 'Nov 2026')
        self.assertEqual(month_label('2026-01', year=True), 'January 2026')
        self.assertEqual(english_months('23 سبتمبر 2026'), '23 September 2026')
        with self.assertRaises(ValueError):
            month_label('2026-13')

    def test_arabic_translation_files_are_readable(self):
        from pathlib import Path
        from odoo.tools.translate import PoFileReader

        i18n = Path(__file__).resolve().parents[1] / 'i18n'
        for name in ('ar.po', 'ar_001.po'):
            with self.subTest(name=name):
                list(PoFileReader(str(i18n / name)))

    def test_hours_data_range_is_limited_to_available_dates(self):
        from ..models.sections import hours_data_end
        first, last = date(2026, 11, 1), date(2026, 11, 30)
        self.assertEqual(hours_data_end(first, last, date(2026, 11, 25), date(2026, 11, 20)), date(2026, 11, 20))
        self.assertEqual(hours_data_end(first, last, date(2026, 11, 18), date(2026, 11, 20)), date(2026, 11, 18))
        self.assertEqual(hours_data_end(first, last, date(2026, 12, 1), date(2026, 12, 1)), last)

    def test_chart_components_wire_visual_positions(self):
        from pathlib import Path
        from lxml import etree
        root = etree.parse(str(Path(__file__).resolve().parents[1] / 'static/src/xml/main.xml'))
        spark = root.xpath("//t[@t-name='baseer_dashboard2.Sparkline']")[0]
        self.assertEqual(len(spark.xpath(".//span[contains(@t-att-class, 'spark-dot')]")), 2)
        gauge = root.xpath("//t[@t-name='baseer_dashboard2.Gauge']")[0]
        self.assertIn('pos(props.previous)', gauge.xpath('.//em')[0].get('t-att-style'))
        self.assertIn('calc(100% - 10px)', gauge.xpath('.//em')[0].get('t-att-style'))
        self.assertIn('calc(100% - 3px)', gauge.xpath('./div/b')[0].get('t-att-style'))
        scale = root.xpath("//t[@t-name='baseer_dashboard2.Ratios']//div[@class='gauge-scale']/span")
        self.assertIn('[key]', scale[0].get('t-esc'))
        self.assertEqual(scale[1].text, '0%')
        self.assertEqual(spark.xpath('.//svg')[0].get('viewBox'), '0 0 100 32')
        self.assertIn('spark-stretch', spark.xpath('./div')[0].get('t-att-class'))
        scss = (Path(__file__).resolve().parents[1] / 'static/src/scss/main.scss').read_text()
        self.assertIn('.spark-stretch > .bd2-spark { display: block; width: 100%; margin: 0; padding: 0; border: 0;', scss)
        self.assertEqual(scss.count('.o_bd2 .spark-dot {'), 1)
        for transform in ('translate(-50%, -50%)', 'translate(-50%, -100%)', 'translateX(-50%)'):
            self.assertNotIn('transform: ' + transform, scss.replace('/*rtl:ignore*/ transform: ' + transform, ''))
        chart = root.xpath("//t[@t-name='baseer_dashboard2.LineChart']")[0]
        self.assertIn('labelY(s,v)', chart.xpath('.//text[@t-att-y]')[-1].get('t-att-y'))
        bridge = root.xpath("//t[@t-name='baseer_dashboard2.Overview']//div[@t-foreach='state.data.bridge']")[0]
        self.assertFalse(bridge.xpath(".//t[contains(@t-if, 'partialMonth')]"))
        self.assertTrue(bridge.getparent().xpath("./h3/bdi[contains(@t-esc, 'partialMonth')]"))

    def test_partial_fixed_costs_require_three_month_baseline(self):
        from ..models.sections import incomplete_fixed_costs
        self.assertTrue(incomplete_fixed_costs(True, 49, [100, 100, 100]))
        self.assertFalse(incomplete_fixed_costs(True, 50, [100, 100, 100]))
        self.assertFalse(incomplete_fixed_costs(False, 1, [100, 100, 100]))
        self.assertFalse(incomplete_fixed_costs(True, 1, [100, 100]))

    def test_food_ratio_rounds_exact_ratio_half_away_from_zero(self):
        from ..models.service import food_ratio
        self.assertEqual(food_ratio(125395.09, 269361.27), 46.6)
        self.assertEqual(food_ratio(4655, 10000), 46.6)
        self.assertEqual(food_ratio(-4655, 10000), -46.6)
        self.assertIsNone(food_ratio(1, 0))

    def test_mini_trend_covers_selected_year_to_month(self):
        from ..models.sections import year_to_date_months
        months = year_to_date_months(date(2026, 10, 15))
        self.assertEqual(len(months), 10)
        self.assertEqual(months[0][0], date(2026, 1, 1))
        self.assertEqual(months[-1], (date(2026, 10, 1), date(2026, 10, 31)))

    def test_low_salaries_needs_three_month_baseline(self):
        from ..models.sections import low_salaries
        self.assertTrue(low_salaries(69, [100, 100, 100]))
        self.assertFalse(low_salaries(70, [100, 100, 100]))
        self.assertFalse(low_salaries(1, [100, 100]))

    def test_change_keeps_large_percentages(self):
        from ..models.sections import change
        self.assertEqual(change(11050, 100), 10950)
        self.assertEqual(change(655, 100), 555)
        self.assertEqual(change(150, 100), 50)

    def test_default_app_commissions_are_editable(self):
        for key in ("keeta", "hunger", "jahez"):
            channel = self.env.ref("baseer_dashboard2.channel_" + key)
            self.assertEqual(channel.commission_rate, 0)
            channel.commission_rate = 17
            self.assertEqual(channel.commission_rate, 17)

    def test_card_templates_connect_ratio_and_display_values(self):
        from pathlib import Path
        from lxml import etree
        path = Path(__file__).resolve().parents[1] / 'static/src/xml/main.xml'
        root = etree.parse(str(path))
        self.assertTrue(root.xpath("//*[@class='food-progress']/b[@class='food-target']"))
        ratio = root.xpath("//t[@t-name='baseer_dashboard2.Ratios']")[0]
        self.assertIn('ratioDifference', ratio.xpath('.//Badge[@points]')[0].get('value'))
        self.assertIn('targetPercent', etree.tostring(ratio, encoding='unicode'))
        timeline = root.xpath("//t[@t-name='baseer_dashboard2.Timeline']")[0]
        self.assertTrue(timeline.xpath(".//b[contains(@t-att-class, 'muted')]"))
        self.assertTrue(root.xpath("//t[@t-name='baseer_dashboard2.BreakEven']//Money"))

    def test_channel_seed_data_does_not_set_commission_rates(self):
        from pathlib import Path
        from xml.etree import ElementTree
        path = Path(__file__).resolve().parents[1] / 'data/channel_data.xml'
        self.assertFalse(ElementTree.parse(path).findall(".//field[@name='commission_rate']"))
        self.assertFalse((path.parents[1] / 'migrations/19.0.1.4.0/post-migration.py').exists())

    def test_recorded_commissions_use_posted_configured_accounts(self):
        company = self.env.company
        accounts = self.env['account.account'].with_company(company)
        fee = accounts.create({'code': '400011', 'name': 'App commission', 'account_type': 'expense', 'company_ids': [(6, 0, [company.id])]})
        other = accounts.create({'code': 'D2FEE', 'name': 'Other fee', 'account_type': 'expense', 'company_ids': [(6, 0, [company.id])]})
        cash = accounts.create({'code': 'D2CASH', 'name': 'Cash', 'account_type': 'asset_cash', 'company_ids': [(6, 0, [company.id])]})
        journal = self.env['account.journal'].create({'name': 'Fees', 'code': 'D2FEE', 'type': 'general', 'company_id': company.id})
        service = self.env['baseer.dashboard2.service']
        start, end = date(2026, 10, 1), date(2026, 10, 31)
        settings = self.env['baseer.dashboard2.settings'].search([('company_id', '=', company.id)], limit=1)
        self.assertEqual(service._recorded_app_commissions([company.id], start, end), 0)
        move = self.env['account.move'].create({'journal_id': journal.id, 'date': start, 'line_ids': [
            (0, 0, {'name': 'Fee', 'account_id': fee.id, 'debit': 125}),
            (0, 0, {'name': 'Cash', 'account_id': cash.id, 'credit': 125})]})
        self.assertEqual(service._recorded_app_commissions([company.id], start, end), 0)
        move.action_post()
        self.assertEqual(service._recorded_app_commissions([company.id], start, end), 125)
        settings.app_commission_account_ids = other
        self.assertEqual(service._recorded_app_commissions([company.id], start, end), 0)

    def test_apps_include_tax_in_summary(self):
        from unittest.mock import patch
        service = self.env['baseer.dashboard2.service']
        day = date(2026, 10, 31)
        channels = [{'key': key, 'kind': 'app' if key in ('hunger', 'keeta', 'jahez') else 'hall', 'name': key}
                    for key in ('hunger', 'keeta', 'jahez', 'card', 'cash')]
        days = {(self.env.company.id, day): {'channels': {'hunger': 54235, 'keeta': 45868, 'jahez': 8085, 'card': 177153, 'cash': 24417},
                 'source': 'summary', 'source_mode': 'auto', 'has_summary': True, 'customers': None}}
        with patch.object(type(service), '_sales_days', return_value=(days, channels, {}, {})), \
             patch.object(type(service), '_cancelled_session_warnings', return_value=[]):
            summary = service._sales_summary([self.env.company.id], day.replace(day=1), day)[0]
        self.assertEqual(summary['gross'], 309758)
        self.assertEqual(summary['apps'], 108188)
        self.assertEqual(summary['apps_pct'], 34.93)
        self.assertEqual([summary['channels'][key] for key in ('hunger', 'keeta', 'jahez')], [54235, 45868, 8085])

    def test_dashboard_scss_compiles_with_odoo_libsass(self):
        import sass
        from pathlib import Path
        root = Path(__file__).resolve().parents[1] / 'static' / 'src' / 'scss'
        css = sass.compile(string='\n'.join((root / name).read_text() for name in ('theme.scss', 'main.scss')))
        self.assertIn('max-width: 70vw', css)

    def test_event_date_constraint(self):
        with self.assertRaises(ValidationError), self.cr.savepoint():
            self.env['baseer.dashboard2.event'].create({'name': 'Event', 'date_from': '2026-03-02', 'date_to': '2026-03-01'})

    def test_company_scope(self):
        service = self.env['baseer.dashboard2.service']
        with self.assertRaises(AccessError):
            service._scope('54')
        with self.assertRaises(AccessError):
            service._scope('56')

    def test_company_comparison_display_name_setting(self):
        company = self.env.company
        self.env['ir.config_parameter'].set_param('baseer_dashboard2.company_map', '%s:أرز' % company.id)
        settings = self.env['baseer.dashboard2.settings'].search([('company_id', '=', company.id)], limit=1)
        if not settings:
            settings = self.env['baseer.dashboard2.settings'].create({'company_id': company.id})
        service = self.env['baseer.dashboard2.service']
        self.assertEqual(service._companies()[0][2], 'أرز لاونج')
        settings.display_name_override = 'اسم مخصص'
        self.assertEqual(service._companies()[0][2], 'اسم مخصص')

    def test_categories(self):
        service = self.env['baseer.dashboard2.service']
        categories = self.env['baseer.dashboard2.category'].search([])
        account = self.env['account.account'].new({'code': '400003', 'name': 'Salary', 'account_type': 'expense'})
        self.assertEqual(service._category(account, categories), 'salaries')
        account.code = '500001'
        account.account_type = 'income'
        self.assertEqual(service._category(account, categories), 'revenue')
        account.account_type = 'income_other'
        self.assertEqual(service._category(account, categories), 'other_income')
        account.account_type = 'expense'
        for code, expected in [('400051', 'commissions'), ('400057', 'non_operating'), ('400061', 'non_operating'), ('400035', 'non_operating'), ('999001', 'non_operating'), ('999002', 'non_operating'), ('400032', 'other_opex'), ('400042', 'other_opex'), ('400048', 'other_opex')]:
            account.code = code
            self.assertEqual(service._category(account, categories), expected)

    def test_meta_and_overview(self):
        service = self.env['baseer.dashboard2.service']
        company = self.env.company
        self.env['ir.config_parameter'].set_param('baseer_dashboard2.company_map', '%s:Test' % company.id)
        meta = service.get_meta()
        self.assertEqual(meta['default_company_key'], str(company.id))
        from datetime import timedelta
        from odoo import fields
        previous = (fields.Date.context_today(service).replace(day=1) - timedelta(days=1)).strftime('%Y-%m')
        self.assertEqual(meta['default_month'], previous)
        result = service.get_section('overview', {'company_key': str(company.id), 'period': {'mode': 'month', 'month': '2026-10'}})
        self.assertTrue(result['available'])
        self.assertEqual(len(result['trend']), 6)
        for kpi in result['kpis'].values():
            self.assertEqual(len(kpi['trend']), 6)
            self.assertEqual(len(kpi['previous_trend']), 6)
        self.assertTrue(all(item['customers']['value'] is None for item in result['sales']['trend'] if not item['has_data']))
        self.assertEqual(result['current']['sales_net'], 0)
        revenue = service.get_section('revenue', {'company_key': str(company.id), 'period': {'mode': 'month', 'month': '2026-10'}})
        self.assertEqual(len(revenue['trend']), 6)
        self.assertEqual([m['month'] for m in revenue['apps_trend']], [f'2026-{month:02}' for month in range(1, 11)])
        self.assertFalse(revenue['apps_trend'][-1]['has_data'])
        self.assertIsNone(revenue['current']['apps'])

    def test_accounting_and_noorix(self):
        from datetime import date
        company = self.env.company
        self.env['baseer.dashboard2.settings'].search([('company_id', '=', company.id)]).pos_cutover_date = '2026-11-01'
        account_model = self.env['account.account'].with_company(company)
        def account(code, account_type):
            return account_model.create({'code': code, 'name': code, 'account_type': account_type, 'company_ids': [(6, 0, [company.id])]})
        revenue = account('D250001', 'income')
        food = account('400001', 'expense_direct_cost')
        salary = account('400003', 'expense')
        nonop = account('400057', 'expense')
        offset = account('999001', 'expense')
        cash = account('D210001', 'asset_cash')
        app = account('D211001', 'asset_receivable')
        journal = self.env['account.journal'].create({'name': 'Dashboard Misc', 'code': 'D2MIS', 'type': 'general', 'company_id': company.id})
        def entry(ref, day, lines, reversed_id=False):
            move = self.env['account.move'].create({'journal_id': journal.id, 'date': day, 'ref': ref, 'reversed_entry_id': reversed_id,
                'line_ids': [(0, 0, {'account_id': acc.id, 'name': name, 'debit': debit, 'credit': credit}) for acc, name, debit, credit in lines]})
            move.action_post()
            return move
        move = entry('NOORIX-SALES', '2026-10-01', [(cash, 'cash', 600, 0), (app, 'keeta', 400, 0), (revenue, 'Sales', 0, 1000)])
        entry('reversal', '2026-10-02', [(cash, 'cash', 0, 60), (app, 'keeta', 0, 40), (revenue, 'Sales', 100, 0)], move.id)
        vat = account('D220001', 'liability_current')
        entry('ملخص المبيعات | Sales summaries/01049', '2026-10-04', [(cash, 'ملخص - بنك | Bank', 115, 0), (revenue, 'Sales', 0, 100), (vat, 'VAT', 0, 15)])
        entry('cost', '2026-10-03', [(food, 'Food', 300, 0), (salary, 'Salary', 200, 0), (cash, 'Paid', 0, 500)])
        entry('non-operating', '2026-10-03', [(nonop, 'expense', 80, 0), (offset, 'offset', 0, 30), (cash, 'paid', 0, 50)])
        service = self.env['baseer.dashboard2.service']
        data = service._accounting([company.id], date(2026, 10, 1), date(2026, 10, 31))
        grouped = service._tooltip_accounting_months([company.id], date(2026, 10, 1), date(2026, 10, 31))['2026-10']
        for key in ('sales_net', 'gross_profit', 'operating_profit', 'net_profit', 'breakeven', 'ratios'):
            self.assertEqual(grouped[key], data[key], key)
        for key, value in data['categories'].items():
            self.assertEqual(grouped['categories'].get(key, 0), value, key)
        settings = self.env['baseer.dashboard2.settings'].search([('company_id', '=', company.id)], limit=1)
        settings.food_purchase_account_ids = False
        self.assertFalse(service._purchases([company.id], date(2026, 10, 1), date(2026, 10, 31), 1000)['available'])
        settings._seed_food_purchase_accounts()
        self.assertIn(food, settings.food_purchase_account_ids)
        purchases = service._purchases([company.id], date(2026, 10, 1), date(2026, 10, 31), 1000)
        self.assertEqual((purchases['value'], purchases['pct']), (300, 30))
        settings.food_purchase_account_ids = salary
        settings._seed_food_purchase_accounts()
        self.assertEqual(settings.food_purchase_account_ids, salary)
        self.assertEqual(service._purchases([company.id], date(2026, 10, 1), date(2026, 10, 31), 1000)['value'], 200)
        timeline = service._timeline([company.id], date(2026, 10, 2), 'monthly')
        self.assertEqual(timeline['stats']['end_date'], '2026-10-02')
        self.assertEqual(timeline['stats']['ytd'], 900)
        self.assertEqual(timeline['months'][9]['value'], 900)
        self.assertTrue(timeline['months'][9]['partial'])
        self.assertEqual(service._timeline([company.id], date(2026, 10, 31), 'monthly')['stats']['end_date'], '2026-10-04')
        self.assertEqual(data['sales_net'], 1000)
        self.assertEqual(data['categories']['food_cost'], 300)
        self.assertEqual(data['categories']['salaries'], 200)
        self.assertEqual(data['categories']['non_operating'], 50)
        self.assertEqual(data['operating_profit'], 450)
        self.assertEqual(data['net_profit'], 450)
        common = {'company_key': str(company.id), 'period': {'mode': 'month', 'month': '2026-10'}}
        for section, key, expected in [('pnl', 'salaries', 200), ('ratios', 'food_pct', 300), ('overview', 'purchases', 200)]:
            action = service.get_drilldown(dict(common, section=section, key=key, pnl_view='month', column=0))
            lines = self.env[action['res_model']].with_context(**action['context']).search(action['domain'])
            self.assertEqual(sum(lines.mapped('balance')), expected)
            self.assertEqual(action['context']['allowed_company_ids'], [company.id])
            self.assertTrue(all(action['context'][flag] is False for flag in ('create', 'edit', 'delete', 'duplicate')))
        with self.assertRaises(UserError):
            service.get_drilldown(dict(common, section='pnl', key='unknown', pnl_view='month'))
        self.assertFalse(set(service._scope(str(company.id))) & {54, 56})
        with self.assertRaises(AccessError):
            service._scope('all')
        for cid in (54, 56):
            with self.assertRaises(AccessError):
                service.get_drilldown(dict(common, company_key=str(cid), section='overview', key='purchases'))
        sales, _, _, _ = service._sales_summary([company.id], date(2026, 10, 1), date(2026, 10, 31))
        comparison = service._tooltip_sales_months([company.id], date(2026, 10, 1), date(2026, 10, 31))['2026-10']
        for key in ('gross', 'apps', 'apps_pct', 'channels'):
            self.assertEqual(comparison[key], sales[key], key)
        for key in ('value', 'avg_ticket'):
            self.assertEqual(comparison['customers'][key], sales['customers'][key], key)
        self.assertEqual(sales['channels']['cash'], 540)
        self.assertEqual(sales['channels']['keeta'], 360)
        for section, key, expected in [('revenue', 'gross', -service._accounting_gross([company.id], date(2026, 10, 1), date(2026, 10, 31))['sales_net']), ('revenue', 'apps', sales['apps']), ('inout', 'gross', sales['gross'])]:
            action = service.get_drilldown(dict(common, section=section, key=key, month='2026-10'))
            lines = self.env[action['res_model']].with_context(**action['context']).search(action['domain'])
            self.assertAlmostEqual(sum(lines.mapped('balance')), expected, places=2)
        action = service.get_drilldown(dict(common, section='inout', key='sales_vat', month='2026-10'))
        lines = self.env[action['res_model']].with_context(**action['context']).search(action['domain'])
        self.assertAlmostEqual(-sum(lines.mapped('balance')), service._sales_vat([company.id], date(2026, 10, 1), date(2026, 10, 31))['value'], places=2)
        # Summary channel amounts, including applications, retain their VAT-inclusive basis.
        self.assertEqual(sales['apps'], 360)
        self.assertAlmostEqual(sales['apps_pct'], 360 / 1015 * 100, places=2)
        self.assertEqual(sales['channels']['card'], 115)
        self.assertEqual(sales['source_counts']['summary'], 3)
        self.assertEqual(service._sales_vat([company.id], date(2026, 10, 1), date(2026, 10, 31))['value'], 15)
        self.assertFalse(sales['customers']['available'])
        self.env['ir.config_parameter'].set_param('baseer_dashboard2.company_map', '%s:Test' % company.id)
        pnl = service.get_section('pnl', {'company_key': str(company.id), 'period': {'mode': 'month', 'month': '2026-10'}})
        revenue_row = next(row for row in pnl['rows'] if row['key'] == 'revenue')
        self.assertAlmostEqual(sum(child['months'][-1] for child in revenue_row['children']), revenue_row['months'][-1], places=2)
        self.assertEqual(len(revenue_row['months']), 1)
        self.assertEqual(revenue_row['total'], pnl['trend'][-1]['data']['sales_net'])
        self.assertEqual(revenue_row['pct'], 100)
        from ..models.service import PNL_DEFAULT_VIEW
        self.assertEqual(service.get_meta()['pnl_default_view'], PNL_DEFAULT_VIEW)
        base_params = {'company_key': str(company.id), 'period': {'mode': 'month', 'month': '2026-10'}}
        views = {view: service.get_section('pnl', {**base_params, 'pnl_view': view}) for view in ('quarter', 'year')}
        self.assertEqual(len(views['quarter']['pnl_columns']), 1)
        self.assertIn('الرابع 2026', views['quarter']['pnl_columns'][0]['label'])
        self.assertEqual(len(views['year']['pnl_columns']), 12)
        self.assertEqual(views['year']['pnl_columns'][0]['month'], '2025-11')
        for row in views['year']['rows']:
            self.assertAlmostEqual(row['total'], sum(v or 0 for v in row['months']), places=2)
            for child in row['children']:
                self.assertAlmostEqual(child['total'], sum(v or 0 for v in child['months']), places=2)
        quarter_months = [service.get_section('pnl', {**base_params, 'period': {'mode': 'month', 'month': '2026-%02d' % m}}) for m in (10, 11, 12)]
        for row in views['quarter']['rows']:
            month_rows = [next(r for r in month['rows'] if r['key'] == row['key']) for month in quarter_months]
            self.assertAlmostEqual(row['total'], sum(r['total'] for r in month_rows), places=2)
            for child in row['children']:
                self.assertAlmostEqual(child['total'], sum(next((c['total'] for c in r['children'] if c['key'] == child['key']), 0) for r in month_rows), places=2)
        year_months = [service.get_section('pnl', {**base_params, 'period': {'mode': 'month', 'month': col['month']}}) for col in views['year']['pnl_columns']]
        for row in views['year']['rows']:
            self.assertAlmostEqual(row['total'], sum(next(r['total'] for r in month['rows'] if r['key'] == row['key']) for month in year_months), places=2)
        clipped = service.get_section('pnl', {**base_params, 'pnl_view': 'range', 'pnl_range': {'date_from': '2026-10-02', 'date_to': '2026-10-03'}})
        self.assertEqual(next(r['total'] for r in clipped['rows'] if r['key'] == 'revenue'), -100)
        with self.assertRaises(UserError):
            service.get_section('pnl', {**base_params, 'pnl_view': 'invalid'})
        with self.assertRaises(UserError):
            service.get_section('pnl', {**base_params, 'pnl_view': 'range', 'pnl_range': {'date_from': '2026-10-03', 'date_to': '2026-10-02'}})
        self.assertIsNone(service._timeline([company.id], date(2026, 10, 31), 'monthly')['months'][8]['value'])
        yearly = service._timeline([company.id], date(2026, 10, 31), 'yearly')['years']
        self.assertEqual(yearly[-1]['value'], 1000)
        self.assertIsNone(yearly[-1]['previous'])
        zakat = account('400072', 'expense')
        entry('annual zakat', '2026-10-05', [(zakat, 'Zakat', 100, 0), (cash, 'Paid', 0, 100)])
        params = {'company_key': str(company.id), 'period': {'mode': 'month', 'month': '2026-10'}}
        expense = service.get_section('expenses', params)
        overview = service.get_section('overview', params)
        self.assertEqual(overview['breakeven_series'][-1]['safety_margin'], overview['current']['safety_margin'])
        self.assertNotIn('zakat_tax', [row['key'] for row in expense['ranked']])
        self.assertEqual(sum(row['amount'] for row in expense['ranked']), 550)
        self.assertEqual(next(row['amount'] for row in expense['ranked'] if row['key'] == 'other_opex'), 50)
        self.assertEqual(next(row['amount'] for row in overview['bridge'] if row['key'] == 'other_opex'), -50)
        self.assertNotIn('non_operating', [row['key'] for row in expense['ranked']])
        self.assertEqual(overview['kpis']['expenses_total']['value'], 650)
        self.assertEqual(next(row['amount'] for row in overview['bridge'] if row['key'] == 'zakat_tax'), -100)
        entry('negative non-operating', '2026-10-06', [(nonop, 'credit', 0, 52.18), (cash, 'cash', 52.18, 0)])
        expense = service.get_section('expenses', params)
        overview = service.get_section('overview', params)
        self.assertAlmostEqual(next(row['amount'] for row in expense['ranked'] if row['key'] == 'other_opex'), -2.18)
        self.assertAlmostEqual(sum(row['amount'] for row in expense['ranked']), 497.82)
        self.assertAlmostEqual(next(row['amount'] for row in overview['bridge'] if row['key'] == 'other_opex'), 2.18)
        other = account('400032', 'expense')
        entry('other and leftover', '2026-10-07', [(other, 'other', 1248, 0), (nonop, 'leftover', 4.36, 0), (cash, 'paid', 0, 1252.36)])
        expense = service.get_section('expenses', params)
        overview = service.get_section('overview', params)
        pnl = service.get_section('pnl', params)
        bridge = overview['bridge']
        other_rows = [row for row in bridge if row['key'] in ('other_opex', 'other_non_operating')]
        self.assertEqual(len(other_rows), 1)
        self.assertAlmostEqual(other_rows[0]['amount'], -1250.18)
        operating_index = next(i for i, row in enumerate(bridge) if row['key'] == 'operating_profit')
        self.assertLess(bridge.index(other_rows[0]), operating_index)
        self.assertAlmostEqual(bridge[operating_index]['amount'], overview['current']['gross_profit'] - 200 - 1250.18)
        self.assertAlmostEqual(bridge[-1]['amount'], overview['current']['net_profit'])
        expense_other = next(row for row in expense['ranked'] if row['key'] == 'other_opex')
        pnl_other = next(row for row in pnl['rows'] if row['key'] == 'other_opex')
        self.assertAlmostEqual(expense_other['amount'], 1250.18)
        self.assertAlmostEqual(expense_other['trend'][-1], 1250.18)
        self.assertAlmostEqual(pnl_other['months'][-1], -1250.18)
        self.assertAlmostEqual(sum(child['months'][-1] for child in pnl_other['children']), -1250.18)
        self.assertNotIn('non_operating', [row['key'] for row in pnl['rows']])
        from unittest.mock import patch
        with patch('odoo.addons.baseer_dashboard2.models.sections.incomplete_fixed_costs', return_value=True):
            partial = service.get_section('overview', params)
        self.assertEqual(partial['breakeven']['reason'], 'incomplete_costs')
        self.assertIsNone(partial['breakeven']['value'])
        self.assertIsNone(partial['breakeven']['day'])
        self.assertIsNone(partial['breakeven_series'][-1]['breakeven'])
        self.assertEqual(partial['breakeven_series'][-1]['margin_pct'], overview['breakeven_series'][-1]['margin_pct'])
        self.assertEqual(partial['breakeven_series'][:-1], overview['breakeven_series'][:-1])
        # Overview cards use the same month completeness flag as the bridge data.
        with patch('odoo.addons.baseer_dashboard2.models.sections.fields.Date.context_today', return_value=date(2026, 10, 15)):
            october = service.get_section('overview', params)
        self.assertTrue(october['trend'][-1]['partial'])
        self.assertTrue(october['purchases']['trend'][-1]['partial'])
        self.assertEqual(october['breakeven_series'][-1]['partial'], october['trend'][-1]['partial'])
        self.assertEqual(october['bridge'][-1]['pct'], october['current']['ratios']['net_margin_pct'])
        fee = account('400051', 'expense')
        commission = account('400011', 'expense')
        entry('bank fee', '2026-10-08', [(fee, 'fee', 20, 0), (cash, 'paid', 0, 20)])
        def check_bridge(expected):
            overview = service.get_section('overview', params)
            card = service.get_section('revenue', params)['commissions']
            rows = {row['key']: row['amount'] for row in overview['bridge']}
            self.assertEqual(card['available'], bool(expected))
            self.assertEqual(card['amount'], expected)
            self.assertEqual('commissions' in rows, card['available'])
            if expected:
                self.assertEqual(rows['commissions'], -expected)
            self.assertAlmostEqual(rows['other_opex'], -1270.18)
            self.assertEqual(rows['net_profit'], overview['current']['net_profit'])
            return rows
        check_bridge(0)
        entry('app commission', '2026-10-09', [(commission, 'fee', 1, 0), (cash, 'paid', 0, 1)])
        check_bridge(1)
        entry('app commission reversal', '2026-10-10', [(commission, 'refund', 0, 1), (cash, 'received', 1, 0)])
        check_bridge(0)
        settings.app_commission_account_ids = fee
        configured = {row['key']: row['amount'] for row in service.get_section('overview', params)['bridge']}
        self.assertEqual(configured['commissions'], -20)
        self.assertAlmostEqual(configured['other_opex'], -1250.18)
        self.assertEqual(service.get_section('revenue', params)['commissions']['amount'], 20)
        self.assertEqual(service.get_section('heatmap', params)['period'], {'date_from': '2026-10-01', 'date_to': '2026-10-31'})
        # Customer chart values and month labels share chronological trend order.
        revenue_trend = service.get_section('revenue', params)['trend']
        self.assertEqual([m['month'] for m in revenue_trend], sorted(m['month'] for m in revenue_trend))
        self.assertEqual(revenue_trend[-1]['month'], '2026-10')
        self.assertIn('customers', revenue_trend[-1]['data'])

    def test_all_sections_smoke(self):
        company = self.env.company
        self.env['ir.config_parameter'].set_param('baseer_dashboard2.company_map', '%s:Test' % company.id)
        params = {'company_key': str(company.id), 'period': {'mode': 'month', 'month': '2026-10'}, 'heatmap_month': '2026-10'}
        service = self.env['baseer.dashboard2.service']
        for section in ('overview', 'revenue', 'expenses', 'ratios', 'pnl', 'inout', 'heatmap'):
            self.assertTrue(service.get_section(section, params)['available'], section)
        self.assertEqual(service.get_section('overview', params)['breakeven'], service.get_section('ratios', params)['breakeven'])
        revenue = service.get_section('revenue', params)
        self.assertEqual(len(revenue['apps_trend']), 10)
        self.assertIn('gross', revenue['current'])
        self.assertIn('apps_pct', revenue['current'])
        self.assertTrue(all('previous_year' in month for month in revenue['trend']))
        overview = service.get_section('overview', params)
        self.assertTrue(all('previous_year' in month for month in overview['trend']))
        self.assertTrue(all('previous_year' in month for month in overview['purchases']['trend']))
        self.assertTrue(all('previous_year_trend' in kpi for kpi in overview['kpis'].values()))
        cash = service.get_section('inout', params)
        self.assertTrue(all('previous_year' in month for month in cash['months']))
        pnl = service.get_section('pnl', dict(params, pnl_view='year'))
        self.assertTrue(all('previous_year_months' in row for row in pnl['rows']))
        heatmap = service.get_section('heatmap', params)
        self.assertEqual(len(heatmap['hours']['matrix']), 7 * 24)
        self.assertTrue(all('orders' in cell for cell in heatmap['hours']['matrix']))
        self.assertIn('date_to', heatmap['hours']['period'])
        self.assertIn('partial', heatmap['hours'])

    def test_scope_and_targets(self):
        from odoo.tests.common import new_test_user
        company = self.env.company
        other = self.env['res.company'].create({'name': 'Dashboard test company'})
        self.env['ir.config_parameter'].set_param('baseer_dashboard2.company_map', f'{company.id}:One,{other.id}:Two,54:Forbidden,56:Forbidden')
        reader = new_test_user(self.env, login='bd2_readonly', groups='account.group_account_readonly', company_id=company.id, company_ids=[(6, 0, [company.id])])
        manager = new_test_user(self.env, login='bd2_manager', groups='account.group_account_manager', company_id=company.id, company_ids=[(6, 0, [company.id, other.id])])
        service = self.env['baseer.dashboard2.service']
        self.assertEqual([c['key'] for c in service.with_user(reader).get_meta()['companies']], [str(company.id)])
        result = service.with_user(reader).get_section('overview', {'company_key': str(company.id), 'period': {'mode': 'month', 'month': '2026-10'}})
        self.assertTrue(result['available'])
        for section in ('revenue', 'expenses', 'ratios', 'pnl', 'inout', 'heatmap'):
            self.assertTrue(service.with_user(reader).get_section(section, {'company_key': str(company.id), 'period': {'mode': 'month', 'month': '2026-10'}})['available'])
        with self.assertRaises(AccessError):
            service.with_user(reader)._scope(str(other.id))
        with self.assertRaises(AccessError):
            service.with_user(reader).save_target(str(company.id), 'food_pct', 29)
        self.assertTrue(service.with_user(manager).save_target(str(company.id), 'food_pct', 29))
        targets = service._targets([company.id], {'ratios': {'food_pct': 111.2}})
        self.assertEqual(targets['food_pct']['status'], 'bad')
        manager_a = service.with_user(manager).with_context(allowed_company_ids=[company.id])
        self.assertEqual(manager_a._scope(str(company.id)), [company.id])
        with self.assertRaises(AccessError):
            manager_a._scope('all')
        with self.assertRaises(AccessError):
            manager_a._scope(str(other.id))
        manager_b = service.with_user(manager).with_context(allowed_company_ids=[other.id])
        self.assertEqual(manager_b._scope(str(other.id)), [other.id])

    def test_cash_custody_and_transfer(self):
        from datetime import date
        company = self.env.company
        account_model = self.env['account.account'].with_company(company)
        def account(code, account_type):
            return account_model.create({'code': code, 'name': code, 'account_type': account_type, 'company_ids': [(6, 0, [company.id])]})
        custody = account('108990', 'asset_current')
        bank = account('D210100', 'asset_cash')
        salary = account('400003', 'expense')
        journal = self.env['account.journal'].create({'name': 'عهدة اختبار', 'code': 'D2CUS', 'type': 'cash', 'company_id': company.id, 'default_account_id': custody.id})
        settings = self.env['baseer.dashboard2.settings'].search([('company_id', '=', company.id)], limit=1) or self.env['baseer.dashboard2.settings'].create({'company_id': company.id})
        settings.write({'liquidity_account_ids': [(4, custody.id)], 'liquidity_ids': [(0, 0, {'account_id': custody.id, 'kind': 'custody', 'label': 'عهدة اختبار'})]})
        empty = self.env['baseer.dashboard2.service']._inout([company.id], date(2026, 9, 30))
        self.assertTrue({'salaries', 'rent', 'utilities', 'purchases', 'commissions', 'marketing', 'non_operating', 'other'} <= set(empty['total']['items']))
        self.assertTrue({'bank', 'cash'} <= set(empty['total']['sources']))
        self.assertEqual(empty['total']['sources']['عهدة اختبار'], 0)
        self.assertTrue(all(m['outgoing']['sources']['عهدة اختبار'] == 0 for m in empty['months']))
        def entry(debit_account, amount):
            move = self.env['account.move'].create({'journal_id': journal.id, 'date': '2026-10-03', 'line_ids': [
                (0, 0, {'name': 'Debit', 'account_id': debit_account.id, 'debit': amount, 'credit': 0}),
                (0, 0, {'name': 'Credit', 'account_id': custody.id, 'debit': 0, 'credit': amount})]})
            move.action_post()
        entry(salary, 200)
        entry(bank, 150)
        result = self.env['baseer.dashboard2.service']._cash_out([company.id], date(2026, 10, 1), date(2026, 10, 31))
        self.assertEqual(result['total'], 200)
        self.assertEqual(result['items']['salaries'], 200)
        self.assertEqual(result['sources']['عهدة اختبار'], 200)
        settings.write({'excluded_journal_ids': [(6, 0, [journal.id])]})
        result = self.env['baseer.dashboard2.service']._cash_out([company.id], date(2026, 10, 1), date(2026, 10, 31))
        self.assertTrue(result['available'])
        self.assertEqual(result['total'], 200)


    def test_cash_out_excludes_vat_and_keeps_zakat(self):
        from datetime import date
        company = self.env.company
        model = self.env['account.account'].with_company(company)
        def account(code, kind):
            return model.create({'code': code, 'name': code, 'account_type': kind, 'company_ids': [(6, 0, [company.id])]})
        bank = account('D2VATBANK', 'asset_cash')
        vat = account('202003', 'liability_payable')
        zakat = account('400072', 'expense')
        journal = self.env['account.journal'].create({'name': 'VAT test', 'code': 'D2VAT', 'type': 'general', 'company_id': company.id})
        move = self.env['account.move'].create({'journal_id': journal.id, 'date': '2026-10-05', 'line_ids': [
            (0, 0, {'name': 'VAT', 'account_id': vat.id, 'debit': 100}),
            (0, 0, {'name': 'Zakat', 'account_id': zakat.id, 'debit': 50}),
            (0, 0, {'name': 'Bank', 'account_id': bank.id, 'credit': 150})]})
        move.action_post()
        service = self.env['baseer.dashboard2.service']
        out = service._cash_out([company.id], date(2026, 10, 1), date(2026, 10, 31))
        self.assertEqual(out['total'], 50)
        self.assertEqual(out['items']['zakat_tax'], 50)
        self.assertNotIn('vat_paid', out['items'])
        self.assertAlmostEqual(sum(out['items'].values()), out['total'], places=2)
        self.assertAlmostEqual(sum(out['sources'].values()), out['total'], places=2)
        params = {'company_key': str(company.id), 'period': {'mode': 'month', 'month': '2026-10'}}
        available = service.get_cash_drill_availability(params)
        self.assertNotIn('total', available['total'].get('2026-10', []))
        self.assertNotIn('zakat_tax', available['items'].get('2026-10', []))
        with self.assertRaises(UserError):
            service.get_drilldown(dict(params, section='inout', key='cash_out', group='total', month='2026-10'))
        report = service._inout([company.id], date(2026, 10, 31))
        self.assertEqual(report['months'][-1]['outgoing']['total'], 50)
        self.assertEqual(report['total']['outgoing'], 50)
        self.assertEqual(report['months'][-1]['net'], report['months'][-1]['incoming']['gross'] - 50)
        self.assertAlmostEqual(sum(report['total']['items'].values()), report['total']['outgoing'], places=2)
        self.assertAlmostEqual(sum(report['total']['sources'].values()), report['total']['outgoing'], places=2)

    def test_pos_sales(self):
        from datetime import date, timedelta
        company = self.env.company
        settings = self.env['baseer.dashboard2.settings'].search([('company_id', '=', company.id)], limit=1)
        settings.app_balance_start_date = '2026-10-01'
        settings.pos_cutover_date = False
        method = self.env['pos.payment.method'].create({'name': 'cash', 'company_id': company.id})
        journal = self.env['account.journal'].create({'name': 'POS sales', 'code': 'D2POS', 'type': 'sale', 'company_id': company.id})
        misc = self.env['account.journal'].create({'name': 'Noorix', 'code': 'D2NOO', 'type': 'general', 'company_id': company.id})
        config = self.env['pos.config'].create({'name': 'Dashboard POS', 'company_id': company.id, 'journal_id': journal.id, 'payment_method_ids': [(6, 0, [method.id])]})
        summary_config = self.env['pos.config'].create({'name': 'ملخصات', 'company_id': company.id, 'journal_id': journal.id, 'payment_method_ids': [(6, 0, [method.id])]})
        account = self.env['account.account'].with_company(company)
        cash = account.create({'code': 'D2NC', 'name': 'Cash', 'account_type': 'asset_cash', 'company_ids': [(6, 0, [company.id])]})
        revenue = account.create({'code': 'D2NR', 'name': 'Sales', 'account_type': 'income', 'company_ids': [(6, 0, [company.id])]})
        def entry(day, amount=300, label='cash'):
            move = self.env['account.move'].create({'journal_id': misc.id, 'date': day, 'line_ids': [
                (0, 0, {'name': label, 'account_id': cash.id, 'debit': amount, 'credit': 0}),
                (0, 0, {'name': 'sale', 'account_id': revenue.id, 'debit': 0, 'credit': amount})]})
            move.action_post()
            return move
        def order(session, day, amount):
            rec = self.env['pos.order'].create({'company_id': company.id, 'session_id': session.id, 'date_order': str(day) + ' 10:00:00', 'state': 'paid', 'amount_tax': 0, 'amount_total': amount, 'amount_paid': amount, 'amount_return': 0})
            self.env['pos.payment'].create({'pos_order_id': rec.id, 'payment_method_id': method.id, 'amount': amount})
        def new_session(config):
            self.env['pos.session'].search([('config_id', '=', config.id), ('state', '!=', 'closed')]).write({'state': 'closed'})
            return self.env['pos.session'].create({'config_id': config.id})
        service = self.env['baseer.dashboard2.service']
        def result(day):
            return service._sales_summary([company.id], day, day)
        # Repeated Noorix days retain their full amount despite real and tiny orders.
        for start, count in [(date(2026, 10, 25), 1), (date(2026, 11, 1), 16), (date(2026, 9, 24), 9)]:
            for offset in range(count):
                day = start + timedelta(days=offset)
                entry(day)
                session = new_session(config)
                order(session, day, 1)
                order(session, day, 115)
                summary, days, _, hours = result(day)
                self.assertEqual(summary['gross'], 300)
                self.assertEqual(days[(company.id, day)]['source'], 'summary')
                self.assertEqual(summary['customers']['value'], 1)
                self.assertEqual(sum(row['orders'] for row in hours.values()), 1)
                self.assertFalse(summary['warnings'])
        # The configured cutover excludes earlier real orders from counts and hours.
        settings.pos_cutover_date = '2026-10-03'
        before = result(date(2026, 9, 24))
        after = result(date(2026, 10, 25))
        self.assertIsNone(before[0]['customers']['value'])
        self.assertEqual(sum(row['orders'] for row in before[3].values()), 0)
        self.assertEqual(after[0]['customers']['value'], 1)
        settings.pos_cutover_date = '2026-11-19'
        for day in (date(2026, 11, 19), date(2026, 11, 20)):
            order(new_session(config), day, 80)
        november = service._sales_summary([company.id], date(2026, 11, 1), date(2026, 11, 30))[0]
        self.assertEqual(november['customers']['value'], 2)
        action = service.get_drilldown({'company_key': str(company.id), 'period': {'mode': 'month', 'month': '2026-11'}, 'section': 'revenue', 'key': 'customers'})
        orders = self.env[action['res_model']].with_context(**action['context']).search(action['domain'])
        self.assertEqual(sum(1 if order.amount_total > 0 else -1 for order in orders), november['customers']['value'])
        self.assertEqual(november['customers']['avg_ticket'], 80)
        self.assertEqual(november['customers']['cutover_date'], '2026-11-19')
        october = service._sales_summary([company.id], date(2026, 10, 1), date(2026, 10, 31))[0]
        self.assertIsNone(october['customers']['value'])
        self.assertFalse(october['customers']['cutover_date'])
        self.assertFalse(service._sales_summary([company.id], date(2026, 11, 20), date(2026, 11, 30))[0]['customers']['cutover_date'])
        settings.pos_cutover_date = False
        # A cancelled session closing cannot add its orders to Noorix.
        cancelled_day = date(2026, 10, 1)
        cancelled = new_session(config)
        cancelled.name = 'TEST/01438'
        cancelled_move = entry(cancelled_day, 115)
        cancelled_move.button_draft()
        cancelled_move.button_cancel()
        cancelled.move_id = cancelled_move
        order(cancelled, cancelled_day, 115)
        self.assertEqual(result(cancelled_day)[0]['gross'], 300)
        self.assertFalse(result(cancelled_day)[0]['warnings'])
        # An override does not remove the underlying summary replacement.
        override = self.env['baseer.dashboard2.source.override'].create({
            'settings_id': settings.id, 'date_from': cancelled_day, 'date_to': cancelled_day, 'source': 'pos'})
        self.assertFalse(result(cancelled_day)[0]['warnings'])
        override.unlink()
        missing_day = date(2026, 10, 5)
        missing = new_session(config)
        missing.name = 'TEST/01439'
        missing_move = entry(missing_day, 115)
        missing_move.button_draft()
        missing_move.button_cancel()
        missing.move_id = missing_move
        order(missing, missing_day, 115)
        self.assertEqual(result(missing_day)[0]['warnings'][0]['label'], 'جلسة إقفال ملغاة لم تُعد: 01439 — مفقود 115 (1 طلب)')
        order(missing, date(2026, 10, 1), 30)  # Covered on a different order day.
        order(missing, date(2026, 10, 6), 25)
        warnings = service._sales_summary([company.id], date(2026, 10, 1), date(2026, 10, 6))[0]['warnings']
        self.assertEqual([(w['date'], w['label']) for w in warnings], [('2026-10-05', 'جلسة إقفال ملغاة لم تُعد: 01439 — مفقود 115 (1 طلب)'), ('2026-10-06', 'جلسة إقفال ملغاة لم تُعد: 01439 — مفقود 25 (1 طلب)')])
        replacement = entry(missing_day, 2)
        replacement.ref = missing.name
        self.assertFalse(result(missing_day)[0]['warnings'])
        tiny_day = date(2026, 10, 6)
        tiny = new_session(config)
        tiny_move = entry(tiny_day, 1)
        tiny_move.button_draft()
        tiny_move.button_cancel()
        tiny.move_id = tiny_move
        order(tiny, tiny_day, 1)
        self.assertFalse(result(tiny_day)[0]['warnings'])
        test_day = date(2026, 10, 4)
        entry(test_day)
        test_session = new_session(config)
        test_session.move_id = entry(test_day, 1)
        order(test_session, test_day, 1)
        self.assertFalse(result(test_day)[0]['warnings'])
        day = date(2026, 10, 3)
        session = new_session(config)
        session.move_id = entry(day, 115)
        order(session, day, 115)
        order(session, day, 1)
        self.assertEqual(result(day)[0]['gross'], 115)
        self.assertEqual(result(day)[1][(company.id, day)]['source'], 'pos')
        action = service.get_drilldown({'company_key': str(company.id), 'period': {'mode': 'month', 'month': '2026-10'}, 'section': 'heatmap', 'key': 'gross', 'day': str(day)})
        self.assertEqual(action['res_model'], 'pos.payment')
        payments = self.env['pos.payment'].with_context(**action['context']).search(action['domain'])
        self.assertEqual(sum(payments.mapped('amount')), 115)
        month_hours = service._sales_days([company.id], date(2026, 10, 1), date(2026, 10, 31))[3]
        action = service.get_drilldown({'company_key': str(company.id), 'period': {'mode': 'month', 'month': '2026-10'}, 'section': 'heatmap', 'key': 'hours', 'weekday': day.weekday(), 'hour': 13})
        orders = self.env['pos.order'].with_context(**action['context']).search(action['domain'])
        self.assertEqual(sum(1 if order.amount_total > 0 else -1 for order in orders), month_hours[(day.weekday(), 13)]['orders'])
        for day in (date(2026, 10, 25), date(2026, 10, 31)):
            if day.day == 31:
                entry(day)
            session = new_session(config)
            session.move_id = entry(day, 115)
            order(session, day, 115)
            summary, days, _, _ = result(day)
            self.assertEqual(summary['gross'], 415)
            self.assertEqual(days[(company.id, day)]['source'], 'mixed')
            self.assertEqual(len(summary['warnings']), 1)
            self.assertEqual(service._heatmap([company.id], '2026-10')['days'][day.day - 1]['source'], 'mixed')
        # The review cutoff suppresses both warning types but preserves sales.
        settings.app_balance_start_date = '2026-11-01'
        self.assertFalse(result(date(2026, 10, 25))[0]['warnings'])
        self.assertFalse(service._cancelled_session_warnings([company.id], date(2026, 10, 5), date(2026, 10, 6)))
        november = date(2026, 11, 20)
        late = new_session(config)
        late.name = 'TEST/01440'
        late_move = entry(november, 90)
        late_move.button_draft()
        late_move.button_cancel()
        late.move_id = late_move
        order(late, november, 90)
        self.assertEqual(result(november)[0]['warnings'][0]['label'], 'جلسة إقفال ملغاة لم تُعد: 01440 — مفقود 90 (1 طلب)')
        settings.app_balance_start_date = '2026-10-01'
        override = self.env['baseer.dashboard2.source.override'].create({'settings_id': settings.id, 'date_from': '2026-10-25', 'date_to': '2026-10-25', 'source': 'summary'})
        self.assertEqual(result(date(2026, 10, 25))[0]['gross'], 300)
        override.source = 'pos'
        self.assertEqual(result(date(2026, 10, 25))[0]['gross'], 115)
        override.source = 'auto'
        self.assertEqual(result(date(2026, 10, 25))[0]['gross'], 415)
        with self.assertRaises(ValidationError), self.cr.savepoint():
            self.env['baseer.dashboard2.source.override'].create({'settings_id': settings.id, 'date_from': '2026-10-25', 'date_to': '2026-10-26', 'source': 'pos'})
        day = date(2026, 9, 15)
        session = new_session(summary_config)
        session.move_id = entry(day, 500, 'keeta')
        order(session, day, 500)
        summary, _, _, _ = result(day)
        self.assertEqual(summary['gross'], 500)
        self.assertEqual(summary['apps'], 500)
        self.assertFalse(summary['customers']['available'])
        clearing = account.create({'code': 'D2CLR', 'name': 'Clearing', 'account_type': 'asset_current', 'company_ids': [(6, 0, [company.id])]})
        receipt = self.env['account.move'].create({'journal_id': misc.id, 'date': day, 'ref': 'Combine POS payments', 'line_ids': [
            (0, 0, {'name': 'cash', 'account_id': cash.id, 'debit': 500, 'credit': 0}),
            (0, 0, {'name': 'clearing', 'account_id': clearing.id, 'debit': 0, 'credit': 500})]})
        receipt.action_post()
        self.assertEqual(result(day)[0]['gross'], 500)

    def test_official_events_loaded(self):
        event = self.env.ref('baseer_dashboard2.event_ramadan_1447')
        self.assertEqual(str(event.date_from), '2026-02-18')
        self.assertEqual(str(event.date_to), '2026-03-19')
        self.assertFalse(event.company_ids)
        self.assertIn('المصدر:', event.note)

    def test_outstanding_reconciliation(self):
        from datetime import date
        company = self.env.company
        model = self.env['account.account'].with_company(company)
        def account(code, kind, reconcile=False):
            return model.create({'code': code, 'name': code, 'account_type': kind, 'reconcile': reconcile, 'company_ids': [(6, 0, [company.id])]})
        bank = account('D2BANK', 'asset_cash')
        outstanding = account('D2OUT', 'asset_current', True)
        salary = account('400003', 'expense')
        journal = self.env['account.journal'].create({'name': 'Bank', 'code': 'D2BNK', 'type': 'bank', 'company_id': company.id, 'default_account_id': bank.id})
        misc = self.env['account.journal'].create({'name': 'Misc', 'code': 'D2OTH', 'type': 'general', 'company_id': company.id})
        methods = journal.outbound_payment_method_line_ids
        self.assertTrue(methods)
        methods[0].payment_account_id = outstanding
        def entry(journal, debit, credit):
            move = self.env['account.move'].create({'journal_id': journal.id, 'date': '2026-10-03', 'line_ids': [
                (0, 0, {'name': 'Debit', 'account_id': debit.id, 'debit': 250, 'credit': 0}),
                (0, 0, {'name': 'Credit', 'account_id': credit.id, 'debit': 0, 'credit': 250})]})
            move.action_post()
            return move
        settings = self.env['baseer.dashboard2.settings'].search([('company_id', '=', company.id)], limit=1) or self.env['baseer.dashboard2.settings'].create({'company_id': company.id})
        settings.write({'outflow_journal_ids': [(6, 0, [journal.id])]})
        payment = entry(journal, outstanding, bank)
        expense = entry(misc, salary, outstanding)
        (payment.line_ids + expense.line_ids).filtered(lambda line: line.account_id == outstanding).reconcile()
        result = self.env['baseer.dashboard2.service']._cash_out([company.id], date(2026, 10, 1), date(2026, 10, 31))
        self.assertEqual(result['total'], 250)
        self.assertEqual(result['items']['salaries'], 250)
        service = self.env['baseer.dashboard2.service']
        params = {'company_key': str(company.id), 'period': {'mode': 'month', 'month': '2026-10'}}
        available = service.get_cash_drill_availability(params)
        self.assertIn('salaries', available['items']['2026-10'])
        action = service.get_drilldown(dict(params, section='inout', key='cash_out', group='items', item='salaries', month='2026-10'))
        lines = self.env[action['res_model']].with_context(**action['context']).search(action['domain'])
        self.assertEqual(-sum(lines.mapped('balance')), result['items']['salaries'])

    def test_unpaid_bill_not_outflow(self):
        from datetime import date
        company = self.env.company
        expense = self.env['account.account'].create({'code': 'D2EXP', 'name': 'Expense', 'account_type': 'expense', 'company_ids': [(6, 0, [company.id])]})
        payable = self.env['account.account'].create({'code': 'D2PAY', 'name': 'Payable', 'account_type': 'liability_payable', 'reconcile': True, 'company_ids': [(6, 0, [company.id])]})
        partner = self.env['res.partner'].create({'name': 'Supplier', 'property_account_payable_id': payable.id})
        journal = self.env['account.journal'].create({'name': 'Purchase', 'code': 'D2PUR', 'type': 'purchase', 'company_id': company.id})
        bill = self.env['account.move'].create({'move_type': 'in_invoice', 'journal_id': journal.id, 'partner_id': partner.id, 'invoice_date': '2026-10-03',
            'invoice_line_ids': [(0, 0, {'name': 'Purchase', 'account_id': expense.id, 'quantity': 1, 'price_unit': 100})]})
        service = self.env['baseer.dashboard2.service']
        settings = self.env['baseer.dashboard2.settings'].search([('company_id', '=', company.id)], limit=1)
        settings.food_purchase_account_ids = expense
        self.assertFalse(service._purchases([company.id], date(2026, 10, 1), date(2026, 10, 31), 1000)['has_bills'])
        bill.action_post()
        self.assertTrue(service._purchases([company.id], date(2026, 10, 1), date(2026, 10, 31), 1000)['has_bills'])
        self.assertEqual(service._tooltip_purchase_months([company.id], date(2026, 10, 1), date(2026, 10, 31))['2026-10'], service._purchases([company.id], date(2026, 10, 1), date(2026, 10, 31), 1000)['value'])
        action = service.get_drilldown({'company_key': str(company.id), 'period': {'mode': 'month', 'month': '2026-10'}, 'section': 'overview', 'key': 'purchases'})
        lines = self.env[action['res_model']].with_context(**action['context']).search(action['domain'])
        self.assertIn(bill, lines.mapped('move_id'))
        self.assertEqual(sum(lines.mapped('balance')), service._purchases([company.id], date(2026, 10, 1), date(2026, 10, 31), 1000)['value'])
        self.assertEqual(action['context']['group_by'], 'move_id')
        self.assertFalse(service._purchases([company.id], date(2026, 9, 1), date(2026, 9, 30), 1000)['has_bills'])
        self.assertEqual(abs(service._unpaid_bills([company.id], date(2026, 10, 31))['value']), 100)
        payment_journal = self.env['account.journal'].create({'name': 'Bill settlement', 'code': 'D2SET', 'type': 'general', 'company_id': company.id})
        payment = self.env['account.move'].create({'journal_id': payment_journal.id, 'date': '2026-11-10', 'line_ids': [
            (0, 0, {'name': 'Payable', 'account_id': payable.id, 'partner_id': partner.id, 'debit': 100, 'credit': 0}),
            (0, 0, {'name': 'Offset', 'account_id': expense.id, 'debit': 0, 'credit': 100})]})
        payment.action_post()
        (bill.line_ids + payment.line_ids).filtered(lambda line: line.account_id == payable).reconcile()
        self.assertEqual(service._unpaid_bills([company.id], date(2026, 10, 31))['value'], 100)
        self.assertEqual(service._unpaid_bills([company.id], date(2026, 11, 30))['value'], 0)
        self.assertEqual(service._cash_out([company.id], date(2026, 10, 1), date(2026, 10, 31))['total'], 0)

    def test_channel_mapping_and_unreceived(self):
        from datetime import date
        company = self.env.company
        settings = self.env['baseer.dashboard2.settings'].search([('company_id', '=', company.id)], limit=1) or self.env['baseer.dashboard2.settings'].create({'company_id': company.id})
        settings.app_balance_start_date = '2026-10-01'
        model = self.env['account.account'].with_company(company)
        def account(code, kind):
            return model.create({'code': code, 'name': code, 'account_type': kind, 'company_ids': [(6, 0, [company.id])]})
        wallet = account('D2WAL', 'asset_receivable')
        revenue = account('D2MAPREV', 'income')
        cash = account('D2MAPC', 'asset_cash')
        channel = self.env.ref('baseer_dashboard2.channel_keeta')
        self.env['baseer.dashboard2.channel.map'].create({'settings_id': settings.id, 'company_id': company.id, 'source': 'account', 'account_id': wallet.id, 'channel_id': channel.id, 'kind': 'app'})
        journal = self.env['account.journal'].create({'name': 'Summary', 'code': 'D2MAP', 'type': 'general', 'company_id': company.id})
        def entry(day, lines):
            move = self.env['account.move'].create({'journal_id': journal.id, 'date': day, 'line_ids': [(0, 0, {'account_id': acc.id, 'name': name, 'debit': debit, 'credit': credit}) for acc, name, debit, credit in lines]})
            move.action_post()
        entry('2026-09-01', [(wallet, 'opening', 20, 0), (cash, 'offset', 0, 20)])
        wallet2 = account('D2WAL2', 'asset_receivable')
        self.env['baseer.dashboard2.channel.map'].create({'settings_id': settings.id, 'company_id': company.id, 'source': 'account', 'account_id': wallet2.id, 'channel_id': self.env.ref('baseer_dashboard2.channel_hunger').id, 'kind': 'app'})
        entry('2026-10-01', [(wallet, 'cash', 100, 0), (revenue, 'sales', 0, 100)])
        entry('2026-10-02', [(wallet2, 'hunger', 30, 0), (revenue, 'sales', 0, 30)])
        entry('2026-10-03', [(cash, 'settlement', 20, 0), (wallet2, 'wallet', 0, 20)])
        entry('2026-11-01', [(cash, 'cash', 40, 0), (wallet, 'wallet', 0, 40)])
        excluded = account('D2EXCL', 'asset_receivable')
        nonreceivable = account('D2NONREC', 'asset_current')
        for acc in (excluded, nonreceivable):
            self.env['baseer.dashboard2.channel.map'].create({'settings_id': settings.id, 'company_id': company.id, 'source': 'account', 'account_id': acc.id, 'channel_id': channel.id, 'kind': 'app'})
            entry('2026-10-04', [(acc, 'app', 50, 0), (revenue, 'sales', 0, 50)])
        settings.write({'liquidity_account_ids': [(4, excluded.id)]})
        service = self.env['baseer.dashboard2.service']
        result = service._sales_summary([company.id], date(2026, 10, 1), date(2026, 10, 31))[0]
        self.assertEqual(result['channels']['keeta'], 200)
        self.assertEqual(result['apps_unreceived']['value'], 110)
        result = service._sales_summary([company.id], date(2026, 10, 1), date(2026, 11, 30))[0]
        self.assertEqual(result['apps_unreceived']['value'], 70)
        app = next(x for x in result['apps_unreceived']['breakdown'] if x['key'] == 'keeta')
        self.assertEqual(app['cumulative'], 80)
        settings.app_balance_start_date = '2026-11-01'
        unavailable = service._sales_summary([company.id], date(2026, 10, 1), date(2026, 10, 31))[0]['apps_unreceived']
        self.assertFalse(unavailable['available'])
        self.assertIsNone(unavailable['value'])
        self.assertEqual(unavailable['breakdown'], [])
        straddling = service._sales_summary([company.id], date(2026, 10, 1), date(2026, 11, 30))[0]['apps_unreceived']
        self.assertEqual(straddling['value'], 0)

    def test_seed_checks_and_preserves_settings(self):
        from unittest.mock import patch
        company = self.env.company
        other = self.env['res.company'].create({'name': 'Other seed company'})
        journal = self.env['account.journal'].create({'name': 'Seed bank', 'code': 'D2SED', 'type': 'bank', 'company_id': company.id})
        settings = self.env['baseer.dashboard2.settings'].search([('company_id', '=', company.id)], limit=1) or self.env['baseer.dashboard2.settings'].create({'company_id': company.id})
        settings.write({'outflow_journal_ids': [(6, 0, [journal.id])], 'custody_journal_ids': [(5, 0, 0)], 'excluded_journal_ids': [(5, 0, 0)]})
        defaults = {company.id: {'custody': (journal.id, journal.default_account_id.id), 'excluded': (99999998,)}, other.id: {'custody': (journal.id, journal.default_account_id.id), 'excluded': (journal.id,)}}
        with patch('odoo.addons.baseer_dashboard2.models.configuration.DOCUMENTED_DEFAULTS', defaults):
            self.env['baseer.dashboard2.settings']._seed_documented_defaults()
        self.assertEqual(settings.outflow_journal_ids, journal)
        self.assertEqual(settings.custody_journal_ids, journal)
        other_settings = self.env['baseer.dashboard2.settings'].search([('company_id', '=', other.id)])
        self.assertFalse(other_settings.custody_journal_ids)
        self.assertFalse(other_settings.excluded_journal_ids)
        settings.custody_journal_ids = [(5, 0, 0)]
        with patch('odoo.addons.baseer_dashboard2.models.configuration.DOCUMENTED_DEFAULTS', {company.id: {'custody': (journal.id, 99999999), 'excluded': ()}}):
            self.env['baseer.dashboard2.settings']._seed_documented_defaults()
        self.assertFalse(settings.custody_journal_ids)

    def test_app_balance_default_and_upgrade(self):
        from datetime import date
        from importlib.util import spec_from_file_location, module_from_spec
        from pathlib import Path
        model = self.env['baseer.dashboard2.settings']
        company = self.env['res.company'].browse(1)
        settings = model.search([('company_id', '=', company.id)], limit=1)
        settings.app_balance_start_date = False
        model._seed_documented_defaults(company_ids=[company.id])
        self.assertEqual(settings.app_balance_start_date, date(2026, 11, 1))
        path = Path(__file__).resolve().parents[1] / 'migrations/19.0.1.2.0/post-migration.py'
        spec = spec_from_file_location('dashboard2_migration_120', path)
        migration = module_from_spec(spec)
        spec.loader.exec_module(migration)
        for old, expected in [('2026-10-01', date(2026, 11, 1)), (False, date(2026, 11, 1)), ('2026-09-15', date(2026, 9, 15))]:
            settings.app_balance_start_date = old
            migration.migrate(self.env.cr, '19.0.1.1.0')
            settings.invalidate_recordset(['app_balance_start_date'])
            self.assertEqual(settings.app_balance_start_date, expected)

    def test_seed_cutover_only_when_empty(self):
        from datetime import date
        from ..models.configuration import DOCUMENTED_DEFAULTS
        self.assertEqual(DOCUMENTED_DEFAULTS[2]['pos_cutover_date'], '2026-11-19')
        settings_model = self.env['baseer.dashboard2.settings']
        company = self.env['res.company'].browse(1).exists()
        self.assertTrue(company)
        settings = settings_model.search([('company_id', '=', company.id)], limit=1)
        settings.pos_cutover_date = False
        settings_model._seed_documented_defaults(company_ids=[company.id])
        self.assertEqual(settings.pos_cutover_date, date(2026, 10, 3))
        settings.pos_cutover_date = '2026-11-01'
        settings_model._seed_documented_defaults(force=True, company_ids=[company.id])
        self.assertEqual(settings.pos_cutover_date, date(2026, 11, 1))

    def test_active_company_isolation(self):
        from datetime import date
        company = self.env.company
        other = self.env['res.company'].create({'name': 'Dashboard second company'})
        self.env.user.company_ids = [(4, other.id)]
        self.env['ir.config_parameter'].set_param('baseer_dashboard2.company_map', f'{company.id}:One,{other.id}:Two')
        for co, amount in ((company, 100), (other, 200)):
            env = self.env(context=dict(self.env.context, allowed_company_ids=[co.id]))
            revenue = env['account.account'].with_company(co).create({'code': 'D2R', 'name': 'Sales', 'account_type': 'income', 'company_ids': [(6, 0, [co.id])]})
            cash = env['account.account'].with_company(co).create({'code': 'D2C', 'name': 'Cash', 'account_type': 'asset_cash', 'company_ids': [(6, 0, [co.id])]})
            journal = env['account.journal'].create({'name': 'Misc', 'code': 'D2CO', 'type': 'general', 'company_id': co.id})
            move = env['account.move'].create({'journal_id': journal.id, 'company_id': co.id, 'date': '2026-10-01', 'line_ids': [
                (0, 0, {'name': 'Cash', 'account_id': cash.id, 'debit': amount, 'credit': 0}),
                (0, 0, {'name': 'Sales', 'account_id': revenue.id, 'debit': 0, 'credit': amount})]})
            move.action_post()
        service_a = self.env['baseer.dashboard2.service'].with_context(allowed_company_ids=[company.id])
        service_b = self.env['baseer.dashboard2.service'].with_context(allowed_company_ids=[other.id])
        first, last = date(2026, 10, 1), date(2026, 10, 31)
        self.assertEqual(service_a._accounting(service_a._scope(str(company.id)), first, last)['sales_net'], 100)
        self.assertEqual(service_b._accounting(service_b._scope(str(other.id)), first, last)['sales_net'], 200)
        with self.assertRaises(AccessError):
            service_a._scope('all')
        with self.assertRaises(AccessError):
            service_a._scope(str(other.id))
        with self.assertRaises(AccessError):
            service_b._scope(str(company.id))


class TestDashboardThemeLiterals(TransactionCase):
    def test_colour_literals_only_in_theme(self):
        import re
        from pathlib import Path
        root = Path(__file__).resolve().parents[1] / 'static' / 'src'
        pattern = re.compile(r"(?<![\w])#[0-9a-fA-F]{3,8}\b|\brgba?\s*\(")
        for path in root.rglob('*'):
            if path.is_file() and path.name != 'theme.scss':
                self.assertFalse(pattern.search(path.read_text()), str(path))

    def test_liquidity_reset_and_reconciliation(self):
        from datetime import date
        company = self.env.company
        model = self.env['account.account'].with_company(company)
        def account(code, kind, reconcile=False):
            return model.create({'code': code, 'name': code, 'account_type': kind, 'reconcile': reconcile, 'company_ids': [(6, 0, [company.id])]})
        bank = account('D2APP', 'asset_current')
        cash = account('D2CASH', 'asset_cash')
        salary = account('400003', 'expense')
        rent = account('400016', 'expense')
        payable = account('D2PAY2', 'liability_payable', True)
        intermediary = account('102014', 'asset_current', True)
        salaries_due = account('201090', 'liability_current')
        reset = account('999999', 'equity')
        revenue = account('D2REVENUE', 'income')
        journal = self.env['account.journal'].create({'name': 'Test misc', 'code': 'D2ZZ', 'type': 'general', 'company_id': company.id})
        settings = self.env['baseer.dashboard2.settings'].search([('company_id', '=', company.id)], limit=1) or self.env['baseer.dashboard2.settings'].create({'company_id': company.id})
        settings.write({'pos_cutover_date': '2026-11-01', 'liquidity_account_ids': [(4, bank.id)], 'liquidity_ids': [(0, 0, {'account_id': bank.id, 'kind': 'bank', 'label': 'حساب الأهلي — كيتا'})]})
        self.env['baseer.dashboard2.channel.map'].create({'settings_id': settings.id, 'company_id': company.id, 'source': 'account', 'account_id': bank.id, 'channel_id': self.env.ref('baseer_dashboard2.channel_keeta').id, 'kind': 'app'})
        def entry(debit, credit, amount, day='2026-10-03'):
            move = self.env['account.move'].create({'journal_id': journal.id, 'date': day, 'line_ids': [
                (0, 0, {'name': 'Debit', 'account_id': debit.id, 'debit': amount}),
                (0, 0, {'name': 'Credit', 'account_id': credit.id, 'credit': amount})]})
            move.action_post()
            return move
        entry(bank, revenue, 1000)
        entry(salary, bank, 100)
        payment = entry(payable, bank, 80)
        bill = entry(rent, payable, 80)
        (payment.line_ids | bill.line_ids).filtered(lambda line: line.account_id == payable).reconcile()
        payment2 = entry(intermediary, bank, 60)
        payroll = entry(salaries_due, intermediary, 60)
        (payment2.line_ids | payroll.line_ids).filtered(lambda line: line.account_id == intermediary).reconcile()
        entry(cash, bank, 50)
        entry(reset, bank, 20, '2026-10-31')
        service = self.env['baseer.dashboard2.service']
        out = service._cash_out([company.id], date(2026, 10, 1), date(2026, 10, 31))
        self.assertEqual(out['total'], 240)
        self.assertEqual(out['items']['salaries'], 160)
        self.assertEqual(out['items']['rent'], 80)
        self.assertEqual(out['sources']['حساب الأهلي — كيتا'], 240)
        before, _, _, _ = service._sales_summary([company.id], date(2026, 10, 1), date(2026, 10, 30))
        self.assertFalse(before['apps_unreceived']['available'])
        summary, _, _, _ = service._sales_summary([company.id], date(2026, 10, 1), date(2026, 10, 31))
        self.assertFalse(summary['apps_unreceived']['available'])
        self.assertEqual(summary['apps_unreceived']['breakdown'], [])
        after, _, _, _ = service._sales_summary([company.id], date(2026, 10, 1), date(2026, 11, 1))
        self.assertEqual(after['apps_unreceived']['value'], 0)

    def test_salaries_warning_three_months(self):
        company = self.env.company
        accounts = self.env['account.account'].with_company(company)
        salary = accounts.create({'code': '400003', 'name': 'رواتب | Salaries', 'account_type': 'expense', 'company_ids': [(6, 0, [company.id])]})
        cash = accounts.create({'code': 'D2SAC', 'name': 'Cash', 'account_type': 'asset_cash', 'company_ids': [(6, 0, [company.id])]})
        journal = self.env['account.journal'].create({'name': 'Salaries', 'code': 'D2SAL', 'type': 'general', 'company_id': company.id})
        for month, amount in [(7, 100), (8, 100), (9, 100), (10, 69)]:
            move = self.env['account.move'].create({'journal_id': journal.id, 'date': '2026-%02d-01' % month, 'line_ids': [
                (0, 0, {'name': 'Salary', 'account_id': salary.id, 'debit': amount}),
                (0, 0, {'name': 'Cash', 'account_id': cash.id, 'credit': amount})]})
            move.action_post()
        self.env['ir.config_parameter'].set_param('baseer_dashboard2.company_map', '%s:Configured label' % company.id)
        service = self.env['baseer.dashboard2.service']
        params = {'company_key': str(company.id), 'period': {'mode': 'month', 'month': '2026-10'}}
        for section in ('overview', 'expenses', 'pnl'):
            self.assertTrue(service.get_section(section, params)['salaries_warning'])
        no_salary = self.env['account.move'].create({'journal_id': journal.id, 'date': '2026-11-01', 'line_ids': [
            (0, 0, {'name': 'Expense', 'account_id': self.env['account.account'].create({'code': 'D2OTHER', 'name': 'Other', 'account_type': 'expense', 'company_ids': [(6, 0, [company.id])]}).id, 'debit': 10}),
            (0, 0, {'name': 'Cash', 'account_id': cash.id, 'credit': 10})]})
        no_salary.action_post()
        params_zero = {'company_key': str(company.id), 'period': {'mode': 'month', 'month': '2026-11'}}
        for section in ('overview', 'expenses', 'pnl'):
            self.assertTrue(service.get_section(section, params_zero)['salaries_warning'])
        self.assertIsNone(service._timeline([company.id], date(2026, 10, 31), 'monthly')['months'][6]['value'])
        overview = service.get_section('overview', params)
        self.assertNotIn('companies_compare', overview)
        self.assertEqual(service.get_meta()['companies'][0]['name'], company.name)
        self.assertEqual(next(a for a in overview['current']['accounts'] if a['account_id'] == salary.id)['name'], 'رواتب')

    def test_static_colours_are_theme_variables(self):
        """Keep literal colours in the light/dark theme, including SVG and JS."""
        import re
        from pathlib import Path

        root = Path(__file__).resolve().parents[1] / 'static' / 'src'
        names = ('aliceblue antiquewhite aqua aquamarine azure beige bisque black blanchedalmond blue blueviolet brown burlywood '
                 'cadetblue chartreuse chocolate coral cornflowerblue cornsilk crimson cyan darkblue darkcyan darkgoldenrod '
                 'darkgray darkgreen darkgrey darkkhaki darkmagenta darkolivegreen darkorange darkorchid darkred darksalmon '
                 'darkseagreen darkslateblue darkslategray darkslategrey darkturquoise darkviolet deeppink deepskyblue '
                 'dimgray dimgrey dodgerblue firebrick floralwhite forestgreen fuchsia gainsboro ghostwhite gold goldenrod '
                 'gray green greenyellow grey honeydew hotpink indianred indigo ivory khaki lavender lavenderblush '
                 'lawngreen lemonchiffon lightblue lightcoral lightcyan lightgoldenrodyellow lightgray lightgreen lightgrey '
                 'lightpink lightsalmon lightseagreen lightskyblue lightslategray lightslategrey lightsteelblue lightyellow '
                 'lime limegreen linen magenta maroon mediumaquamarine mediumblue mediumorchid mediumpurple mediumseagreen '
                 'mediumslateblue mediumspringgreen mediumturquoise mediumvioletred midnightblue mintcream mistyrose moccasin '
                 'navajowhite navy oldlace olive olivedrab orange orangered orchid palegoldenrod palegreen paleturquoise '
                 'palevioletred papayawhip peachpuff peru pink plum powderblue purple rebeccapurple red rosybrown royalblue '
                 'saddlebrown salmon sandybrown seagreen seashell sienna silver skyblue slateblue slategray slategrey snow '
                 'springgreen steelblue tan teal thistle tomato transparent turquoise violet wheat white whitesmoke yellow yellowgreen')
        literal = re.compile(r'(?i)(?<![\w-])#[0-9a-f]{3}(?:[0-9a-f]{3}(?:[0-9a-f]{2})?)?(?![\w-])|\b(?:rgba?|hsla?)\s*\(')
        named = re.compile(r'(?i)(?<![\w.-])(?:' + '|'.join(names.split()) + r')(?![\w-])')
        colour_value = re.compile(r'(?i)\b(?:color|background(?:-color)?|fill|stroke|border(?:-\w+)?|outline|box-shadow|text-shadow)\s*[:=]\s*([^;}>]+)')
        offenders = []
        for path in root.rglob('*'):
            if path.suffix not in ('.scss', '.js', '.xml') or path.name == 'theme.scss':
                continue
            for number, line in enumerate(path.read_text(encoding='utf-8').splitlines(), 1):
                if literal.search(line) or any(named.search(m.group(1)) for m in colour_value.finditer(line)):
                    offenders.append(f'{path.relative_to(root)}:{number}: {line.strip()}')
        self.assertFalse(offenders, '\n'.join(offenders))


class TestGlossaryBasis(TransactionCase):
    def test_apps_ratio_is_gross(self):
        from ..models.service import SOURCES
        self.assertIn('شاملة الضريبة', SOURCES['ratios'])


class TestDashboardRequestMemo(TransactionCase):
    def test_accounting_memo_matches_direct_and_is_isolated(self):
        service = self.env['baseer.dashboard2.service']
        ids = [self.env.company.id]
        first, last = date(2026, 1, 1), date(2026, 1, 31)
        direct = service._accounting(ids, first, last)
        memo = service.with_context(_bd2_request_cache={})
        result = memo._accounting(ids, first, last)
        self.assertEqual(result, direct)
        result['categories']['changed'] = 42
        self.assertEqual(memo._accounting(ids, first, last), direct)

    def test_sales_days_memo_is_isolated(self):
        service = self.env['baseer.dashboard2.service'].with_context(_bd2_request_cache={})
        ids = [self.env.company.id]
        first, last = date(2026, 1, 1), date(2026, 1, 31)
        expected = service._sales_days(ids, first, last)
        result = service._sales_days(ids, first, last)
        result[0][(self.env.company.id, first)] = {'changed': True}
        self.assertEqual(service._sales_days(ids, first, last), expected)

    def test_category_request_memo_matches_original_rules(self):
        service = self.env['baseer.dashboard2.service'].with_context(_bd2_request_cache={})
        categories = self.env['baseer.dashboard2.category'].search([])
        companies = self.env['res.company'].search([], limit=2)
        accounts = self.env['account.account'].search([], limit=30)
        for company in companies:
            for account in accounts:
                account = account.with_company(company)
                code = account.code or ''
                expected = next((category.code for category in categories
                                 if any(code.startswith(prefix.strip()) for prefix in (category.account_code_prefixes or '').split(',') if prefix.strip())), None)
                if expected is None:
                    expected = next((category.code for category in categories
                                     if account.account_type in [value.strip() for value in (category.account_type_fallback or '').split(',') if value.strip()]), None)
                if expected is None:
                    expected = 'other_opex' if (account.account_type or '').startswith('expense') else False
                self.assertEqual(service._category(account, categories), expected)
                self.assertEqual(service._category(account, categories), expected)

    def test_unpaid_bills_batch_matches_individual_calls(self):
        service = self.env['baseer.dashboard2.service']
        company = self.env.company
        ids = [company.id]
        accounts = self.env['account.account']
        expense = accounts.create({'code': 'BD2BEXP', 'name': 'Expense', 'account_type': 'expense', 'company_ids': [(6, 0, ids)]})
        payable = accounts.create({'code': 'BD2BPAY', 'name': 'Payable', 'account_type': 'liability_payable', 'reconcile': True, 'company_ids': [(6, 0, ids)]})
        partner = self.env['res.partner'].create({'name': 'Batch supplier', 'property_account_payable_id': payable.id})
        journal = self.env['account.journal'].create({'name': 'Batch purchases', 'code': 'B2PUR', 'type': 'purchase', 'company_id': company.id})
        bill = self.env['account.move'].create({'move_type': 'in_invoice', 'journal_id': journal.id, 'partner_id': partner.id, 'invoice_date': '2026-09-03',
            'invoice_line_ids': [(0, 0, {'name': 'Purchase', 'account_id': expense.id, 'quantity': 1, 'price_unit': 100})]})
        bill.action_post()
        journal = self.env['account.journal'].create({'name': 'Batch settlement', 'code': 'B2SET', 'type': 'general', 'company_id': company.id})
        payment = self.env['account.move'].create({'journal_id': journal.id, 'date': '2026-10-10', 'line_ids': [
            (0, 0, {'name': 'Payable', 'account_id': payable.id, 'partner_id': partner.id, 'debit': 100, 'credit': 0}),
            (0, 0, {'name': 'Offset', 'account_id': expense.id, 'debit': 0, 'credit': 100})]})
        payment.action_post()
        (bill.line_ids + payment.line_ids).filtered(lambda line: line.account_id == payable).reconcile()
        ends = [date(2026, 8, 31), date(2026, 9, 30), date(2026, 10, 31)]
        batch = service._unpaid_bills_batch(ids, ends)
        self.assertEqual([batch[end]['value'] for end in ends], [0, 100, 0])
        for end in ends:
            self.assertEqual(batch[end], service._unpaid_bills(ids, end))

    def test_sales_days_uses_company_ids_in_keys(self):
        company = self.env.company
        method = self.env['pos.payment.method'].create({'name': 'cash', 'company_id': company.id})
        journal = self.env['account.journal'].create({'name': 'Sales IDs', 'code': 'D2IDS', 'type': 'sale', 'company_id': company.id})
        config = self.env['pos.config'].create({'name': 'Sales IDs', 'company_id': company.id, 'journal_id': journal.id, 'payment_method_ids': [(6, 0, [method.id])]})
        session = self.env['pos.session'].create({'config_id': config.id})
        self.env['pos.order'].create({'company_id': company.id, 'session_id': session.id, 'date_order': '2026-10-15 10:00:00', 'state': 'paid', 'amount_tax': 0, 'amount_total': 115, 'amount_paid': 115, 'amount_return': 0})
        days, channels, unreceived, hours = self.env['baseer.dashboard2.service']._sales_days([company.id], date(2026, 10, 15), date(2026, 10, 15))
        day = days[(company.id, date(2026, 10, 15))]
        self.assertIsInstance(next(iter(days))[0], int)
        self.assertEqual(day['customers'], 1)
        self.assertEqual(day['pos_gross'], 115)
        self.assertIsInstance(channels, list)
        self.assertIn('available', unreceived)
        self.assertEqual(hours[(3, 13)]['gross'], 115)

    def test_reset_move_ranges_match_individual_searches(self):
        company = self.env.company
        ids = [company.id]
        accounts = self.env['account.account']
        reset = accounts.create({'code': '999999', 'name': 'Reset', 'account_type': 'expense', 'company_ids': [(6, 0, ids)]})
        offset = accounts.create({'code': 'BD2RST', 'name': 'Offset', 'account_type': 'income', 'company_ids': [(6, 0, ids)]})
        journal = self.env['account.journal'].create({'name': 'Reset ranges', 'code': 'B2RST', 'type': 'general', 'company_id': company.id})
        for day in ('2026-09-15', '2026-10-15', '2026-11-15'):
            move = self.env['account.move'].create({'journal_id': journal.id, 'date': day, 'line_ids': [
                (0, 0, {'name': 'Reset', 'account_id': reset.id, 'debit': 10, 'credit': 0}),
                (0, 0, {'name': 'Offset', 'account_id': offset.id, 'debit': 0, 'credit': 10})]})
            move.action_post()
        memo = self.env['baseer.dashboard2.service'].with_context(_bd2_request_cache={})
        lines = self.env['account.move.line'].with_company(company).with_context(allowed_company_ids=ids)
        for start, end in ((None, date(2026, 9, 30)), (date(2026, 10, 1), date(2026, 10, 31)),
                           (date(2026, 9, 1), date(2026, 11, 30))):
            domain = [('company_id', '=', company.id), ('parent_state', '=', 'posted'),
                      ('date', '<=', end), ('account_id.code', '=', '999999')]
            if start:
                domain.append(('date', '>=', start))
            self.assertEqual(set(memo._reset_move_ids(ids, end, start)), set(lines.search(domain).mapped('move_id').ids))

    def test_raw_rows_respects_record_rules_and_pending_writes(self):
        from ..models.service import raw_rows

        allowed, hidden = self.env['res.partner'].create([
            {'name': 'Visible raw row'}, {'name': 'Hidden raw row'},
        ])
        user = self.env['res.users'].create({
            'name': 'Raw row reader', 'login': 'bd2_raw_reader',
            'company_id': self.env.company.id,
            'company_ids': [(6, 0, [self.env.company.id])],
            'group_ids': [(6, 0, [self.env.ref('base.group_user').id])],
        })
        self.env['ir.rule'].create({
            'name': 'Hide one raw row', 'model_id': self.env['ir.model']._get_id('res.partner'),
            'domain_force': repr([('id', '!=', hidden.id)]),
        })
        allowed.name = 'Updated raw row'
        model = self.env['res.partner'].with_user(user)
        rows = raw_rows(model, [('id', 'in', [allowed.id, hidden.id])], ['name'])
        self.assertEqual(rows, [{'id': allowed.id, 'name': 'Updated raw row'}])
