import base64
import binascii
import hashlib
import io
from uuid import UUID

from PIL import Image, ImageOps

from odoo import Command, _, api, fields, models
from odoo.exceptions import AccessError, ValidationError


MAX_PHOTOS = 3
MAX_SOURCE_BYTES = 8 * 1024 * 1024
MAX_OUTPUT_BYTES = 2 * 1024 * 1024
MAX_PIXELS = 24_000_000
MAX_EDGE = 2200
PHOTO_FORMATS = ('JPEG', 'PNG', 'WEBP')


def _receipt_image(value):
    if not isinstance(value, str) or len(value) > 4 * ((MAX_SOURCE_BYTES + 2) // 3):
        raise ValidationError(_('Each receipt image must be 8 MB or smaller.'))
    try:
        raw = base64.b64decode(value, validate=True)
        if len(raw) > MAX_SOURCE_BYTES:
            raise ValidationError(_('Each receipt image must be 8 MB or smaller.'))
        # Pillow may report codec support without registering its image plugin.
        Image.init()
        supported = [format_name for format_name in PHOTO_FORMATS if format_name in Image.OPEN]
        with Image.open(io.BytesIO(raw), formats=supported) as image:
            if image.width * image.height > MAX_PIXELS:
                raise ValidationError(_('The receipt image resolution is too large.'))
            if getattr(image, 'n_frames', 1) != 1:
                raise ValidationError(_('Choose a single JPEG, PNG, or WebP receipt image.'))
            with ImageOps.exif_transpose(image) as oriented:
                oriented.thumbnail((MAX_EDGE, MAX_EDGE))
                with oriented.convert('RGBA') as rgba, Image.new('RGB', oriented.size, 'white') as clean, io.BytesIO() as output:
                    clean.paste(rgba, mask=rgba.getchannel('A'))
                    clean.save(output, 'JPEG', quality=82, optimize=True)
                    encoded = output.getvalue()
    except (binascii.Error, OSError, ValueError, Image.DecompressionBombError) as error:
        raise ValidationError(_('Choose a readable JPEG, PNG, or WebP receipt image.')) from error
    if len(encoded) > MAX_OUTPUT_BYTES:
        raise ValidationError(_('The receipt image is too large after compression.'))
    return encoded


def _check_entry_key(key):
    try:
        if not isinstance(key, str) or len(key) != 36:
            raise ValueError
        identifier = UUID(key)
        if identifier.version != 4 or str(identifier) != key:
            raise ValueError
    except ValueError as error:
        raise ValidationError(_('The expense submission identifier is invalid.')) from error


class EndDayReceiptPhoto(models.Model):
    _name = 'baseer.end.day.receipt.photo'
    _description = 'End-of-Day Receipt Photo'
    _order = 'id'

    line_id = fields.Many2one('baseer.end.day.line', required=True, index=True, ondelete='cascade')
    company_id = fields.Many2one(related='line_id.company_id', store=True, index=True)
    image = fields.Binary(attachment=True, groups='base.group_no_one', copy=False)
    digest = fields.Char(required=True, groups='base.group_no_one', copy=False)

    _unique_image = models.Constraint('UNIQUE(line_id, digest)', 'This receipt image has already been added.')

    def get_image(self):
        self.ensure_one()
        self.check_access('read')
        self.line_id.check_access('read')
        self.line_id.report_id._check_active_company()
        return self.sudo().with_context(bin_size=False, bin_size_image=False).image


class EndDayLineReceiptPhotos(models.Model):
    _inherit = 'baseer.end.day.line'

    receipt_photo_ids = fields.One2many('baseer.end.day.receipt.photo', 'line_id', copy=False, readonly=True)
    client_entry_key = fields.Char(readonly=True, copy=False)

    _unique_submission = models.Constraint('UNIQUE(company_id, client_entry_key)',
                                           'This expense submission already exists.')

    @api.model
    def _recover_receipt_submission(self, report_id, values):
        for relation in ('cash_line_ids', 'custody_line_ids'):
            commands = values.get(relation)
            if not isinstance(commands, (list, tuple)) or len(commands) != 1:
                continue
            command = commands[0]
            if (not isinstance(command, (list, tuple)) or len(command) != 3 or command[0] != Command.CREATE
                    or command[1] != 0 or not isinstance(command[2], dict) or 'client_entry_key' not in command[2]):
                continue
            entry = dict(command[2])
            key = entry.pop('client_entry_key')
            _check_entry_key(key)
            existing = self.search([
                ('company_id', '=', self.env.company.id), ('client_entry_key', '=', key),
                ('create_uid', '=', self.env.uid),
            ], limit=1)
            if not existing:
                continue
            report = existing.report_id
            if (existing.type != ('cash' if relation == 'cash_line_ids' else 'custody')
                    or (report_id is not False and report_id is not None and report.id != report_id)
                    or ('business_date' in values and report.business_date != fields.Date.to_date(values['business_date']))):
                raise ValidationError(_('The expense submission belongs to a different report.'))
            return report.id, dict(values, **{relation: [Command.update(existing.id, entry)]})
        return report_id, values

    @api.model_create_multi
    def create(self, vals_list):
        clean, changes = [], []
        for values in vals_list:
            values = dict(values)
            if 'client_entry_key' in values:
                _check_entry_key(values['client_entry_key'])
            else:
                values['client_entry_key'] = False
            changes.append((values.pop('receipt_uploads', []), values.pop('receipt_remove_ids', [])))
            clean.append(values)
        with self.env.cr.savepoint():
            lines = super().create(clean)
            for line, (uploads, removed) in zip(lines, changes):
                if uploads != [] or removed != []:
                    line._apply_receipt_changes(uploads, removed)
            lines._check_purchase_invoice_photo()
            return lines

    def write(self, values):
        if 'client_entry_key' in values:
            raise AccessError(_('The expense submission identifier cannot be changed.'))
        values = dict(values)
        uploads = values.pop('receipt_uploads', [])
        removed = values.pop('receipt_remove_ids', [])
        has_photo_changes = uploads != [] or removed != []
        # The vendor bill workflow also writes its internal preparation marker.
        if not has_photo_changes and values.keys() <= {'create_vendor_bill'}:
            return super().write(values)
        if has_photo_changes:
            self.ensure_one()
        with self.env.cr.savepoint():
            result = super().write(values)
            if has_photo_changes:
                self._apply_receipt_changes(uploads, removed)
            self._check_purchase_invoice_photo()
            return result

    def _check_purchase_invoice_photo(self, *, confirming=False):
        if any(not line.is_advance and not line.receipt_photo_ids for line in self):
            if confirming:
                raise ValidationError(_('Attach an invoice photo to each purchase before saving the report.'))
            raise ValidationError(_('Attach at least one invoice photo to save this purchase.'))

    def _apply_receipt_changes(self, uploads, removed):
        self.ensure_one()
        if (not isinstance(uploads, list) or len(uploads) > MAX_PHOTOS
                or not isinstance(removed, list) or len(removed) > MAX_PHOTOS
                or any(type(photo_id) is not int or photo_id < 1 for photo_id in removed)
                or any(not isinstance(upload, dict) or set(upload) != {'image'} for upload in uploads)):
            raise ValidationError(_('Provide up to 3 valid photos for this expense.'))

        photos = self.env['baseer.end.day.receipt.photo'].with_context(
            {'allowed_company_ids': [self.company_id.id]}
        ).sudo()
        expired = photos.browse(removed).exists()
        if any(photo.line_id != self for photo in expired):
            raise AccessError(_('Remove photos from this expense only.'))
        kept = photos.search([('line_id', '=', self.id)]) - expired
        seen = set(kept.mapped('digest'))
        created = []
        for upload in uploads:
            image = _receipt_image(upload['image'])
            checksum = hashlib.sha256(image).hexdigest()
            if checksum not in seen:
                seen.add(checksum)
                created.append({'line_id': self.id, 'image': base64.b64encode(image), 'digest': checksum})
        if len(seen) > MAX_PHOTOS:
            raise ValidationError(_('An expense can have up to 3 receipt photos.'))
        expired.unlink()
        if created:
            photos.create(created)
        self.invalidate_recordset(['receipt_photo_ids'])

    def _remove_receipt_photos(self):
        if self:
            self.env['baseer.end.day.receipt.photo'].sudo().search([('line_id', 'in', self.ids)]).unlink()

    def unlink(self):
        with self.env.cr.savepoint():
            self.check_access('unlink')
            self.report_id._lock_for_edit()
            self._remove_receipt_photos()
            return super().unlink()
