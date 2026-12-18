from lxml import etree
from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class KpiListsCase(TransactionCase):
    def test_views_and_actions(self):
        project = self.env['project.project'].create({'name': 'KPI views'})
        cases = [
            ('custody', 'account.move.line', 'custody_move_list', ['debit', 'credit', 'balance']),
            ('budget', 'abroj.project.budget.line', 'budget_kpi_list', ['budget', 'advance_paid', 'total_spent', 'remaining_budget']),
            ('voucher', 'abroj.contracting.voucher', 'voucher_kpi_list', ['amount']),
            ('invoice', 'abroj.contracting.invoice', 'invoice_kpi_list', ['amount']),
            ('cost', 'abroj.contracting.cost', 'cost_kpi_list', ['amount']),
            ('subcontractor', 'abroj.contracting.subcontractor', 'subcontractor_kpi_list', ['materials_total', 'agreed_amount', 'paid', 'remaining']),
        ]
        for key, model, view_name, fields in cases:
            view = self.env.ref('abroj_project_dashboard.' + view_name)
            arch = etree.fromstring(self.env[model].get_view(view_id=view.id, view_type='list')['arch'].encode())
            self.assertEqual(arch.get('js_class'), 'abroj_kpi_list')
            for field in fields:
                self.assertEqual(arch.xpath('./field[@name=$name]/@sum', name=field), ['الإجمالي'])
            action = getattr(project, 'action_open_abroj_' + key + '_tab')()
            self.assertEqual(action['views'], [(view.id, 'list'), (False, 'form')])
        for model, view_name, fields in [
            ('abroj.contracting.voucher', 'voucher_list', ['amount']),
            ('abroj.contracting.invoice', 'invoice_list', ['amount']),
            ('abroj.contracting.cost', 'cost_list', ['amount']),
            ('abroj.contracting.subcontractor', 'subcontractor_list', ['materials_total', 'agreed_amount', 'paid', 'remaining']),
        ]:
            view = self.env.ref('abroj_contracting.' + view_name)
            listing = etree.fromstring(self.env[model].get_view(view_id=view.id, view_type='list')['arch'].encode())
            for field in fields:
                self.assertEqual(listing.xpath('./field[@name=$name]/@sum', name=field), ['الإجمالي'])
            self.assertNotEqual(listing.get('js_class'), 'abroj_kpi_list')
        form = self.env['project.project'].get_view(view_id=self.env.ref('abroj_contracting.project_form').id, view_type='form')
        arch = etree.fromstring(form['arch'].encode())
        for field in ('voucher_ids', 'invoice_ids', 'cost_ids'):
            self.assertEqual(arch.xpath('//field[@name=$name]/list/field[@name="amount"]/@sum', name=field), ['الإجمالي'])
        for field in ('budget', 'advance_paid', 'total_spent', 'remaining_budget'):
            self.assertTrue(arch.xpath('//field[@name="abroj_budget_line_ids"]/list/field[@name=$name][@sum="الإجمالي"]', name=field))
        self.assertFalse(arch.xpath('//field/list[@js_class="abroj_kpi_list"]'))
        self.assertFalse(arch.xpath('//field[@name="over_budget"]/@sum'))
        for field in ('debit', 'credit'):
            self.assertTrue(arch.xpath('//field[@name="abroj_custody_move_line_ids"]/list/field[@name=$name][@sum="الإجمالي"]', name=field))

    def test_budget_summary_domain(self):
        project = self.env['project.project'].create({'name': 'KPI budgets'})
        lines = self.env['abroj.project.budget.line'].create([
            {'name': 'First', 'project_id': project.id, 'budget': 100, 'manual_actual': 25},
            {'name': 'Second', 'project_id': project.id, 'budget': 200, 'manual_actual': 50},
        ])
        summary = lines.abroj_kpi_summary([('id', 'in', lines.ids)])
        self.assertEqual(summary, {'count': 2, 'budget': 300, 'total_spent': 75, 'remaining_budget': 225})
        self.assertEqual(lines.abroj_kpi_summary([('id', '=', lines[0].id)]),
                         {'count': 1, 'budget': 100, 'total_spent': 25, 'remaining_budget': 75})
        self.assertEqual(lines.abroj_kpi_summary([('id', '=', 0)]),
                         {'count': 0, 'budget': 0, 'total_spent': 0, 'remaining_budget': 0})
