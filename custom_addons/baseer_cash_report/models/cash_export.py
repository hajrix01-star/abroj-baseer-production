"""Project the engine's exact result into the shared Baseer export document."""

from decimal import Decimal

from odoo import _, api, models
from odoo.exceptions import ValidationError
from odoo.addons.baseer_reports_menu.report_document import MAX_OUTPUT_BYTES, render_xlsx

from .cash_report import _measure_operation


class CashReportExport(models.AbstractModel):
    _inherit = 'baseer.cash.report.viewer'

    @api.model
    def _export_cash_report(self, filters, file_format):
        with _measure_operation('export'):
            if file_format not in ('xlsx', 'pdf'):
                raise ValidationError(_('Choose Excel or PDF.'))
            payload, company = self._get_payload(filters)
            document = self._cash_export_document(payload, company, file_format)
            if file_format == 'xlsx':
                data = render_xlsx(document)
                content_type = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
            else:
                data = self.env['baseer.report.export']._render_pdf_documents(
                    self._cash_pdf_panels(document),
                )
                content_type = 'application/pdf'
            if len(data) > MAX_OUTPUT_BYTES:
                raise ValidationError(_('The export is too large. Select fewer months.'))
            return data, content_type, f'cash-movement.{file_format}'

    @api.model
    def _cash_export_document(self, payload, company, file_format):
        meta = payload['meta']
        numeric = meta['exact_rows']
        labels = [
            {'key': definition['expression_label'], 'label': definition['name'],
             'type': {'string': 'text', 'monetary': 'money', 'baseer_percentage': 'percent'}[definition['figure_type']]}
            for definition in payload['columns']
        ]
        label_key = labels[0]['key']
        notes, rows = [], []
        for line in payload['lines']:
            role = line.get('meta', {}).get('baseer_role')
            if role == 'note':
                if file_format == 'xlsx':
                    notes.append(line['name'])
                continue
            exact = numeric.get(line['id'], {})
            if file_format == 'pdf' and (line['id'] == 'baseer-reconciliation'
                                        or line.get('parent_id') == 'baseer-reconciliation'):
                if line['id'] != 'baseer-total-balance_check' or not any(
                    value is not None and Decimal(value) != 0 for value in exact.values()
                ):
                    continue
            cells = {label_key: line['name']}
            for column in labels[1:]:
                value = exact.get(column['key'])
                if value is not None:
                    decimal = Decimal(value)
                    cells[column['key']] = decimal.scaleb(-2) if column['type'] == 'percent' else decimal
            kind = 'section' if line.get('unfoldable') else 'total' if role in ('net', 'detail') else 'detail'
            rows.append({'kind': kind, 'indent': min(line.get('level', 0), 3), 'cells': cells})
        return {
            'title': _('Cash Movement by Category'),
            'company': company.display_name,
            'currency': company.currency_id.name,
            'lang': 'ar' if (self.env.lang or '').startswith('ar') else 'en',
            'decimals': company.currency_id.decimal_places,
            'metadata': [
                (_('Selected months'), ', '.join(meta['baseer_months'])),
                (_('VAT'), _('Included') if meta['baseer_include_tax'] else _('Excluded where evidenced')),
                (_('Evidenced sales collections'), f'{Decimal(meta["exact_sales_collections"]):,.2f}'),
            ],
            'columns': labels, 'rows': rows, 'notes': notes,
        }

    @api.model
    def _cash_pdf_panels(self, document):
        labels = document['columns']
        panels = []
        for start in range(1, len(labels), 5):
            panel_labels = [labels[0], *labels[start:start + 5]]
            keys = {column['key'] for column in panel_labels}
            rows = [dict(row, cells={name: value for name, value in row['cells'].items() if name in keys})
                    for row in document['rows']]
            panels.append(dict(document, columns=panel_labels, rows=rows))
        return panels
