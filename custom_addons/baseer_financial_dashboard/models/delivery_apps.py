"""Delivery-app sales, bank receipts, fees and outstanding on the financial dashboard."""
from collections import defaultdict
from decimal import Decimal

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
                    flags.append({
                        'severity': 'warning',
                        'code': 'unallocated_fees',
                        'message': _('App commission entries of %s could not be assigned to one app.',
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
        methods = self.env['pos.payment.method']
        if 'pos.payment.method' in self.env:
            # Dashboard readers may lack POS ACLs; discovery is company-scoped after report access.
            methods = self.env['pos.payment.method'].sudo().with_context(active_test=False).search([
                ('company_id', '=', company.id),
            ])
        else:
            flags.append({
                'severity': 'info',
                'code': 'no_pos',
                'message': _('POS payment methods are not installed, so app sales were matched from receivable accounts only.'),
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
                'message': _('No app commission account was found (documented code %s, or an expense named commission).', COMMISSION_CODE),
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
            )
            receivables = Account.browse()
            for method in matched_methods:
                account = method.outstanding_account_id or method.receivable_account_id
                if account and company in account.company_ids:
                    receivables |= account
                elif not account:
                    flags.append({
                        'severity': 'warning',
                        'code': 'method_without_receivable',
                        'message': _('Payment method “%s” looks like %s but has no outstanding or receivable account.',
                                     method.display_name, name_ar),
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
                        'message': _('Documented receivable code %s for %s is not on this company.',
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
                        'message': _('No receivable account could be mapped for %s.', name_ar),
                    })

        # dashboard2 maps, when installed, are an explicit confirmation — never a guess.
        # If they disagree with the discovery above, flag the difference.
        flags.extend(self._delivery_app_dashboard2_flags(company, apps))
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
        for mapping in maps:
            key = mapping.channel_id.key
            if key == 'other_app':
                flags.append({
                    'severity': 'info',
                    'code': 'other_app_map',
                    'message': _('A dashboard map exists for an “other app” source (%s) and was not auto-classified.',
                                 mapping.display_name),
                })
                continue
            app = discovered.get(key)
            if mapping.source == 'pos_method' and mapping.pos_payment_method_id:
                if not app or mapping.pos_payment_method_id not in app['methods']:
                    flags.append({
                        'severity': 'warning',
                        'code': 'dashboard2_method_mismatch',
                        'message': _('Dashboard 2 maps payment method “%s” to %s, which this report did not attach from the method name or receivable.',
                                     mapping.pos_payment_method_id.display_name, mapping.channel_id.name),
                    })
            if mapping.source == 'account' and mapping.account_id:
                if not app or mapping.account_id not in app['receivables']:
                    flags.append({
                        'severity': 'warning',
                        'code': 'dashboard2_account_mismatch',
                        'message': _('Dashboard 2 maps account %s to %s, which this report did not attach from a documented code or name.',
                                     mapping.account_id.display_name, mapping.channel_id.name),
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
        if not receivable_to_app:
            return {}
        amounts = self._inclusive_typed_amounts(
            company, journal_ids, period, INCOME_TYPES,
            move_account_ids=receivable_to_app.keys(),
        )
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

        domain = [
            ('company_id', '=', company.id),
            ('parent_state', '=', 'posted'),
            ('date', '>=', period['_start']),
            ('date', '<=', period['_end']),
            ('account_id', 'in', list(receivable_to_app)),
            ('display_type', 'not in', ('line_section', 'line_note')),
        ]
        if journal_ids:
            domain.append(('journal_id', 'in', list(journal_ids)))
        lines = self.env['account.move.line'].with_context(active_test=False).search(domain)
        self._verify_links(lines)
        eligible_moves = set()
        for move in self._moves_for_lines(lines):
            if (not any(line.account_id.account_type in pnl_types for line in move.line_ids)
                    and any(line.account_id.account_type == 'asset_receivable' and line.credit > 0
                            and line.account_id.id not in receivable_to_app
                            for line in move.line_ids)):
                eligible_moves.add(move.id)
        for line in lines:
            if line.move_id.id in eligible_moves:
                amount = self._decimal(line.debit) - self._decimal(line.credit)
                if amount:
                    key = receivable_to_app[line.account_id.id]
                    totals[key] += amount
                    contrib[key].append((line, amount))
        return totals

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
        by_move = defaultdict(lambda: Decimal('0'))
        move_by_id = {}
        for line, amount in lines:
            move_by_id[line.move_id.id] = line.move_id
            by_move[line.move_id.id] += amount
        # Prefer the already VAT-inclusive analysis total via formatted value;
        # row amounts use line math plus any tax already baked into contrib.
        fmt = lambda amount: self._format_money(amount, currency)
        for move_id, amount in sorted(by_move.items(), key=lambda item: (move_by_id[item[0]].date, item[0])):
            move = move_by_id[move_id]
            rows.append({
                'key': move_id,
                'cells': {
                    'date': move.date.isoformat() if move.date else '',
                    'label': move.name or '',
                    'amount': fmt(amount),
                },
                'source': {'kind': 'channel_source', 'parent': dict(selector), 'move_id': move_id},
            })
        basis_text = (
            ('تاريخ الدفع الفعلي' if scope_info['basis'] == 'payment' else 'الأساس المحاسبي')
            if ar else
            ('Payment date' if scope_info['basis'] == 'payment' else 'Accrual')
        )
        return title, value, basis_text, columns, rows
