"""QWeb values for the generic report PDF."""

from odoo import _, models
from odoo.exceptions import ValidationError


_PDF_COLUMNS_PER_PANEL = 6


class BaseerReportEnginePdf(models.AbstractModel):
    _name = 'report.baseer_report_engine.report_pdf'
    _description = 'Baseer Report Engine PDF'

    def _get_report_values(self, docids, data=None):
        if not isinstance(data, dict) or not data.get('report_code'):
            raise ValidationError(_('Select a report to print.'))
        payload = self.env['baseer.report.engine']._export_payload(data['report_code'], data.get('options') or {})
        return {
            'doc_ids': docids,
            'doc_model': 'baseer.report.definition',
            'docs': self.env['baseer.report.definition'].browse(docids),
            'payload': payload,
            'pdf_tables': self._pdf_tables(payload),
            'arabic': (self.env.lang or '').startswith('ar'),
            'company': self.env.company,
        }

    @staticmethod
    def _pdf_tables(payload):
        """Put wide comparisons on successive portrait pages without splitting period groups."""
        columns = payload['columns']
        kind = payload['report'].get('report_kind', 'statement')
        if len(columns) <= _PDF_COLUMNS_PER_PANEL or kind not in ('statement', 'account_grid', 'cash_flow'):
            return [payload]

        groups = payload.get('column_groups')
        spans = [group['colspan'] for group in groups] if groups else [1] * len(columns)
        if not groups and columns[-1]['kind'] == 'variation_percent':
            spans[-2:] = [2]
        ranges = []
        start = end = group_start = 0
        for index, span in enumerate(spans):
            if end > start and end + span - start > _PDF_COLUMNS_PER_PANEL:
                ranges.append((start, end, group_start, index))
                start, group_start = end, index
            end += span
        ranges.append((start, end, group_start, len(spans)))

        tables = []
        for start, end, first_group, last_group in ranges:
            segment = slice(start, end)
            lines = []
            for line in payload['lines']:
                row = dict(line, amounts=line['amounts'][segment])
                if line.get('accounts'):
                    row['accounts'] = [dict(account, amounts=account['amounts'][segment])
                                       for account in line['accounts']]
                lines.append(row)
            table = dict(payload, columns=columns[segment], lines=lines)
            if groups:
                table['column_groups'] = groups[first_group:last_group]
            tables.append(table)
        return tables
