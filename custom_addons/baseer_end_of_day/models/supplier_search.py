"""Supplier lookup for the end-of-day add-line dialog.

The dialog used to ask res.partner for the first 12 names in the company.
Most restaurant suppliers are Arabic and sort after the Latin contacts, so
the cashier never saw them, and a literal ilike missed ordinary spelling
differences (همزة، ة/ه، ى/ي، ألـ التعريف، المسافات).
"""
import re
from datetime import date, datetime

from odoo import api, models, _
from odoo.exceptions import AccessError


SUPPLIER_SEARCH_PAGE = 80
SUPPLIER_SEARCH_MAX_PAGE = 80
SUPPLIER_SEARCH_MAX_OFFSET = 20000
_SEARCH_GROUPS = (
    'point_of_sale.group_pos_user',
    'account.group_account_invoice',
    'base.group_system',
)
_LETTER_FOLDS = str.maketrans({
    'أ': 'ا', 'إ': 'ا', 'آ': 'ا', 'ٱ': 'ا',
    'ؤ': 'و', 'ئ': 'ي',
    'ة': 'ه', 'ى': 'ي',
})
_DIGIT_FOLDS = str.maketrans('٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹', '01234567890123456789')
_INVISIBLE = re.compile(r'[\u0640\u064b-\u065f\u0670\u06d6-\u06ed\u200c-\u200f\ufeff]')
_ARTICLE_CARRIERS = frozenset('وفبكل')


def fold_supplier_search(value):
    """Return (spaced, compact) forms that ignore common Arabic spelling variants.

    Alef/hamza carriers, taa marbuta, alef maqsura, diacritics and tatweel are
    folded. A leading ال is optional on each word, including when one prefix
    letter (و ف ب ك ل) sits in front of it, so «الطاقة» matches «للطاقة».
    Extra spaces collapse, and the compact form also ignores spaces inside a
    word so «شر كة» matches «شركة».
    """
    text = _INVISIBLE.sub('', str(value or '').translate(_DIGIT_FOLDS).translate(_LETTER_FOLDS))
    words = []
    for word in text.casefold().split():
        if len(word) > 3 and word[0] in _ARTICLE_CARRIERS and word[1:3] == 'ال':
            word = word[3:]
        elif len(word) > 2 and word.startswith('ال'):
            word = word[2:]
        if word:
            words.append(word)
    folded = ' '.join(words)
    return folded, folded.replace(' ', '')


def _as_date(value):
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return date.min


def _bounded_int(value, default, low, high):
    if isinstance(value, bool):
        return default
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return min(max(number, low), high)


