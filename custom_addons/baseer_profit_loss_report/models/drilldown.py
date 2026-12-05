"""Read-only signed summary composition and allocation provenance."""
from datetime import date
from decimal import Decimal
import re
from odoo import _, fields, models
from odoo.exceptions import AccessError, ValidationError
from odoo.fields import Domain
from odoo.addons.baseer_reports_menu.report_drill import drill_result, exact_selector, positive_id
from odoo.addons.baseer_reports_menu.report_values import require_active_filters, source_money
from .profit_loss import (
    EXPENSE_KEYS, SECTION_GROUPS, UNPAID_CUSTOMER_KEY, UNPAID_VENDOR_KEY,
)
from ..report.profit_loss_report import LABELS

SECTIONS = {'income': 'income', 'cost_of_sales': 'expense_direct_cost', 'expense': 'expense',
            'other_income': 'income_other', 'other_expense': 'expense_other'}
FORMULAS = {
    'gross_profit': [('income', 1), ('cost_of_sales', -1)],
    'net_operating_income': [('gross_profit', 1), ('expense', -1)],
    'net_other_income': [('other_income', 1), ('other_expense', -1)],
    'net_income': [('net_operating_income', 1), ('net_other_income', 1)],
}
ROW_KEYS = frozenset(SECTIONS) | frozenset(FORMULAS)
REFERENCE_KINDS = frozenset((UNPAID_VENDOR_KEY, UNPAID_CUSTOMER_KEY))
ANALYTIC_CATEGORY_KINDS = frozenset(('expense_category', 'cost_of_sales_category'))
ANALYTIC_LINE_KINDS = frozenset(('expense_line', 'cost_of_sales_line'))
ANALYTIC_DRILL_KINDS = ANALYTIC_CATEGORY_KINDS | ANALYTIC_LINE_KINDS
ANALYTIC_ACCOUNT_TYPES = {
    'expense_category': list(SECTION_GROUPS['expense']),
    'expense_line': list(SECTION_GROUPS['expense']),
    'cost_of_sales_category': ['expense_direct_cost'],
    'cost_of_sales_line': ['expense_direct_cost'],
}
_PLAN_KEY_RE = re.compile(r'plan:[1-9][0-9]{0,18}')
_LINE_KEY_RE = re.compile(r'(?:analytic|account):[1-9][0-9]{0,18}')


