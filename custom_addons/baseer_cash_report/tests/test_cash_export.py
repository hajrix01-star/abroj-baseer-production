from decimal import Decimal
from io import BytesIO

from openpyxl import load_workbook

from odoo.tests import TransactionCase, tagged
from odoo.addons.baseer_reports_menu.report_document import render_xlsx, validate_document


@tagged('post_install', '-at_install')
class TestCashReportExport(TransactionCase):
    def test_cash_export_keeps_exact_cells_and_portrait_panels(self):
        viewer = self.env['baseer.cash.report.viewer'].with_context(lang='en_US')
        months = [f'2045-0{month}' for month in range(1, 7)]
        columns = [{'expression_label': 'name', 'name': 'Description', 'figure_type': 'string'}]
        columns += [{'expression_label': f'month_2045_0{month}', 'name': label, 'figure_type': 'monetary'}
                    for month, label in enumerate(months, 1)]
        columns.extend([
            {'expression_label': 'amount', 'name': 'Total', 'figure_type': 'monetary'},
            {'expression_label': 'receipt_share', 'name': 'Share', 'figure_type': 'baseer_percentage'},
        ])
        payload = {'columns': columns, 'lines': [
            {'id': 'payments', 'name': 'Actual payments', 'level': 0, 'unfoldable': True},
            {'id': 'baseer-total-opening_cash_balance', 'name': 'Opening', 'parent_id': 'baseer-reconciliation'},
            {'id': 'baseer-total-balance_check', 'name': 'Difference', 'parent_id': 'baseer-reconciliation'},
            {'id': 'baseer-note-0', 'name': 'Original system note', 'meta': {'baseer_role': 'note'}},
        ], 'meta': {'baseer_months': months, 'baseer_include_tax': True, 'exact_sales_collections': '150.00',
                    'exact_rows': {
                        'payments': {'month_2045_01': '-11.25', 'month_2045_02': '0.00',
                                     'amount': '-11.25', 'receipt_share': '7.50'},
                        'baseer-total-opening_cash_balance': {'month_2045_01': '100.00', 'amount': None},
                        'baseer-total-balance_check': {'month_2045_01': '0.00'},
                    }}}

        xlsx = validate_document(viewer._cash_export_document(payload, self.env.company, 'xlsx'))
        self.assertEqual(xlsx['rows'][0]['cells']['receipt_share'], Decimal('0.075'))
        self.assertIn('Original system note', xlsx['notes'])
        sheet = load_workbook(BytesIO(render_xlsx(xlsx)), data_only=True).active
        payments = next(row for row in sheet.values if row[0] == 'Actual payments')
        opening = next(row for row in sheet.values if row[0] == 'Opening')
        self.assertEqual((payments[1], payments[2], payments[-1]), (-11.25, 0, 0.075))
        self.assertIsNone(opening[-2])

        pdf = viewer._cash_export_document(payload, self.env.company, 'pdf')
        panels = viewer._cash_pdf_panels(pdf)
        self.assertEqual([len(panel['columns']) for panel in panels], [6, 4])
        self.assertEqual([row['cells']['name'] for row in pdf['rows']], ['Actual payments'])
        for panel in panels:
            validate_document(panel)

        payload['meta']['exact_rows']['baseer-total-balance_check']['month_2045_01'] = '0.01'
        pdf = viewer._cash_export_document(payload, self.env.company, 'pdf')
        self.assertEqual([row['cells']['name'] for row in pdf['rows']], ['Actual payments', 'Difference'])
