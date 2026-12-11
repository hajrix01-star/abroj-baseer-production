import base64
import hashlib
import io
from collections import defaultdict
from datetime import timedelta
from decimal import Decimal
from subprocess import SubprocessError
from uuid import UUID, uuid4

from PIL import Image, ImageOps

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError

from odoo.addons.baseer_pos_print_bridge.models.kitchen_document import _normalize_kitchen_jpeg_density

from .receipt_photo import _check_entry_key
from .report import MAX_RECONCILIATION_INPUTS, _decimal, _validate_money, _validated_weight


A4_SHARE_SIZE = (1050, 1485)
# Keep the intermediate raster within the shared printer renderer's 1000px limit.
A4_SHARE_RENDER_WIDTH = 945
DRAFT_ITEM_FIELDS = frozenset({
    'type', 'item_id', 'supplier_id', 'employee_id', 'amount', 'weight_kg',
    'invoice_reference', 'note',
})


def _amount_text(value):
    return f'{Decimal(str(value or 0)):,.2f}'


def _signed_amount_text(value):
    return ('+' if value > 0 else '') + _amount_text(value)


class EndDayPrint(models.Model):
    _inherit = 'baseer.end.day.report'

    def _assert_print_access(self):
        self.ensure_one()
        self.check_access('read')
        if self.company_id != self.env.company:
            raise AccessError(_('Open this report in its active company.'))
        if self.state != 'confirmed':
            raise UserError(_('Confirm the end-of-day report before printing or sharing.'))

    def _end_day_printer(self):
        self.ensure_one()
        self._assert_print_access()
        sessions = self._check_source_selection('pos.session', set(self.session_ids.ids))
        return self._end_day_session_printer(sessions)

    @api.model
    def _end_day_session_printer(self, sessions):
        if not sessions:
            raise UserError(_('Choose sessions from the active company before printing.'))
        company = self.env.company
        configs = sessions.config_id.filtered(lambda config: config.company_id == company)
        printers = configs.baseer_receipt_printer_id.filtered(
            lambda printer: printer.active and printer.paper_width == '80'
            and printer._allows_company(company)
        )
        if len(printers) != 1:
            raise UserError(_('Configure one shared 80 mm receipt printer for the selected sessions.'))
        agent = printers.agent_id
        if (not agent.active or agent.state != 'online' or not agent.last_seen_at
                or agent.last_seen_at < fields.Datetime.now() - timedelta(seconds=30)):
            raise UserError(_('The Windows print agent is offline in this environment. Reconnect it before printing.'))
        if not self.env['baseer.print.job']._agent_supports_native_receipts(agent):
            raise UserError(_('The configured print agent does not support thermal images.'))
        return printers

    def _end_day_print_values(self, line=None):
        self._assert_print_access()
        data = {
            'id': self.id,
            'title_ar': 'تقرير نهاية اليوم',
            'title_en': 'End-of-Day Report',
            'company': self.company_id.name,
            'date': str(self.business_date),
            'sessions': self.session_labels,
            'currency': self.currency_id.name,
            'prepared_by': self.prepared_by_id.name,
            'note': self.note,
        }
        if line:
            line.check_access('read')
            if line.report_id != self:
                raise AccessError(_('The line does not belong to this report.'))
            data.update(self._end_day_purchase_invoice(line, issue_date=self.business_date))
            return data
        skewer_deposit = self.skewer_deposit if self.show_skewer_deposit else 0
        data.update({
            'payments': [(line.payment_method_label, _amount_text(line.amount))
                         for line in self.payment_line_ids],
            'terminals': [(line.name, _amount_text(line.amount)) for line in self.terminal_ids],
            'has_payment_reconciliation': bool(self.card_method_ids or self.terminal_ids),
            'cash_lines': [self._end_day_print_line(line) for line in self.cash_line_ids],
            'custody_lines': [self._end_day_print_line(line) for line in self.custody_line_ids],
            'sales_total': _amount_text(self.sales_total),
            'show_skewer_deposit': self.show_skewer_deposit,
            'skewer_deposit': _amount_text(skewer_deposit) if skewer_deposit else False,
            'card_total': _amount_text(self.card_total),
            'terminal_total': _amount_text(self.terminal_total),
            'card_difference': _amount_text(self.card_difference),
            'cash_total': _amount_text(self.cash_total),
            'cash_purchases_total': _amount_text(
                Decimal(str(self.purchases_total)) - Decimal(str(self.custody_total))
            ),
            'custody_total': _amount_text(self.custody_total),
            'deposit': _amount_text(self.deposit_amount),
            'custody_month_deposits': _amount_text(self.custody_month_deposits),
            'custody_month_expenses': _amount_text(self.custody_month_expenses),
            'custody_remaining': _amount_text(self.custody_remaining),
            'purchases_total': _amount_text(self.purchases_total),
            'purchases_month_total': _amount_text(self.purchases_month_total),
            'sales_month_total': _amount_text(self.sales_month_total),
            'purchases_ratio': _amount_text(self.purchases_ratio) + '%' if self.has_purchases_ratio else '—',
            'purchases_month_ratio': _amount_text(self.purchases_month_ratio) + '%'
            if self.has_purchases_month_ratio else '—',
        })
        if self.terminal_ids.method_choice_id:
            data.update(self._end_day_linked_card_print_values())
        else:
            data['payment_reconciliation'] = [
                {'name': name, 'recorded': amount, 'settled': None, 'difference': None, 'devices': []}
                for name, amount in data['payments']
            ]
        return data

    def _end_day_linked_card_print_values(self):
        devices_by_method = defaultdict(list)
        for terminal in self.terminal_ids:
            devices_by_method[terminal.method_choice_id.id].append((terminal.name, _amount_text(terminal.amount)))
        methods = []
        for method in self.get_saved_reconciliation()['methods']:
            settled = method['settled']
            devices = devices_by_method[method['id']]
            methods.append({
                'name': method['name'],
                'recorded': _amount_text(method['recorded']),
                'settled': _amount_text(settled) if settled is not None else None,
                'difference': _signed_amount_text(method['difference']) if settled is not None else None,
                'devices': devices if method['accepts_devices'] or len(devices) > 1 else [],
            })
        return {
            'payment_reconciliation': methods,
            'card_methods': [method for method in methods if method['settled'] is not None],
            'unassigned_terminals': devices_by_method[False],
            'linked_card_difference': _signed_amount_text(self.card_difference),
        }

    def _end_day_print_line(self, line):
        item = line.item_id
        return {
            'name': item.name,
            'english_name': item.english_name,
            'counterparty': line.employee_id.name if item.is_advance else line.supplier_id.name,
            'advance': item.is_advance,
            'reference': line.invoice_reference,
            'note': line.note,
            'amount': _amount_text(line.amount),
            'weight_kg': _amount_text(line.weight_kg) if line.weight_kg else False,
        }

    def _end_day_purchase_invoice(self, line, *, issue_date, saved_line=None, entry_key=None):
        source = saved_line or line
        company = self.env.company
        reservations = self.env['baseer.end.day.invoice.number']
        if source.id:
            reservation = reservations._for_expense(company, source._invoice_origin_key())
        else:
            reservation = reservations._reserve_for_expense(company, entry_key, issue_date)
        if reservation:
            number = f'{reservation.number:05d}'
            issue_date = reservation.issue_date
        elif source.client_entry_key:
            identifier = UUID(source.client_entry_key)
            token = base64.b32encode(identifier.bytes).decode('ascii').rstrip('=')
            token = '-'.join(token[index:index + 7] for index in range(0, len(token), 7))
            number = f'P{company.id}-{token}'
        else:
            # Existing lines created without a browser entry key still have a stable number.
            number = f'P{company.id}-L{source.id:06d}'
        return {
            'title_ar': 'فاتورة',
            'title_en': 'Invoice',
            'invoice_number': number,
            'date': str(issue_date),
            'line': self._end_day_print_line(line),
            'custody': line.type == 'custody',
        }

    def action_print_a4(self):
        self._assert_print_access()
        return self.env.ref('baseer_end_of_day.action_end_of_day_a4').report_action(self)

    def action_print_thermal(self):
        return self._queue_end_day_thermal()

    @api.model
    def action_print_draft_item(
        self, business_date, session_ids, values, request_key, report_id=False, line_id=False, entry_key=False,
        preview=False, image=None,
    ):
        self.check_access('create' if report_id is False else 'write')
        _check_entry_key(request_key)
        if entry_key is not False:
            _check_entry_key(entry_key)
        if not business_date or not session_ids:
            raise UserError(_('Choose the business date and a POS session before printing the item.'))
        if (not isinstance(session_ids, list) or len(session_ids) > MAX_RECONCILIATION_INPUTS
                or any(type(session_id) is not int or session_id < 1 for session_id in session_ids)):
            raise ValidationError(_('Select valid POS sessions.'))
        if (not isinstance(values, dict) or set(values) - DRAFT_ITEM_FIELDS
                or values.get('type') not in ('cash', 'custody')
                or type(values.get('item_id')) is not int or values['item_id'] < 1):
            raise ValidationError(_('Select a valid expense item before printing.'))
        try:
            date = fields.Date.to_date(business_date)
        except (TypeError, ValueError) as error:
            raise ValidationError(_('Select a valid business date.')) from error
        if not date:
            raise ValidationError(_('Select a valid business date.'))
        _validate_money(values.get('amount'), self.env._, positive=True)
        weight = _validated_weight(values.get('weight_kg'), self.env._)
        if (_decimal(values['amount']) >= 1_000_000_000
                or any(not isinstance(values.get(name, ''), str) or len(values.get(name, '')) > 512
                       for name in ('invoice_reference', 'note'))):
            raise ValidationError(_('Enter a valid amount and shorter details before printing.'))

        company = self.env.company
        context = {'allowed_company_ids': [company.id]}
        reports = self.with_context(context)
        report = reports.browse()
        original = reports.env['baseer.end.day.line'].browse()
        if report_id is not False:
            report = reports._browse_reconciliation_report(report_id, 'write')
            report._lock_for_edit()
        if line_id is not False:
            if type(line_id) is not int or not report:
                raise AccessError(_('The line does not belong to this report.'))
            original = original.browse(line_id).exists()
            original.check_access('read')
            if not original or original.report_id != report or original.type != values['type']:
                raise AccessError(_('The line does not belong to this report.'))
        sessions = reports._check_session_selection(set(session_ids), date, report)

        item = reports.env['baseer.end.day.item'].browse(values['item_id']).exists()
        item.check_access('read')
        if not item or not item.active or item.company_id != company:
            raise AccessError(_('Select an item belonging to the active company.'))
        for field, model in (('supplier_id', 'res.partner'), ('employee_id', 'hr.employee.public')):
            record_id = values.get(field, False)
            if record_id is not False:
                if type(record_id) is not int or record_id < 1:
                    raise ValidationError(_('Select a valid supplier or employee.'))
                record = reports.env[model].browse(record_id).exists()
                if not record:
                    raise AccessError(_('Select a supplier or employee available to the active company.'))
                record.check_access('read')
        line_model = reports.env['baseer.end.day.line']
        origin_key = entry_key or request_key
        if not original:
            line_model.check_access('create')
            if line_model.sudo().search_count([
                ('company_id', '=', company.id), ('client_entry_key', '=', origin_key),
            ], limit=1):
                raise UserError(_('This expense is already saved. Open the saved expense to print its invoice.'))
        if weight and (original.item_id != item or _decimal(original.weight_kg) != weight):
            line_model._check_tracked_weight(item)
        line = line_model.new(dict(values, report_id=report or reports.new({'company_id': company.id})))
        line._check_party()

        if preview or image is None:
            document = {
                'company': company.name, 'currency': company.currency_id.name,
                'sessions': ', '.join(sessions.sorted('id').mapped('name')),
                'prepared_by': self.env.user.name,
                **reports._end_day_purchase_invoice(line, issue_date=date, saved_line=original, entry_key=origin_key),
            }
            if preview:
                return reports._end_day_invoice_html(document)

        jobs = reports.env['baseer.print.job']
        key = jobs._canonical_key('end_of_day_unsaved_item', company.id, self.env.uid, request_key)
        job = jobs.sudo().search([('idempotency_key', '=', key)], limit=1)
        if not job:
            printer = reports._end_day_session_printer(sessions)
            if image is None:
                raw, width, height, _digest = reports._end_day_image(document, single_line=True)
                raw = _normalize_kitchen_jpeg_density(raw)
                digest = hashlib.sha256(raw).hexdigest()
            else:
                if not original and not reports.env['baseer.end.day.invoice.number']._for_expense(company, origin_key):
                    raise UserError(_('Prepare the purchase invoice before sending it to the printer.'))
                raw, width, height, digest = reports._read_end_day_invoice_image(image)
            job = reports._create_end_day_print_job(
                jobs, printer, raw, width, height, digest, key,
                'end_of_day_item', report.id or False, original.id or False,
            )
        return self._end_day_print_notification(job)

    def action_share_a4(self):
        self._assert_print_access()
        return {'type': 'ir.actions.client', 'tag': 'baseer_end_of_day.share_a4',
                'name': _('Share A4 image'), 'target': 'new', 'params': {'report_id': self.id}}

    def get_a4_share_image(self):
        """Prepare a local file; the user selects the recipient in the share sheet."""
        values = self._end_day_print_values()
        raw, _width, _height, _digest = self._end_day_image(values, a4_image=True)
        with Image.open(io.BytesIO(raw)) as source, io.BytesIO() as output:
            # 127 DPI is five pixels per millimetre on an A4 portrait page.
            with ImageOps.pad(source, A4_SHARE_SIZE, color='white', centering=(.5, 0)) as page:
                page.save(output, 'JPEG', quality=94, optimize=True, dpi=(127, 127))
            image = base64.b64encode(output.getvalue()).decode()
        return {
            'image': image,
            'filename': f'end-of-day-{self.business_date.isoformat()}.jpg',
        }

    def get_thermal_preview_image(self):
        """Render the receipt format without selecting a printer or creating a job."""
        values = self._end_day_print_values()
        raw, _width, _height, _digest = self._end_day_image(values)
        return {
            'image': base64.b64encode(raw).decode(),
            'filename': f'end-of-day-thermal-{self.business_date.isoformat()}.jpg',
        }

    def _end_day_image(self, values, single_line=False, a4_image=False):
        template = 'end_of_day_share_image' if a4_image else 'end_of_day_thermal'
        html = str(self.env['ir.qweb']._render(f'baseer_end_of_day.{template}', {
            'document': values, 'single_line': single_line,
        }))
        try:
            return self.env['baseer.print.job']._render_thermal_jpeg(html, A4_SHARE_RENDER_WIDTH if a4_image else 576)
        except (OSError, SubprocessError, ValidationError) as error:
            raise UserError(_('The report image could not be prepared. Check the report length and try again.')) from error

    def _end_day_invoice_html(self, document):
        return str(self.env['ir.qweb']._render('baseer_end_of_day.end_of_day_browser_invoice', {
            'document': document,
        }))

    def _read_end_day_invoice_image(self, image):
        result = self.env['baseer.print.job']._validated_native_receipt_image(image)
        if result[1] != 576:
            raise ValidationError(_('The invoice image must use the 80 mm receipt width.'))
        return result

    def _queue_end_day_thermal(self, line=None, image=None):
        values = self._end_day_print_values(line)
        printer = self._end_day_printer()
        jobs = self.env['baseer.print.job'].with_context({'allowed_company_ids': [self.company_id.id]})
        if image is None:
            raw, width, height, _digest = self._end_day_image(values, single_line=bool(line))
            raw = _normalize_kitchen_jpeg_density(raw)
            digest = hashlib.sha256(raw).hexdigest()
        else:
            raw, width, height, digest = self._read_end_day_invoice_image(image)
        variant = 'end_of_day_item' if line else 'end_of_day'
        # Record-level locking serializes repeat clicks without taking a POS lock.
        self.env.cr.execute('SELECT id FROM baseer_end_day_report WHERE id = %s FOR UPDATE', [self.id])
        if not self.env.cr.fetchone():
            raise UserError(_('This report is no longer available.'))
        recent_jobs = jobs.sudo().search([
            ('ticket_type', '=', 'end_of_day'), ('company_id', '=', self.company_id.id),
            ('receipt_image_sha256', '=', digest), ('state', 'in', ['pending', 'leased']),
        ], order='id desc')
        line_id = line.id if line else False
        job = recent_jobs.filtered(lambda entry: entry.payload.get('end_day_report_id') == self.id
                                    and entry.payload.get('end_day_line_id') == line_id)[:1]
        if not job:
            key = jobs._canonical_key(variant, self.id, line_id, str(uuid4()))
            job = self._create_end_day_print_job(jobs, printer, raw, width, height, digest,
                                                 key, variant, self.id, line_id)
        return self._end_day_print_notification(job)

    def _create_end_day_print_job(self, jobs, printer, raw, width, height, digest, key, variant, report_id, line_id):
        return jobs._create_once({
            'company_id': jobs.env.company.id,
            'agent_id': printer.agent_id.id,
            'printer_id': printer.id,
            'ticket_type': 'end_of_day',
            'payload': {
                'schema': 4,
                'document_kind': variant,
                'printer': {'machine_identifier': printer.machine_identifier, 'paper_width': '80', 'copies': 1},
                'receipt_image': {'sha256': digest, 'width': width, 'height': height, 'format': 'jpeg'},
                'end_day_report_id': report_id,
                'end_day_line_id': line_id,
                'requested_by': self.env.uid,
            },
            'receipt_image': base64.b64encode(raw),
            'receipt_image_sha256': digest,
            'idempotency_key': key,
        })

    def _end_day_print_notification(self, job):
        return {
            'type': 'ir.actions.client', 'tag': 'display_notification',
            'params': {'type': 'info', 'title': _('Thermal print queued'),
                       'message': _('Print job %(job)s was submitted to the Windows print queue.', job=job.name)},
        }


class EndDayLinePrint(models.Model):
    _inherit = 'baseer.end.day.line'

    def action_print_thermal(self):
        self.ensure_one()
        self.report_id._end_day_print_values(self)
        return {
            'type': 'ir.actions.client',
            'tag': 'baseer_end_of_day.print_invoice',
            'params': {'line_id': self.id},
        }

    def get_invoice_print_html(self):
        self.ensure_one()
        report = self.report_id
        return report._end_day_invoice_html(report._end_day_print_values(self))

    def enqueue_invoice_image(self, image):
        self.ensure_one()
        return self.report_id._queue_end_day_thermal(self, image=image)


class EndDayA4(models.AbstractModel):
    _name = 'report.baseer_end_of_day.end_of_day_a4'
    _description = 'End-of-day A4 report values'

    def _get_report_values(self, docids, data=None):
        reports = self.env['baseer.end.day.report'].browse(docids).exists()
        reports.check_access('read')
        return {'documents': [report._end_day_print_values() for report in reports]}