class EndDaySupplierSearch(models.Model):
    _inherit = 'baseer.end.day.report'

    @api.model
    def search_suppliers(self, company_id, query='', limit=SUPPLIER_SEARCH_PAGE, offset=0):
        """Suppliers the cashier can pick, most recently used first.

        A partner qualifies when supplier_rank is positive, or when this
        company already used them on a vendor bill or an end-of-day line.
        company_id must be empty or the requested company. Results are paged
        with offset/limit so the dialog can show every match.
        """
        company = self._supplier_search_company(company_id)
        limit = _bounded_int(limit, SUPPLIER_SEARCH_PAGE, 1, SUPPLIER_SEARCH_MAX_PAGE)
        offset = _bounded_int(offset, 0, 0, SUPPLIER_SEARCH_MAX_OFFSET)
        if not isinstance(query, str):
            query = ''
        needle, needle_compact = fold_supplier_search(query.strip()[:120])

        usage = self._supplier_usage(company)
        partners = self._supplier_candidates(company, usage)
        values, labels = self._supplier_search_values(partners)
        ranked = []
        for partner_id, searched in values.items():
            haystacks = _haystacks(searched)
            if needle and not any(
                needle in folded or (needle_compact and needle_compact in compact)
                for folded, compact in haystacks
            ):
                continue
            label = labels.get(partner_id) or ''
            ranked.append((partner_id, label, _sort_key(partner_id, label, usage)))
        ranked.sort(key=lambda item: item[2])
        page = ranked[offset:offset + limit]
        return {
            'records': [{'id': partner_id, 'name': label} for partner_id, label, _key in page],
            'total': len(ranked),
        }

    def _supplier_search_company(self, company_id):
        if isinstance(company_id, bool):
            raise AccessError(_('You cannot look up suppliers for this company.'))
        try:
            company_id = int(company_id)
        except (TypeError, ValueError):
            raise AccessError(_('You cannot look up suppliers for this company.')) from None
        company = self.env['res.company'].browse(company_id).exists()
        user = self.env.user
        allowed = any(user.has_group(group) for group in _SEARCH_GROUPS)
        if not company or company not in user.company_ids or not allowed:
            raise AccessError(_('You cannot look up suppliers for this company.'))
        return company

    def _supplier_candidates(self, company, usage):
        allowed = list(dict.fromkeys([
            *(self.env.context.get('allowed_company_ids') or []),
            company.id,
        ]))
        partners = self.env['res.partner'].with_company(company).with_context(
            allowed_company_ids=allowed, active_test=True,
        )
        domain = [
            ('active', '=', True),
            ('company_id', 'in', [False, company.id]),
            '|', ('supplier_rank', '>', 0), ('id', 'in', list(usage)),
        ]
        return partners.search(domain)

    def _supplier_search_values(self, partners):
        """Names in every installed language, plus VAT, ref and bilingual fields.

        The label is the display name in the cashier's language. Other languages
        are searched only, so an English translation still matches an Arabic session.
        """
        values = {partner.id: [] for partner in partners}
        labels = {partner.id: '' for partner in partners}
        if not partners:
            return values, labels
        preferred = self.env.lang or 'en_US'
        languages = [code for code, _label in self.env['res.lang'].sudo().get_installed()]
        languages = [preferred, *[code for code in languages if code != preferred]]
        for code in languages:
            for row in partners.with_context(lang=code).read(['name', 'display_name']):
                bucket = values[row['id']]
                bucket.append(row.get('display_name'))
                bucket.append(row.get('name'))
                if not labels[row['id']]:
                    labels[row['id']] = row.get('display_name') or row.get('name') or ''
        extra = [name for name in ('vat', 'ref', 'baseer_name_ar', 'baseer_name_en') if name in partners._fields]
        if extra:
            for row in partners.read(extra):
                values[row['id']].extend(row.get(name) for name in extra)
        return values, labels

    def _supplier_usage(self, company):
        """Count and latest date per partner, without returning bill contents.

        Cashiers can read partners but not necessarily vendor bills. The
        aggregate is only used to include and sort partners they can already
        read. Amounts, references and move ids stay on the server.
        """
        usage = {}
        bills = self.env['account.move'].sudo()
        for partner, count, last in bills._read_group(
            [
                ('company_id', '=', company.id),
                ('move_type', 'in', ('in_invoice', 'in_refund')),
                ('state', '!=', 'cancel'),
                ('partner_id', '!=', False),
            ],
            ['partner_id'],
            ['__count', 'date:max'],
        ):
            _remember(usage, partner, count, last)
        lines = self.env['baseer.end.day.line'].sudo()
        for partner, count, last in lines._read_group(
            [('company_id', '=', company.id), ('supplier_id', '!=', False)],
            ['supplier_id'],
            ['__count', 'create_date:max'],
        ):
            _remember(usage, partner, count, last)
        return usage


def _remember(usage, partner, count, when):
    partner_id = partner.id if partner else False
    if not partner_id or not count:
        return
    when = _as_date(when)
    current = usage.get(partner_id)
    if current is None:
        usage[partner_id] = [count, when]
        return
    current[0] += count
    if when > current[1]:
        current[1] = when


def _haystacks(values):
    seen = set()
    stacks = []
    for value in values:
        if not value:
            continue
        folded, compact = fold_supplier_search(value)
        if folded and folded not in seen:
            seen.add(folded)
            stacks.append((folded, compact))
    return stacks


def _sort_key(partner_id, label, usage):
    folded, _compact = fold_supplier_search(label)
    stat = usage.get(partner_id)
    if stat:
        count, last = stat
        return (0, -last.toordinal(), -count, folded, partner_id)
    return (1, 0, 0, folded, partner_id)
