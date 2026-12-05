"""Delivery-app sales, bank receipts, fees and outstanding on the financial dashboard."""
import logging
from collections import defaultdict
from datetime import datetime, time, timedelta
from decimal import Decimal

import pytz

from odoo import _, api, models
from odoo.exceptions import AccessError, ValidationError
from odoo.fields import Domain
from odoo.addons.baseer_reports_menu.report_drill import drill_result, exact_selector
from odoo.addons.baseer_reports_menu.report_values import source_money

# Keyword catalogs only. Account codes below are the documented Baseer
# receivable codes; they are used only when an account with that code exists
# on the company. Live POS method or account *ids* are never assumed.
KNOWN_APPS = (
    ('keeta', 'كيتا', 'Keeta', ('keeta', 'كيتا'), ('102111',)),
    ('hunger', 'هنقرستيشن', 'HungerStation',
     ('hungerstation', 'hunger station', 'hunger', 'هنقرستيشن', 'هنقر', 'هنجر'), ('102110',)),
    ('jahez', 'جاهز', 'Jahez', ('jahez', 'جاهز'), ('102112',)),
)
OTHER_APPS = (
    ('careem', 'كريم', 'Careem', ('careem', 'كريم')),
    ('mrsool', 'مرسول', 'Mrsool', ('mrsool', 'مرسول')),
    ('talabat', 'طلبات', 'Talabat', ('talabat', 'طلبات')),
    ('chefz', 'شفز', 'The Chefz', ('thechefz', 'the chefz', 'chefz', 'شفز')),
    ('toyou', 'تويو', 'ToYou', ('toyou', 'to you', 'تويو')),
    ('noon', 'نون', 'Noon Food', ('noon food', 'نون فود')),
)
COMMISSION_CODE = '400011'
INCOME_TYPES = ('income', 'income_other')
FEE_TYPES = ('expense', 'expense_direct_cost', 'expense_other', 'expense_depreciation')
DELIVERY_DRILL_KINDS = frozenset((
    'delivery_app_sales', 'delivery_app_received', 'delivery_app_fees',
    'delivery_apps_sales', 'delivery_apps_received', 'delivery_apps_fees',
))
_logger = logging.getLogger(__name__)
_RIYADH = pytz.timezone('Asia/Riyadh')

_APP_KEY_RE = __import__('re').compile(r'[a-z][a-z0-9_]{0,30}')


def _norm(text):
    return ' '.join((text or '').casefold().split())


def _matches(text, keywords):
    hay = _norm(text)
    return any(keyword in hay for keyword in keywords)