class ProfitLossDrill(models.AbstractModel):
    _inherit = 'baseer.profit.loss.report'

    def _drill_scope(self, filters, selector):
        require_active_filters(self.env, filters, {
            'period', 'comparison', 'journal_ids', 'date_from', 'date_to', 'period_mode', 'anchor_date',
            'period_direction', 'comparison_mode', 'comparison_count', 'comparison_order',
            'comparison_date_from', 'comparison_date_to', 'tax_inclusive', 'recognition_basis'})
        basis = self._recognition_basis(filters)
        kind = selector.get('kind') if type(selector) is dict else None
        keys = {
            'row': {'kind', 'row_key', 'period_key'},
            'account': {'kind', 'account_id', 'period_key'},
            'channel': {'kind', 'account_id', 'channel_key', 'period_key'},
            'expense_category': {'kind', 'category_key', 'period_key'},
            'expense_line': {'kind', 'category_key', 'line_key', 'period_key'},
            'cost_of_sales_category': {'kind', 'category_key', 'period_key'},
            'cost_of_sales_line': {'kind', 'category_key', 'line_key', 'period_key'},
            UNPAID_VENDOR_KEY: {'kind', 'period_key'},
            UNPAID_CUSTOMER_KEY: {'kind', 'period_key'},
        }
        if type(kind) is not str or kind not in keys:
            raise ValidationError(_('Select a valid report detail.'))
        exact_selector(selector, keys[kind])
        if kind in REFERENCE_KINDS and basis != 'payment':
            raise ValidationError(_('Select a valid report detail.'))
        if kind == 'row' and (type(selector['row_key']) is not str or selector['row_key'] not in ROW_KEYS):
            raise ValidationError(_('Select a valid report row.'))
        if kind in ('account', 'channel'):
            positive_id(selector['account_id'])
        if kind == 'channel' and (type(selector['channel_key']) is not str or len(selector['channel_key']) > 80):
            raise ValidationError(_('Select a valid payment channel.'))
        if kind in ANALYTIC_DRILL_KINDS:
            category_key = selector['category_key']
            if type(category_key) is not str or (category_key != 'none' and not _PLAN_KEY_RE.fullmatch(category_key)):
                raise ValidationError(_('Select a valid report detail.'))
        if kind in ANALYTIC_LINE_KINDS:
            line_key = selector['line_key']
            if type(line_key) is not str or not _LINE_KEY_RE.fullmatch(line_key):
                raise ValidationError(_('Select a valid report detail.'))
        company, start, end, journal_ids, domain = self._filters(filters, selector['period_key'])
        extra_domain = None
        if kind in REFERENCE_KINDS:
            return company, domain, {
                'basis': basis, 'start': start, 'end': end,
                'journal_ids': journal_ids, 'extra_domain': None, 'allocation': None,
            }
        if kind in ('account', 'channel'):
            account = self.env['account.account'].with_context(active_test=False).browse(selector['account_id'])
            if not account.exists():
                raise AccessError(_('The account is not available.'))
            account.check_access('read')
            if company not in account.company_ids or (kind == 'channel' and account.account_type not in ('income', 'income_other')):
                raise AccessError(_('The account is not available in this report.'))
            extra_domain = Domain('account_id', '=', account.id)
            domain &= extra_domain
        elif kind in ANALYTIC_DRILL_KINDS:
            extra_domain = Domain('account_id.account_type', 'in', ANALYTIC_ACCOUNT_TYPES[kind])
            domain &= extra_domain
        elif kind == 'row' and selector['row_key'] in SECTIONS:
            section = SECTIONS[selector['row_key']]
            extra_domain = Domain(
                'account_id.account_type', 'in', list(SECTION_GROUPS.get(section, (section,))),
            )
            domain &= extra_domain
        allocation = None
        if basis == 'payment':
            allocation = self._collect_payment_allocations(
                company, start, end, journal_ids, extra_domain=extra_domain,
            )
            if kind != 'row' and len(allocation['lines']) > 5000:
                raise ValidationError(_('The complete detail is too large. Select a shorter period.'))
        elif kind != 'row':
            aml = self.env['account.move.line'].with_context(active_test=False)
            if aml.search_count(domain, limit=5001) > 5000:
                raise ValidationError(_('The complete detail is too large. Select a shorter period.'))
        return company, domain, {
            'basis': basis, 'start': start, 'end': end,
            'journal_ids': journal_ids, 'extra_domain': extra_domain,
            'allocation': allocation,
        }

    def _drill_rows(self, filters, selector):
        self = self.with_context(_baseer_pl_inclusive=self._tax_inclusive_display(filters))
        self = self._with_payment_alloc_cache().with_context(_baseer_pl_alloc_direct=True)
        company, domain, scope_info = self._drill_scope(filters, selector)
        currency = company.currency_id
        ar = (self.env.lang or '').startswith('ar')
        label = lambda key: LABELS[key][0 if ar else 1]
        fmt = lambda value: self._format_money(value, currency)
        columns = [{'key': 'label', 'label': 'المكوّن أو المصدر' if ar else 'Component or source'},
                   {'key': 'amount', 'label': 'المساهمة' if ar else 'Contribution', 'numeric': True}]
        period_key = selector['period_key']
        rows = []
        basis_text = ('مكوّنات خادمية بنفس الفترة والدفاتر. الإشارة تحدد الإضافة أو الطرح؛ لا يمثل الرقم مجموع الصفحة.' if ar else
                      'Server components for the same period and journals. Signs indicate addition or subtraction; the value is not a page total.')
        kind = selector['kind']
        is_payment = scope_info['basis'] == 'payment'
        payment_scope = (
            {
                'company': company, 'start': scope_info['start'], 'end': scope_info['end'],
                'journal_ids': scope_info['journal_ids'],
                'extra_domain': scope_info['extra_domain'],
                'allocation': scope_info['allocation'],
            }
            if is_payment else None
        )
        if kind in REFERENCE_KINDS:
            total, docs = self._unpaid_documents_as_of(company, scope_info['end'], kind)
            if len(docs) > 5000:
                raise ValidationError(_('The complete detail is too large. Select a shorter period.'))
            title = label(kind)
            value = fmt(total)
            partner_label = (
                ('المورد' if kind == UNPAID_VENDOR_KEY else 'العميل') if ar
                else ('Vendor' if kind == UNPAID_VENDOR_KEY else 'Customer')
            )
            columns = [
                {'key': 'date', 'label': 'التاريخ' if ar else 'Date'},
                {'key': 'label', 'label': 'المستند' if ar else 'Document'},
                {'key': 'partner', 'label': partner_label},
                {'key': 'amount', 'label': 'المتبقي' if ar else 'Residual', 'numeric': True},
            ]
            as_of = fields.Date.to_string(scope_info['end'])
            basis_text = (
                f'المستندات المرحلة غير المسددة بالكامل على مستوى الشركة حتى {as_of} شاملة الضريبة (للعلم فقط وغير داخلة في صافي الربح).'
                if ar else
                f'Company-wide unpaid posted documents as of {as_of}, VAT-inclusive (for reference only — excluded from P&L totals).'
            )
            for doc in docs:
                rows.append({
                    'key': doc['move_id'],
                    'cells': {
                        'date': fields.Date.to_string(doc['date']) if doc['date'] else '',
                        'label': doc['move_name'],
                        'partner': doc['partner_name'],
                        'amount': fmt(doc['amount']),
                    },
                    'source': {'kind': 'unpaid_document', 'parent': dict(selector), 'move_id': doc['move_id']},
                })
            return title, value, basis_text, columns, rows
        if kind == 'row':
            grouped = self._section_rows(
                domain, **({'payment_scope': payment_scope} if payment_scope is not None else {}),
            )
            report_rows, _totals = self._report_rows({period_key: grouped}, [{'key': period_key}], currency)
            by_key = {row['key']: row for row in report_rows}
            key = selector['row_key']
            title, value = label(key), by_key[key]['amounts'][period_key]['amount']
            if key in FORMULAS:
                for child, sign in FORMULAS[key]:
                    rows.append({'key': child, 'cells': {'label': label(child),
                        'amount': fmt(source_money(by_key[child]['amounts'][period_key]['amount']) * sign)},
                        'drill': {'kind': 'row', 'row_key': child, 'period_key': period_key}})
            else:
                section = SECTIONS[key]
                for group in SECTION_GROUPS.get(section, (section,)):
                    for item in grouped[group]:
                        account = item['account']
                        rows.append({'key': account.id, 'cells': {'label': account.display_name, 'amount': fmt(item['raw'])},
                            'drill': {'kind': 'account', 'account_id': account.id, 'period_key': period_key}})
            if len(rows) > 5000:
                raise ValidationError(_('The complete detail is too large. Select a shorter period.'))
        elif kind in ANALYTIC_DRILL_KINDS:
            category_key = selector['category_key']
            line_key = selector['line_key'] if kind in ANALYTIC_LINE_KINDS else None
            account_types = ANALYTIC_ACCOUNT_TYPES[kind]
            selected_period = {
                'key': period_key, 'domain': domain,
                '_company': company, '_start': scope_info['start'], '_end': scope_info['end'],
                '_journal_ids': scope_info['journal_ids'], '_basis': scope_info['basis'],
            }
            found, meta, contributions = self._expense_breakdown_contributions(
                company, period_key, domain, category_key, line_key=line_key,
                period=selected_period, account_types=account_types,
            )
            if not found:
                # A category or detail line present in another comparison period can be zero here.
                _company, _journals, periods, _pc, _cc = self._scope(filters)
                expense_type_domain = Domain('account_id.account_type', 'in', account_types)
                aml = self.env['account.move.line'].with_context(active_test=False)
                for period in periods:
                    if period['key'] == period_key:
                        continue
                    other_domain = period['domain'] & expense_type_domain
                    if is_payment:
                        other_alloc = self._collect_payment_allocations(
                            company, period['_start'], period['_end'],
                            period['_journal_ids'], extra_domain=expense_type_domain,
                        )
                        if len(other_alloc['lines']) > 5000:
                            raise ValidationError(_('The complete detail is too large. Select a shorter period.'))
                    elif aml.search_count(other_domain, limit=5001) > 5000:
                        raise ValidationError(_('The complete detail is too large. Select a shorter period.'))
                    other_found, other_meta, _other_contribs = self._expense_breakdown_contributions(
                        company, period['key'], other_domain, category_key,
                        line_key=line_key, period=period, account_types=account_types,
                    )
                    if other_found:
                        found, meta = True, other_meta
                        break
                if not found:
                    if kind in ('cost_of_sales_category', 'cost_of_sales_line'):
                        raise AccessError(
                            _('The cost of sales detail is not in this report.')
                            if line_key is not None else
                            _('The cost of sales category is not in this report.')
                        )
                    raise AccessError(
                        _('The expense detail is not in this report.')
                        if line_key is not None else
                        _('The expense category is not in this report.')
                    )
            cat_name, line_code, line_name = meta
            if line_key is not None:
                line_label = f'{line_code} {line_name}'.strip()
                title = f'{cat_name} · {line_label}' if line_label else cat_name
            else:
                title = cat_name
            total = sum((item['amount'] for item in contributions), Decimal('0'))
            value = fmt(total)
            basis_text = (
                'توزيع المصروفات التشغيلية على التصنيف التحليلي بنفس قواعد التقرير شاملة الضريبة؛ يعرض كل بند حصته الموزّعة من القيد.' if ar else
                'Operating expenses allocated to this analytic category using the report VAT-inclusive rules; each row shows the allocated share.'
            )
            for item in contributions:
                rows.append({
                    'key': item['line_id'],
                    'cells': {'label': f"{item['date']} · {item['move_name']}", 'amount': fmt(item['amount'])},
                    'source': {'kind': 'source', 'parent': dict(selector), 'line_id': item['line_id']},
                })
        else:
            account = self.env['account.account'].browse(selector['account_id'])
            title = account.display_name
            if kind == 'channel':
                contributions = []
                ch_kwargs = {'provenance': contributions}
                if payment_scope is not None:
                    ch_kwargs['payment_scope'] = payment_scope
                channels = self._revenue_channels(company, domain, **ch_kwargs).get(account.id, {})
                key = selector['channel_key']
                if key not in channels:
                    # A channel present in another comparison period can be zero here.
                    _company, _journals, periods, _pc, _cc = self._scope(filters)
                    found = False
                    account_filter = Domain('account_id', '=', account.id)
                    for period in periods:
                        if period['key'] == period_key:
                            continue
                        other_domain = period['domain'] & account_filter
                        if is_payment:
                            other_scope = self._payment_scope(period, extra_domain=account_filter)
                            other_alloc = self._collect_payment_allocations(
                                company, period['_start'], period['_end'],
                                period['_journal_ids'], extra_domain=account_filter,
                            )
                            if len(other_alloc['lines']) > 5000:
                                raise ValidationError(_('Select a shorter period.'))
                            other_channels = self._revenue_channels(
                                company, other_domain, payment_scope=other_scope,
                            ).get(account.id, {})
                        else:
                            if self.env['account.move.line'].search_count(other_domain, limit=5001) > 5000:
                                raise ValidationError(_('Select a shorter period.'))
                            other_channels = self._revenue_channels(company, other_domain).get(account.id, {})
                        if key in other_channels:
                            name = other_channels[key][0]
                            found = True
                            break
                    if not found:
                        raise AccessError(_('The payment channel is not in this report.'))
                    amount = Decimal('0')
                else:
                    name, amount = channels[key]
                title += ' · ' + (name or self._unallocated_channel_label())
                value = fmt(amount)
                basis_text = ('توزيع إيراد الحساب على طريقة الدفع؛ المساهمة ليست إجمالي الإيصال أو القيد. غير الموزع يبقى ظاهرًا دون تخمين.' if ar else
                              'Account revenue allocated to this payment channel; each contribution is not the receipt or journal total. Unallocated revenue is retained without guessing.')
                if key.startswith('estimated_payment_'):
                    basis_text = ('حصة صافي نوركس تقدير إداري موزع نسبيًا من إجمالي التحصيل؛ لا تمثل ضريبة فعلية لطريقة الدفع.' if ar else
                                  'Noorix net share is a proportional management estimate, not actual tax for the payment method.')
                for item in contributions:
                    if item['channel_key'] == key:
                        move = self.env['account.move'].browse(item['move_id'])
                        rows.append({'key': move.id, 'cells': {'label': move.name or '', 'amount': fmt(item['value'])},
                            'source': {'kind': 'channel_source', 'parent': dict(selector), 'move_id': move.id}})
            else:
                # Reuse only this request's verified tax allocations. Recomputing
                # them for each line repeats the full move and source checks.
                adjustments = {}
                grouped = self._section_rows(
                    domain, adjustments_out=adjustments,
                    **({'payment_scope': payment_scope} if payment_scope is not None else {}),
                )
                matches = [item for items in grouped.values() for item in items if item['account'].id == account.id]
                if not matches and account.account_type not in grouped:
                    raise AccessError(_('The account is not in this report.'))
                value = fmt(matches[0]['raw'] if matches else Decimal('0'))
                if is_payment:
                    alloc = scope_info['allocation']
                    lines = sorted(
                        alloc['lines'], key=lambda item: (item.date or date.min, item.id),
                    )
                    for line in lines:
                        num, den = alloc['ratio_by_line_id'][line.id]
                        line_debit = self._scale_amount(self._decimal(line.debit), num, den, currency)
                        line_credit = self._scale_amount(self._decimal(line.credit), num, den, currency)
                        amount = line_debit - line_credit
                        if account.account_type not in EXPENSE_KEYS:
                            amount = -amount
                        amount += adjustments.get(line, Decimal('0'))
                        rows.append({'key': line.id, 'cells': {'label': f'{line.date} · {line.move_id.name}', 'amount': fmt(amount)},
                            'source': {'kind': 'source', 'parent': dict(selector), 'line_id': line.id}})
                else:
                    lines = self.env['account.move.line'].with_context(active_test=False).search(domain, order='date,id')
                    self._verify_links(lines)
                    for line in lines:
                        amount = self._decimal(line.debit) - self._decimal(line.credit)
                        if account.account_type not in EXPENSE_KEYS:
                            amount = -amount
                        amount += adjustments.get(line, Decimal('0'))
                        rows.append({'key': line.id, 'cells': {'label': f'{line.date} · {line.move_id.name}', 'amount': fmt(amount)},
                            'source': {'kind': 'source', 'parent': dict(selector), 'line_id': line.id}})
        return title, value, basis_text, columns, rows

    def _get_drilldown(self, filters, selector, page=1):
        return drill_result(*self._drill_rows(filters, selector), page=page)

    def _open_drill_source(self, filters, selector):
        kind = selector.get('kind') if type(selector) is dict else None
        field = 'move_id' if kind in ('channel_source', 'unpaid_document') else 'line_id'
        exact_selector(selector, {'kind', 'parent', field})
        if kind not in ('source', 'channel_source', 'unpaid_document'):
            raise ValidationError(_('Select a valid source.'))
        positive_id(selector[field])
        _title, _value, _basis, _columns, rows = self._drill_rows(filters, selector['parent'])
        if not any(row.get('source') == selector for row in rows):
            raise AccessError(_('The source is not in this report detail.'))
        move = (self.env['account.move'].browse(selector[field]) if field == 'move_id' else
                self.env['account.move.line'].browse(selector[field]).move_id)
        move.check_access('read')
        return {'type': 'ir.actions.act_window', 'name': _('Journal Entry'), 'res_model': 'account.move',
                'res_id': move.id, 'views': [[False, 'form']], 'target': 'current'}