class FinancialDashboardDeliveryApps(models.AbstractModel):
    _inherit = 'baseer.financial.dashboard.report'

    def _build_report_payload(self, company, journal_ids, periods, period_control, comparison_control):
        payload = super()._build_report_payload(
            company, journal_ids, periods, period_control, comparison_control,
        )
        primary = next((period for period in periods if period.get('role') == 'primary'), periods[0])
        income = Decimal('0')
        for row in payload.get('rows') or ():
            if row.get('key') == 'income':
                income = source_money(row['amounts'][primary['key']]['amount'])
                break
        payload.setdefault('dashboard', {})['delivery_apps'] = self._delivery_apps_analysis(
            company, journal_ids, primary, income,
        )
        return payload

    def _delivery_apps_analysis(self, company, journal_ids, period, income_total, metrics=None):
        if self.env.context.get('_baseer_delivery_contrib') is None:
            self = self.with_context(_baseer_delivery_contrib={})
        requested = (
            frozenset(('sales', 'received', 'fees'))
            if metrics is None else frozenset(metrics)
        )
        currency = company.currency_id
        apps, flags = self._discover_delivery_apps(company)
        result_apps = []
        contribution = {
            'sales': defaultdict(list),
            'received': defaultdict(list),
            'fees': defaultdict(list),
        }
        sales, received, fees, unallocated_fees = {}, {}, {}, Decimal('0')
        if apps:
            if 'sales' in requested:
                sales = self._delivery_app_sales(company, journal_ids, period, apps, contribution['sales'])
            if 'received' in requested:
                received = self._delivery_app_received(company, journal_ids, period, apps, contribution['received'])
            if 'fees' in requested:
                fees, unallocated_fees = self._delivery_app_fees(
                    company, journal_ids, period, apps, contribution['fees'],
                )
                if unallocated_fees:
                    _logger.info('Unallocated delivery app commission: %s', unallocated_fees)
                    flags.append({
                        'severity': 'warning',
                        'code': 'unallocated_fees',
                        'message': _('تعذر إسناد قيود عمولات التطبيقات بمبلغ %s إلى تطبيق محدد.',
                                     self._format_money(unallocated_fees, currency)),
                    })

        arabic = (self.env.lang or '').startswith('ar')
        for app in apps:
            key = app['key']
            sale = sales.get(key, Decimal('0'))
            receipt = received.get(key, Decimal('0'))
            fee = fees.get(key, Decimal('0'))
            outstanding = sale - receipt - fee
            result_apps.append({
                'key': key,
                'name': app['name_ar'] if arabic else app['name_en'],
                'name_ar': app['name_ar'],
                'name_en': app['name_en'],
                'sales': self._period_amount(sale, currency),
                'received': self._period_amount(receipt, currency),
                'fees': self._period_amount(fee, currency),
                'outstanding': self._period_amount(outstanding, currency),
                'share': self._dashboard_percentage(sale, income_total),
                'mapping': self._delivery_app_mapping_payload(app),
            })

        total_sales = sum((sales.get(app['key'], Decimal('0')) for app in apps), Decimal('0'))
        total_received = sum((received.get(app['key'], Decimal('0')) for app in apps), Decimal('0'))
        total_fees = sum((fees.get(app['key'], Decimal('0')) for app in apps), Decimal('0')) + unallocated_fees
        totals = {
            'key': 'total',
            'name': _('All apps') if not arabic else 'إجمالي التطبيقات',
            'sales': self._period_amount(total_sales, currency),
            'received': self._period_amount(total_received, currency),
            'fees': self._period_amount(total_fees, currency),
            'outstanding': self._period_amount(total_sales - total_received - total_fees, currency),
            'share': self._dashboard_percentage(total_sales, income_total),
        }
        # Stash contribution move ids for this request so drill can reuse them
        # without a second classification pass in the same cursor.
        bag = self.env.context.get('_baseer_delivery_contrib')
        if bag is not None:
            bag[self._delivery_contrib_key(company, period)] = contribution
        return {
            'apps': result_apps,
            'totals': totals,
            'flags': flags,
            'unallocated_fees': self._period_amount(unallocated_fees, currency),
        }

    def _delivery_contrib_key(self, company, period):
        return (company.id, period.get('_start') or period.get('date_from'),
                period.get('_end') or period.get('date_to'), period.get('_basis'))

    def _delivery_app_mapping_payload(self, app):
        return {
            'payment_methods': [
                {'id': method.id, 'name': method.display_name}
                for method in app['methods']
            ],
            'receivable_accounts': [
                {'id': account.id, 'code': account.code or '', 'name': account.name or ''}
                for account in app['receivables']
            ],
            'fee_accounts': [
                {'id': account.id, 'code': account.code or '', 'name': account.name or ''}
                for account in app['fee_accounts']
            ],
        }

    def _discover_delivery_apps(self, company):
        flags = []
        catalog = list(KNOWN_APPS) + [
            (key, name_ar, name_en, keywords, ()) for key, name_ar, name_en, keywords in OTHER_APPS
        ]
        Account = self.env['account.account'].with_company(company).with_context(active_test=False)
        methods = self.env['account.account'].browse()  # empty recordset when POS is not installed
        if 'pos.payment.method' in self.env:
            # Dashboard readers may lack POS ACLs; discovery is company-scoped after report access.
            methods = self.env['pos.payment.method'].sudo().with_context(active_test=False).search([
                ('company_id', '=', company.id),
            ])
        else:
            flags.append({
                'severity': 'info',
                'code': 'no_pos',
                'message': _('طرق دفع نقاط البيع غير مثبتة، لذلك طابقت المبيعات حسابات الذمم فقط.'),
            })

        commission_accounts = Account.search([
            ('company_ids', 'in', company.id), ('code', '=', COMMISSION_CODE),
        ])
        named_fee_accounts = Account.search([
            ('company_ids', 'in', company.id),
            ('account_type', 'in', FEE_TYPES),
            ('name', 'ilike', 'عمول'),
        ]) | Account.search([
            ('company_ids', 'in', company.id),
            ('account_type', 'in', FEE_TYPES),
            ('name', 'ilike', 'commission'),
        ])
        if 'baseer.dashboard2.settings' in self.env:
            settings = self.env['baseer.dashboard2.settings'].sudo().search([
                ('company_id', '=', company.id),
            ], limit=1)
            if settings and settings.app_commission_account_ids:
                fee_pool = settings.app_commission_account_ids.filtered(
                    lambda account: company in account.company_ids,
                )
                commission_accounts |= fee_pool

        if not commission_accounts and not named_fee_accounts:
            flags.append({
                'severity': 'warning',
                'code': 'missing_fee_account',
                'message': _('لم يُعثر على حساب عمولات التطبيقات بالرمز %s أو باسم يدل على العمولة.', COMMISSION_CODE),
            })

        liquidity_defaults = self.env['account.journal'].sudo().search([
            ('company_id', '=', company.id), ('type', 'in', ('bank', 'cash')),
        ]).mapped('default_account_id')
        used_method_ids = set()
        used_account_ids = set()
        apps = []
        for key, name_ar, name_en, keywords, codes in catalog:
            normalized = tuple(_norm(keyword) for keyword in keywords)
            matched_methods = methods.filtered(
                lambda method, kws=normalized: _matches(method.name, kws) and method.id not in used_method_ids
            ) if methods else methods
            receivables = Account.browse()
            for method in matched_methods:
                account = method.outstanding_account_id or method.receivable_account_id
                if account and company in account.company_ids:
                    receivables |= account
                elif not account:
                    _logger.info('Payment method %s matched %s but has no receivable account', method.display_name, key)
                    flags.append({
                        'severity': 'warning',
                        'code': 'method_without_receivable',
                        'message': _('طريقة دفع مرتبطة بتطبيق %s ليس لها حساب مستحقات أو ذمم.', name_ar),
                    })
            for code in codes:
                coded = Account.search([
                    ('company_ids', 'in', company.id), ('code', '=', code),
                ])
                if coded:
                    receivables |= coded
                elif key in {item[0] for item in KNOWN_APPS}:
                    flags.append({
                        'severity': 'info',
                        'code': 'missing_documented_code',
                        'message': _('رمز حساب الذمم الموثق %s لتطبيق %s غير موجود في هذه الشركة.',
                                     code, name_ar),
                    })
            named_receivables = Account.search(Domain.AND([
                Domain('company_ids', 'in', company.id),
                Domain('account_type', 'in', ('asset_receivable', 'asset_current')),
                Domain.OR([Domain('name', 'ilike', word) for word in keywords]
                          + [Domain('name', 'ilike', name_ar), Domain('name', 'ilike', name_en)]),
            ]))
            # Keep name matches only when the name clearly points at this app.
            named_receivables = named_receivables.filtered(
                lambda account, kws=normalized: _matches(f'{account.code or ""} {account.name or ""}', kws)
            )
            receivables |= named_receivables
            receivables = receivables.filtered(
                lambda account: account.account_type != 'asset_cash'
                and account not in liquidity_defaults and account.id not in used_account_ids
            )
            app_fees = (commission_accounts | named_fee_accounts.filtered(
                lambda account, kws=normalized: _matches(f'{account.code or ""} {account.name or ""}', kws)
            ))
            if not matched_methods and not receivables:
                continue
            if matched_methods or receivables:
                used_method_ids.update(matched_methods.ids)
                used_account_ids.update(receivables.ids)
                apps.append({
                    'key': key,
                    'name_ar': name_ar,
                    'name_en': name_en,
                    'keywords': normalized,
                    'methods': matched_methods,
                    'receivables': receivables,
                    'fee_accounts': app_fees or commission_accounts,
                })
                if not receivables:
                    flags.append({
                        'severity': 'warning',
                        'code': 'app_without_receivable',
                        'message': _('تعذر ربط حساب ذمم بتطبيق %s.', name_ar),
                    })

        # dashboard2 maps, when installed, are an explicit confirmation — never a guess.
        # If they disagree with the discovery above, flag the difference.
        flags.extend(self._delivery_app_dashboard2_flags(company, apps))
        for flag in flags:
            _logger.info('Delivery app discovery flag: %s', flag['code'])
        return apps, flags

    def _delivery_app_dashboard2_flags(self, company, apps):
        if 'baseer.dashboard2.channel.map' not in self.env:
            return []
        maps = self.env['baseer.dashboard2.channel.map'].sudo().search([
            ('company_id', '=', company.id), ('kind', '=', 'app'), ('active', '=', True),
        ])
        if not maps:
            return []
        discovered = {app['key']: app for app in apps}
        flags = []
        liquidity_defaults = self.env['account.journal'].sudo().search([
            ('company_id', '=', company.id), ('type', 'in', ('bank', 'cash')),
        ]).mapped('default_account_id')
        for mapping in maps:
            key = mapping.channel_id.key
            if key == 'other_app':
                _logger.info('Dashboard 2 other app map was not auto-classified: %s', mapping.display_name)
                flags.append({
                    'severity': 'info',
                    'code': 'other_app_map',
                    'message': _('يوجد ربط لمصدر تطبيق آخر لم يُصنف تلقائياً.'),
                })
                continue
            app = discovered.get(key)
            if mapping.source == 'pos_method' and mapping.pos_payment_method_id:
                if not app or mapping.pos_payment_method_id not in app['methods']:
                    _logger.info('Dashboard 2 method map mismatch: %s to %s', mapping.pos_payment_method_id.display_name, key)
                    flags.append({
                        'severity': 'warning',
                        'code': 'dashboard2_method_mismatch',
                        'message': _('يوجد اختلاف في ربط طريقة دفع بأحد التطبيقات.'),
                    })
            if mapping.source == 'account' and mapping.account_id:
                if mapping.account_id.account_type == 'asset_cash' or mapping.account_id in liquidity_defaults:
                    continue
                if not app or mapping.account_id not in app['receivables']:
                    _logger.info('Dashboard 2 account map mismatch: %s to %s', mapping.account_id.display_name, key)
                    flags.append({
                        'severity': 'warning',
                        'code': 'dashboard2_account_mismatch',
                        'message': _('يوجد اختلاف في ربط حساب بأحد التطبيقات.'),
                    })
        return flags

    def _period_basis(self, period):
        return period.get('_basis') or self._default_recognition_basis()

    def _inclusive_typed_amounts(self, company, journal_ids, period, account_types, account_ids=None,
                                 move_account_ids=None):
        """VAT-inclusive signed amounts (debit-credit for expenses, credit-debit for income)."""
        extra = Domain('account_id.account_type', 'in', list(account_types))
        if account_ids is not None:
            extra &= Domain('account_id', 'in', sorted(account_ids))
        if move_account_ids is not None and self.env.context.get('_baseer_pl_alloc_direct'):
            extra &= Domain('move_id.line_ids.account_id', 'in', sorted(move_account_ids))
        basis = self._period_basis(period)
        start, end = period['_start'], period['_end']
        domain = period['domain'] & extra
        adjustments = {}
        amounts = {}
        if basis == 'payment':
            alloc = self._collect_payment_allocations(
                company, start, end, journal_ids, extra_domain=extra, derive=True,
            )
            if alloc['lines'] and self.env.context.get('_baseer_pl_inclusive'):
                adjustments = self._shared_payment_adjustments(
                    company, start, end, journal_ids, alloc,
                )
            for line, (num, den) in alloc['line_ratios']:
                if line.account_id.account_type not in account_types:
                    continue
                raw = self._scale_amount(self._decimal(line.debit) - self._decimal(line.credit),
                                         num, den, company.currency_id)
                amounts[line] = raw
        else:
            AML = self.env['account.move.line'].with_context(active_test=False)
            lines = AML.search(domain)
            self._verify_links(lines)
            if self.env.context.get('_baseer_pl_inclusive'):
                adjustments = self._inclusive_adjustments(domain)
            for line in lines:
                amounts[line] = self._decimal(line.debit) - self._decimal(line.credit)
        signed = {}
        for line, raw in amounts.items():
            vat = adjustments.get(line, Decimal('0'))
            if line.account_id.account_type in FEE_TYPES:
                signed[line] = raw + vat
            else:
                signed[line] = -raw + vat
        return signed

    def _moves_for_lines(self, lines):
        moves = self.env['account.move'].browse({line.move_id.id for line in lines})
        moves.mapped('line_ids').mapped('account_id')
        return moves

    def _delivery_app_sales(self, company, journal_ids, period, apps, contrib):
        """VAT-inclusive sales funded by each app's receivable.

        A POS closing entry carries every payment method on one entry (cash,
        cards and several apps) against one income credit, so an app only owns
        the share of the entry's income that its own receivable funded:
        app net debit / net debit of all non-P&L, non-tax lines.
        """
        receivable_to_app = {}
        for app in apps:
            for account in app['receivables']:
                if account.account_type != 'asset_cash':
                    receivable_to_app[account.id] = app['key']
        cutover = False
        if 'baseer.dashboard2.settings' in self.env:
            settings = self.env['baseer.dashboard2.settings'].sudo().search([
                ('company_id', '=', company.id),
            ], limit=1)
            cutover = settings.pos_cutover_date
        amounts = {}
        if receivable_to_app:
            amounts = self._inclusive_typed_amounts(
                company, journal_ids, period, INCOME_TYPES,
                move_account_ids=receivable_to_app.keys(),
            )
            if cutover:
                amounts = {line: amount for line, amount in amounts.items() if line.date < cutover}
        totals = defaultdict(lambda: Decimal('0'))
        currency = company.currency_id
        pnl_types = set(INCOME_TYPES) | set(FEE_TYPES)
        for move in self._moves_for_lines(amounts):
            net_by_app = defaultdict(lambda: Decimal('0'))
            funding = Decimal('0')
            for line in move.line_ids:
                if line.display_type in ('line_section', 'line_note') or line.tax_line_id:
                    continue
                if line.account_id.account_type in pnl_types:
                    continue
                net = self._decimal(line.debit) - self._decimal(line.credit)
                funding += net
                key = receivable_to_app.get(line.account_id.id)
                if key:
                    net_by_app[key] += net
            if not net_by_app or not funding:
                continue
            income_lines = [line for line in move.line_ids if line in amounts]
            for line in income_lines:
                left = amounts[line]
                for key, net in net_by_app.items():
                    part = self._round_currency(amounts[line] * net / funding, currency)
                    if part:
                        totals[key] += part
                        contrib[key].append((line, part))

        if cutover and 'pos.payment' in self.env:
            method_apps = defaultdict(set)
            for app in apps:
                for method in app['methods']:
                    method_apps[method.id].add(app['key'])
            if 'baseer.dashboard2.channel.map' in self.env:
                maps = self.env['baseer.dashboard2.channel.map'].sudo().search([
                    ('company_id', '=', company.id), ('kind', '=', 'app'),
                    ('active', '=', True), ('source', '=', 'pos_method'),
                    ('channel_id.key', 'in', [app['key'] for app in apps]),
                ])
                for mapping in maps:
                    if mapping.pos_payment_method_id:
                        method_apps[mapping.pos_payment_method_id.id].add(mapping.channel_id.key)
            if method_apps:
                start = datetime.combine(period['_start'] - timedelta(days=7), time.min)
                end = datetime.combine(period['_end'] + timedelta(days=7), time.max)
                payments = self.env['pos.payment'].sudo().search([
                    ('company_id', '=', company.id),
                    ('payment_method_id', 'in', list(method_apps)),
                    ('payment_date', '>=', start), ('payment_date', '<=', end),
                    ('pos_order_id.state', 'in', ('paid', 'done', 'invoiced')),
                ])
                for payment in payments:
                    order = payment.pos_order_id
                    invoice = order.account_move if order.account_move.state == 'posted' else False
                    if journal_ids and (not invoice or invoice.journal_id.id not in journal_ids):
                        continue
                    day = self._delivery_pos_date(order)
                    if day and cutover <= day and period['_start'] <= day <= period['_end']:
                        amount = self._decimal(payment.amount)
                        for key in method_apps[payment.payment_method_id.id]:
                            totals[key] += amount
                            contrib[key].append((payment, amount))
        return totals

    def _delivery_pos_date(self, order):
        invoice = order.account_move
        if invoice and invoice.state == 'posted':
            return invoice.date
        if order.date_order:
            return pytz.UTC.localize(order.date_order).astimezone(_RIYADH).date()
        return False

    def _liquidity_account_ids(self, company):
        accounts = self.env['account.account'].with_company(company).with_context(active_test=False).search([
            ('company_ids', 'in', company.id),
            ('account_type', '=', 'asset_cash'),
        ])
        return frozenset(accounts.ids) | self._custody_account_ids(company)

    def _delivery_app_received(self, company, journal_ids, period, apps, contrib):
        receivable_ids = [account.id for app in apps for account in app['receivables']]
        liquidity_ids = list(self._liquidity_account_ids(company))
        if not receivable_ids or not liquidity_ids:
            return {}
        receivable_to_app = {
            account.id: app['key'] for app in apps for account in app['receivables']
        }
        AML = self.env['account.move.line'].with_context(active_test=False)
        start, end = period['_start'], period['_end']
        domain = [
            ('company_id', '=', company.id),
            ('parent_state', '=', 'posted'),
            ('date', '>=', start),
            ('date', '<=', end),
            ('account_id', 'in', list(set(receivable_ids) | set(liquidity_ids))),
            ('display_type', 'not in', ('line_section', 'line_note')),
        ]
        if journal_ids:
            domain.append(('journal_id', 'in', list(journal_ids)))
        lines = AML.search(domain)
        self._verify_links(lines)
        by_move = defaultdict(list)
        for line in lines:
            by_move[line.move_id.id].append(line)
        totals = defaultdict(lambda: Decimal('0'))
        for _move_id, move_lines in by_move.items():
            apps_on_move = {
                receivable_to_app[line.account_id.id]
                for line in move_lines if line.account_id.id in receivable_to_app
            }
            bank_lines = [line for line in move_lines if line.account_id.id in set(liquidity_ids)]
            if len(apps_on_move) != 1 or not bank_lines:
                continue
            key = next(iter(apps_on_move))
            for line in bank_lines:
                # Money received into the bank is a debit.
                amount = self._decimal(line.debit) - self._decimal(line.credit)
                if amount:
                    totals[key] += amount
                    contrib[key].append((line, amount))
        return totals

    def _delivery_app_fees(self, company, journal_ids, period, apps, contrib):
        fee_accounts = self.env['account.account']
        for app in apps:
            fee_accounts |= app['fee_accounts']
        if not fee_accounts:
            return {}, Decimal('0')
        fee_ids = set(fee_accounts.ids)
        amounts = self._inclusive_typed_amounts(
            company, journal_ids, period, FEE_TYPES, account_ids=fee_ids,
        )
        receivable_to_app = {
            account.id: app['key'] for app in apps for account in app['receivables']
        }
        totals = defaultdict(lambda: Decimal('0'))
        unallocated = Decimal('0')
        fee_lines = [line for line in amounts if line.account_id.id in fee_ids]
        if not fee_lines:
            return {}, Decimal('0')
        moves = self._moves_for_lines(fee_lines)
        line_set = set(fee_lines)
        for move in moves:
            keys = []
            for line in move.line_ids:
                key = receivable_to_app.get(line.account_id.id)
                if key and key not in keys:
                    keys.append(key)
            # Name fallback when the settlement is booked without the receivable.
            if not keys:
                blob = ' '.join(
                    (line.name or '') for line in move.line_ids
                ) + ' ' + (move.ref or '') + ' ' + (move.narration or '') + ' ' + (
                    move.partner_id.name or '')
                for app in apps:
                    if _matches(blob, app['keywords']):
                        keys.append(app['key'])
            move_fees = [line for line in move.line_ids if line in line_set]
            if len(keys) == 1:
                key = keys[0]
                for line in move_fees:
                    totals[key] += amounts[line]
                    contrib[key].append((line, amounts[line]))
            elif len(keys) > 1:
                # Split evenly only when more than one app is clearly on the move
                # via receivables; otherwise leave unallocated rather than guess.
                if all(receivable_to_app.get(line.account_id.id) for line in move.line_ids
                       if line.account_id.id in receivable_to_app):
                    share = Decimal(len(keys))
                    for line in move_fees:
                        part = self._round_currency(amounts[line] / share, company.currency_id)
                        leftover = amounts[line]
                        for index, key in enumerate(keys):
                            value = leftover if index == len(keys) - 1 else part
                            leftover -= value
                            totals[key] += value
                            contrib[key].append((line, value))
                else:
                    unallocated += sum((amounts[line] for line in move_fees), Decimal('0'))
                    contrib['_unallocated'].extend((line, amounts[line]) for line in move_fees)
            else:
                unallocated += sum((amounts[line] for line in move_fees), Decimal('0'))
                contrib['_unallocated'].extend((line, amounts[line]) for line in move_fees)
        return totals, unallocated


class ProfitLossDeliveryAppsDrill(models.AbstractModel):
    _inherit = 'baseer.profit.loss.report'

    def _drill_scope(self, filters, selector):
        kind = selector.get('kind') if type(selector) is dict else None
        if kind in DELIVERY_DRILL_KINDS:
            from odoo.addons.baseer_reports_menu.report_values import require_active_filters
            require_active_filters(self.env, filters, {
                'period', 'comparison', 'journal_ids', 'date_from', 'date_to', 'period_mode', 'anchor_date',
                'period_direction', 'comparison_mode', 'comparison_count', 'comparison_order',
                'comparison_date_from', 'comparison_date_to', 'tax_inclusive', 'recognition_basis'})
            if kind.startswith('delivery_app_') and kind in (
                'delivery_app_sales', 'delivery_app_received', 'delivery_app_fees',
            ):
                exact_selector(selector, {'kind', 'app_key', 'period_key'})
                app_key = selector['app_key']
                if type(app_key) is not str or not _APP_KEY_RE.fullmatch(app_key):
                    raise ValidationError(_('Select a valid report detail.'))
            else:
                exact_selector(selector, {'kind', 'period_key'})
            basis = self._recognition_basis(filters)
            company, start, end, journal_ids, domain = self._filters(filters, selector['period_key'])
            return company, domain, {
                'basis': basis, 'start': start, 'end': end,
                'journal_ids': journal_ids, 'extra_domain': None, 'allocation': None,
            }
        return super()._drill_scope(filters, selector)

    def _drill_rows(self, filters, selector):
        kind = selector.get('kind') if type(selector) is dict else None
        self = self._with_payment_alloc_cache()
        if kind not in DELIVERY_DRILL_KINDS:
            return super()._drill_rows(filters, selector)
        self = self.with_context(
            _baseer_pl_alloc_direct=True,
            _baseer_pl_inclusive=self._tax_inclusive_display(filters),
        )
        company, domain, scope_info = self._drill_scope(filters, selector)
        currency = company.currency_id
        ar = (self.env.lang or '').startswith('ar')
        period = {
            'key': selector['period_key'],
            'domain': domain,
            '_company': company, '_start': scope_info['start'], '_end': scope_info['end'],
            '_journal_ids': scope_info['journal_ids'], '_basis': scope_info['basis'],
        }
        # Share this request's contribution bag with analysis so drill rows
        # can read the same classification pass (not a previous cursor stash).
        if self.env.context.get('_baseer_delivery_contrib') is None:
            self = self.with_context(_baseer_delivery_contrib={})
        dashboard = self.env['baseer.financial.dashboard.report']
        apps, _flags = dashboard._discover_delivery_apps(company)
        income = Decimal('0')
        metric = kind.rsplit('_', 1)[-1]  # sales / received / fees
        analysis = dashboard._delivery_apps_analysis(
            company, scope_info['journal_ids'], period, income, metrics=(metric,),
        )
        if kind.startswith('delivery_apps_'):
            title = analysis['totals']['name']
            value = analysis['totals'][metric]['amount']
            lines = []
            contrib = (self.env.context.get('_baseer_delivery_contrib') or {}).get(
                dashboard._delivery_contrib_key(company, period), {},
            )
            for _key, items in contrib.get(metric, {}).items():
                lines.extend(items)
        else:
            app = next((item for item in analysis['apps'] if item['key'] == selector['app_key']), None)
            if not app:
                raise AccessError(_('That delivery app is not available in this report.'))
            title = app['name']
            value = app[metric]['amount']
            contrib = (self.env.context.get('_baseer_delivery_contrib') or {}).get(
                dashboard._delivery_contrib_key(company, period), {},
            )
            lines = contrib.get(metric, {}).get(selector['app_key'], ())
        metric_labels = {
            'sales': (_('Sales'), 'المبيعات'),
            'received': (_('Received'), 'المحصل'),
            'fees': (_('Fees'), 'الرسوم'),
        }
        metric_label = metric_labels[metric][1 if ar else 0]
        columns = [
            {'key': 'date', 'label': _('Date') if not ar else 'التاريخ', 'type': 'date'},
            {'key': 'label', 'label': _('Entry') if not ar else 'القيد', 'type': 'text'},
            {'key': 'amount', 'label': metric_label, 'type': 'money'},
        ]
        rows = []
        by_row = defaultdict(lambda: Decimal('0'))
        row_details = {}
        for item, amount in lines:
            if item._name == 'pos.payment':
                order = item.pos_order_id
                move = order.account_move if order.account_move.state == 'posted' else False
                key = move.id if move else 'pos_%s' % order.id
                day = dashboard._delivery_pos_date(order)
                label = move.name if move else (order.pos_reference or order.name)
            else:
                move = item.move_id
                key = move.id
                day = move.date
                label = move.name
            by_row[key] += amount
            row_details[key] = (day, label, move.id if move else False)
        fmt = lambda amount: self._format_money(amount, currency)
        for key in sorted(by_row, key=lambda k: (row_details[k][0] or period['_start'], isinstance(k, str), k)):
            day, label, move_id = row_details[key]
            row = {
                'key': key,
                'cells': {
                    'date': day.isoformat() if day else '',
                    'label': label or '',
                    'amount': fmt(by_row[key]),
                },
            }
            if move_id:
                row['source'] = {'kind': 'channel_source', 'parent': dict(selector), 'move_id': move_id}
            rows.append(row)
        basis_text = (
            ('تاريخ الدفع الفعلي' if scope_info['basis'] == 'payment' else 'الأساس المحاسبي')
            if ar else
            ('Payment date' if scope_info['basis'] == 'payment' else 'Accrual')
        )
        return title, value, basis_text, columns, rows
