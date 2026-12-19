from collections import defaultdict
from datetime import date, timedelta
from io import BytesIO
from itertools import takewhile

import xlsxwriter
from dateutil.relativedelta import relativedelta
from odoo import api, fields, models
from odoo.exceptions import AccessError, ValidationError

ROLES = ('baseer_access_roles.group_owner', 'baseer_access_roles.group_accountant')
GOODS_TYPE = 'consu'
GOODS_LINE_DOMAIN = [('product_id.type', '=', GOODS_TYPE)]


class PurchasePriceMonitor(models.AbstractModel):
    _name = 'baseer.purchase.price.monitor'
    _description = 'Purchase price monitor service'

    def _check_access(self):
        """Restrict supplier prices to owners and accountants."""
        if not any(self.env.user.has_group(group) for group in ROLES):
            raise AccessError('لا تملك صلاحية مراقبة الأسعار')

    def _parse_params(self, params):
        """Validate company scope and the bounded report window."""
        self._check_access()
        params = params or {}
        if not isinstance(params, dict):
            raise ValidationError('معايير التقرير غير صالحة')
        search, category = params.get('search', ''), params.get('category_id', False)
        if (not isinstance(search, str) or len(search.strip()) > 100 or
                (category is not False and category is not None and
                 (type(category) is not int or category <= 0))):
            raise ValidationError('معايير التقرير غير صالحة')
        ids = [self.env.company.id]  # Accessing env.company validates the context.
        try:
            end = date.fromisoformat(
                params.get('date_to') or fields.Date.context_today(self).isoformat()
            )
            start = date.fromisoformat(
                params.get('date_from') or (end - timedelta(days=29)).isoformat()
            )
            threshold = float(params.get('threshold_pct', 5))
            lookback = int(params.get('lookback_days', 90))
        except (TypeError, ValueError, OverflowError):
            raise ValidationError('معايير التقرير غير صالحة')
        if (
            end < start
            or (end - start).days >= 366
            or threshold not in (3, 5, 10, 15)
            or not 1 <= lookback <= 180
        ):
            raise ValidationError('معايير التقرير خارج الحدود المسموحة')
        return ids, start, end, threshold, lookback

    @staticmethod
    def _average(lines):
        qty = sum(x['qty'] for x in lines)
        return sum(x['price'] * x['qty'] for x in lines) / qty if qty else None

    @staticmethod
    def _pct(price, base):
        return (price - base) / base * 100 if base else None

    def _historical_product_ids(self):
        """Find variants whose template has a historical prefix in any translation."""
        self.env['product.template'].flush_model(['name', 'type'])
        self.env['product.product'].flush_model(['product_tmpl_id'])
        self.env.cr.execute("""
            SELECT product.id
              FROM product_product AS product
              JOIN product_template AS template ON template.id = product.product_tmpl_id
             WHERE template.type = %s AND EXISTS (
                SELECT 1 FROM jsonb_each_text(template.name) AS translation(lang, name)
                 WHERE translation.name ~ '^[[:space:]]*تاريخ[يى]'
             )
        """, [GOODS_TYPE])
        return [row[0] for row in self.env.cr.fetchall()]

    def _collect_lines(self, ids, start, end, product_id=None, params=None, historical_ids=None):
        """Read posted bill lines once and normalize quantities with cached conversions."""
        domain = GOODS_LINE_DOMAIN + [
            ('company_id', 'in', ids),
            ('move_id.move_type', '=', 'in_invoice'),
            ('move_id.state', '=', 'posted'),
            ('display_type', '=', 'product'),
            ('product_id', '!=', False),
            ('product_id', 'not in', historical_ids if historical_ids is not None else self._historical_product_ids()),
            ('quantity', '>', 0),
            ('move_id.invoice_date', '>=', start - timedelta(days=180)),
            ('move_id.invoice_date', '<=', end),
        ]
        if product_id:
            domain.append(('product_id', '=', product_id))
        params = params or {}
        if params.get('search', '').strip():
            domain += ['|', ('product_id.name', 'ilike', params['search'].strip()),
                       ('product_id.default_code', 'ilike', params['search'].strip())]
        if params.get('category_id'):
            domain.append(('product_id.categ_id', 'child_of', params['category_id']))
        lines = (
            self.env['account.move.line']
            .sudo()
            .search_read(
                domain,
                ['company_id', 'product_id', 'product_uom_id', 'quantity', 'balance', 'move_id'],
                order='date, move_id, id',
            )
        )
        products = (
            self.env['product.product'].sudo().browse({line['product_id'][0] for line in lines})
        )
        moves = self.env['account.move'].sudo().browse({line['move_id'][0] for line in lines})
        uoms = (
            self.env['uom.uom']
            .sudo()
            .browse({line['product_uom_id'][0] for line in lines if line['product_uom_id']})
        )
        products_by_id = {product.id: product for product in products}
        moves_by_id = {move.id: move for move in moves}
        uoms_by_id = {uom.id: uom for uom in uoms}
        conversions = {}
        groups = defaultdict(list)
        excluded = defaultdict(list)
        for line in lines:
            product = products_by_id[line['product_id'][0]]
            uom_id = line['product_uom_id'][0] if line['product_uom_id'] else None
            key = (uom_id, product.uom_id.id)
            if key not in conversions:
                try:
                    uom = uoms_by_id.get(uom_id)
                    conversions[key] = (
                        uom._compute_quantity(1, product.uom_id, round=False)
                        if uom and uom._has_common_reference(product.uom_id)
                        else None
                    )
                except (ValueError, ZeroDivisionError):
                    conversions[key] = None
            factor = conversions[key]
            qty = line['quantity'] * factor if factor and factor > 0 else 0
            move = moves_by_id[line['move_id'][0]]
            if qty <= 0:
                if move.invoice_date >= start:
                    uom = uoms_by_id.get(uom_id)
                    excluded[(move.company_id.id, product.id)].append({
                        'date': move.invoice_date.isoformat(), 'ref': move.name,
                        'move_id': move.id, 'vendor': move.partner_id.commercial_partner_id.display_name,
                        'purchase_uom': uom.name if uom else '', 'uom': product.uom_id.name,
                        'quantity': line['quantity'],
                        'reason': ('وحدة الشراء (%s) لا تتحول إلى وحدة الصنف (%s)' %
                                   (uom.name, product.uom_id.name)) if uom else 'الفاتورة بدون وحدة قياس',
                    })
                continue
            partner = move.partner_id.commercial_partner_id
            company = move.company_id
            groups[(company.id, product.id)].append(
                {
                    'date': move.invoice_date,
                    'move_id': move.id,
                    'id': line['id'],
                    'ref': move.name,
                    'bill_ref': move.ref or '',
                    'purchase_qty': line['quantity'],
                    'purchase_uom': uoms_by_id[uom_id].name,
                    'purchase_uom_id': uom_id,
                    'uom_factor': factor,
                    'purchase_price': abs(line['balance']) / line['quantity'],
                    'category': product.categ_id.complete_name,
                    'vendor_id': partner.id,
                    'vendor': partner.display_name,
                    'qty': qty,
                    'price': abs(line['balance']) / qty,
                    '_amount': abs(line['balance']),
                    'product': product.display_name,
                    'template_id': product.product_tmpl_id.id,
                    'uom': product.uom_id.name,
                    'uom_id': product.uom_id.id,
                    'company': company.name,
                    'currency': company.currency_id.name,
                }
            )
        # A purchase is one product on one bill, including any free bonus lines.
        # Keep single-line prices untouched to preserve their existing precision.
        for key, entries in list(groups.items()):
            bills = defaultdict(list)
            for entry in entries:
                bills[entry['move_id']].append(entry)
            aggregated = []
            for bill_lines in bills.values():
                amount = sum(line['_amount'] for line in bill_lines)
                if amount <= 1e-9:
                    continue
                representative = min(
                    (line for line in bill_lines if line['_amount'] > 0),
                    key=lambda line: line['id'],
                ).copy()
                if len(bill_lines) > 1:
                    qty = sum(line['qty'] for line in bill_lines)
                    representative['qty'] = qty
                    representative['price'] = amount / qty
                    if len({line['purchase_uom_id'] for line in bill_lines}) == 1:
                        purchase_qty = sum(line['purchase_qty'] for line in bill_lines)
                        representative['purchase_qty'] = purchase_qty
                        representative['purchase_price'] = amount / purchase_qty
                    else:
                        # Mixed purchase units have no meaningful summed quantity.
                        representative.update(
                            purchase_qty=qty, purchase_price=amount / qty,
                            purchase_uom=representative['uom'],
                            purchase_uom_id=representative['uom_id'], uom_factor=1,
                        )
                representative.pop('_amount')
                aggregated.append(representative)
            groups[key] = aggregated
        return groups, excluded

    def _calculate(self, params, product_id=None, historical_ids=None):
        ids, start, end, threshold, lookback = self._parse_params(params)
        groups, excluded = self._collect_lines(ids, start, end, product_id, params, historical_ids)
        rows, vendor_changes = [], defaultdict(lambda: [0.0, 0.0])
        totals = defaultdict(lambda: [0.0, 0.0])
        for (company_id, pid), history in groups.items():
            history.sort(key=lambda x: (x['date'], x['move_id'], x['id']))
            period = [x for x in history if x['date'] >= start]
            if not period:
                continue
            for i, line in enumerate(history):
                if i and line['date'] >= start:
                    previous = history[i - 1]['price']
                    delta = (line['price'] - previous) * line['qty']
                    totals[line['currency']][0] += max(delta, 0)
                    totals[line['currency']][1] += max(-delta, 0)
                    change = self._pct(line['price'], previous)
                    if change is not None:
                        key = (company_id, line['vendor_id'], line['vendor'])
                        vendor_changes[key][0] += change * line['qty']
                        vendor_changes[key][1] += line['qty']
            row = self._build_item(company_id, pid, history, period, end, threshold, lookback)
            row['excluded'] = excluded[(company_id, pid)]
            row['excluded_lines'] = len(row['excluded'])
            rows.append(row)
        rows.sort(key=lambda r: (r['change'] is None, -(r['change'] or 0), r['product']))
        return {
            'rows': rows,
            'excluded': {'count': sum(map(len, excluded.values())),
                         'products': sum(bool(v) for v in excluded.values())},
            'count': len(rows),
            'vendors': self._vendor_ranking(vendor_changes),
            'kpis': self._kpis(rows, totals, threshold),
        }

    def _vendor_ranking(self, vendor_changes):
        """Rank vendors by quantity-weighted changes in the selected period."""
        vendors = [
            {
                'name': key[2],
                'change': value[0] / value[1],
            }
            for key, value in vendor_changes.items()
            if value[1]
        ]
        return sorted(vendors, key=lambda vendor: -vendor['change'])[:6]

    @staticmethod
    def _kpis(rows, totals, threshold):
        """Summarize price changes without mixing different currencies."""
        highest = next(
            (row for row in rows if row['change'] is not None and row['change'] > 0), None
        )
        single_currency = len({row['currency'] for row in rows}) <= 1
        return {
            'increased': sum(row['increased'] for row in rows),
            'sharp': sum(
                row['increased']
                and (row['change'] if row['change'] is not None else row['avg_change'] or 0)
                >= 3 * threshold
                for row in rows
            ),
            'highest': highest,
            'extra': sum(value[0] for value in totals.values()) if single_currency else None,
            'decreased': sum(row['decreased'] for row in rows),
            'saving': sum(value[1] for value in totals.values()) if single_currency else None,
            'opportunities': sum(row['opportunity'] for row in rows),
            'monthly_saving': (
                sum(row['monthly_saving'] for row in rows) if single_currency else None
            ),
        }

    def _build_item(self, company_id, pid, history, period, end, threshold, lookback):
        """Calculate one company and product's prices, suppliers, and history."""
        last = period[-1]
        idx = history.index(last)
        previous = history[idx - 1]['price'] if idx else None
        avg = self._average([x for x in history if x['date'] >= end - timedelta(days=89)])
        change = self._pct(last['price'], previous)
        avg_change = self._pct(last['price'], avg)
        increased = (change is not None and change >= threshold) or (
            avg_change is not None and avg_change >= threshold
        )
        decreased = not increased and change is not None and change <= -threshold
        grade = change if change is not None else avg_change
        if increased:
            status = (
                'ارتفاع حاد'
                if grade is not None and grade >= threshold * 4
                else 'ارتفاع' if grade is not None and grade >= threshold * 2 else 'ارتفاع بسيط'
            )
        else:
            status = 'انخفاض' if decreased else 'مستقر'
        monthly = []
        for offset in range(5, -1, -1):
            month = end.replace(day=1) - relativedelta(months=offset)
            monthly.append(
                self._average(
                    [x for x in history if month <= x['date'] < month + relativedelta(months=1)]
                )
            )
        recent = [x for x in history if x['date'] >= end - timedelta(days=lookback - 1)]
        latest = {x['vendor_id']: x for x in recent if x['vendor_id']}
        best = min(latest.values(), key=lambda x: (x['price'], x['vendor_id'])) if latest else None
        opportunity = bool(
            best
            and last['vendor_id'] != best['vendor_id']
            and last['price'] > best['price'] * 1.005
        )
        diff = last['price'] - best['price'] if opportunity else 0
        window = [x for x in history if x['date'] >= end - timedelta(days=29)]
        rises = [i for i in range(1, len(window)) if window[i]['price'] > window[i - 1]['price']]
        repeated = len(rises) >= 3
        # Prefer the beginning of the run ending at the latest purchase. If the
        # qualifying rises are interrupted, show the first rise in the window.
        run_start = len(window) - 1
        while run_start > 0 and window[run_start]['price'] > window[run_start - 1]['price']:
            run_start -= 1
        if repeated and len(window) - 1 - run_start < 3:
            run_start = rises[0] - 1
        repeated_start = window[run_start]['price'] if repeated else None
        six_start = end.replace(day=1) - relativedelta(months=5)
        six = [x for x in history if x['date'] >= six_start]
        suppliers = []
        for vendor_id in latest:
            vendor_lines = [x for x in recent if x['vendor_id'] == vendor_id]
            vendor_last = vendor_lines[-1]
            suppliers.append(
                {
                    'id': vendor_id,
                    'name': vendor_last['vendor'],
                    'price': vendor_last['price'],
                    'avg': self._average(vendor_lines),
                    'count': len(vendor_lines),
                    'date': vendor_last['date'].isoformat(),
                    'change': self._pct(vendor_last['price'], best['price']),
                    'current': vendor_id == last['vendor_id'],
                    'best': vendor_id == best['vendor_id'],
                }
            )
        suppliers.sort(key=lambda x: x['price'])
        row = dict(
            company_id=company_id,
            product_id=pid,
            product=last['product'],
            category=last['category'],
            company=last['company'],
            currency=last['currency'],
            uom=last['uom'],
            uom_id=last['uom_id'],
            template_id=last['template_id'],
            vendor=last['vendor'],
            vendor_id=last['vendor_id'],
            last=last['price'],
            previous=previous,
            avg=avg,
            change=change,
            avg_change=avg_change,
            increased=increased,
            decreased=decreased,
            status=status,
            monthly=monthly,
            best=best['vendor'] if best else None,
            best_price=best['price'] if best else None,
            best_id=best['vendor_id'] if best else None,
            opportunity=opportunity,
            diff=diff,
            monthly_saving=diff * sum(x['qty'] for x in recent) / (lookback / 30),
            repeated=repeated,
            repeated_start=repeated_start,
            ref=last['ref'],
            date=last['date'].isoformat(),
            lowest=min((x['price'] for x in six), default=None),
            expensive_count=len(
                list(takewhile(lambda x: x['vendor_id'] == last['vendor_id'], reversed(recent)))
            ),
            suppliers=suppliers,
            history=[
                dict(
                    date=x['date'].isoformat(),
                    ref=x['ref'],
                    move_id=x['move_id'], bill_ref=x['bill_ref'],
                    purchase_qty=x['purchase_qty'], purchase_uom=x['purchase_uom'],
                    purchase_uom_id=x['purchase_uom_id'],
                    uom_factor=x['uom_factor'], purchase_price=x['purchase_price'],
                    vendor=x['vendor'],
                    qty=x['qty'],
                    price=x['price'],
                    difference=x['price'] - best['price'] if best else None,
                )
                for x in reversed(six[-50:])
            ],
        )
        row['mixed_uom'] = len({x['purchase_uom_id'] for x in six[-50:]}) > 1
        row['highest_six'] = max((x['price'] for x in six), default=None)
        row['analysis'] = self._analysis(row, six)
        row['best_date'] = best['date'].isoformat() if best else None
        row['banner'] = self._banner(row)
        return row

    def _analysis(self, row, history):
        """Describe the actual six-month range, largest jump and lowest vendor."""
        if not history:
            return ''
        lowest = min(history, key=lambda line: line['price'])
        text = 'خلال 6 شهور تراوح السعر بين %.2f و%.2f ر.س.' % (
            lowest['price'], row['highest_six'],
        )
        jumps = [
            (self._pct(line['price'], previous['price']), line)
            for previous, line in zip(history, history[1:])
            if previous['price'] and line['price'] > previous['price']
        ]
        if jumps:
            change, line = max(jumps, key=lambda jump: jump[0])
            text += ' أكبر ارتفاع كان في شهر %s بنسبة %.1f٪ عند الشراء من %s.' % (
                line['date'].strftime('%Y-%m'), change, line['vendor'],
            )
        if lowest['vendor_id'] == row['best_id']:
            text += ' أقل سعر خلال الفترة كان لدى %s، وهو الأرخص حالياً.' % lowest['vendor']
        else:
            text += ' أقل سعر خلال الفترة كان لدى %s، والأرخص حالياً هو %s.' % (
                lowest['vendor'], row['best'] or 'غير متاح',
            )
        return text

    @staticmethod
    def _banner(row):
        """Explain a supplier opportunity using recent consecutive purchases."""
        if not row['opportunity']:
            return ''
        return (
            '⚠️ تنبيه: ما تم الشراء من أفضل مورد. آخر %s مشتريات كانت من %s بـ %.2f، '
            'مع إن المورد %s اشترينا منه قبل بـ %.2f (آخر مرة %s). '
            'الفرق %.2f ر.س للوحدة، يعني تقريباً %.2f ر.س شهرياً.'
            % (
                row['expensive_count'],
                row['vendor'],
                row['last'],
                row['best'],
                row['best_price'],
                row['best_date'],
                row['diff'],
                row['monthly_saving'],
            )
        )

    @staticmethod
    def _alerts(rows, kpis):
        """Return a severity-ordered, bounded list of deterministic alerts."""
        alerts = []
        for row in rows:
            common = {
                'company_id': row['company_id'],
                'product_id': row['product_id'],
                'meta': '%s · %s' % (row['ref'], row['date']),
            }
            if row['status'] == 'ارتفاع حاد' and row['last'] >= row['highest_six']:
                alerts.append(
                    dict(
                        common,
                        type='sharp',
                        title='🔴 %s ارتفع %.1f٪' % (row['product'], row['change'] or 0),
                        text='أعلى سعر خلال 6 شهور، والمورد %s يبيعه بـ %.2f'
                        % (row['best'] or '—', row['best_price'] or 0),
                    )
                )
            if row['opportunity']:
                alerts.append(
                    dict(
                        common,
                        type='savings',
                        title='💰 فرصة توفير: %s' % row['product'],
                        text='آخر شراء من %s بـ %.2f، والمورد %s اشترينا منه قبل بـ %.2f'
                        % (row['vendor'], row['last'], row['best'], row['best_price']),
                        meta='الموظف ما اشترى من المورد الأرخص · %s · %s'
                        % (row['ref'], row['date']),
                    )
                )
            if row['repeated']:
                alerts.append(
                    dict(
                        common,
                        type='repeated',
                        title='🟠 %s ارتفع 3 مرات خلال شهر' % row['product'],
                        text='%.2f → %.2f ر.س' % (row['repeated_start'], row['last']),
                    )
                )
        if kpis['monthly_saving'] and rows:
            biggest = max(rows, key=lambda row: row['monthly_saving'])
            alerts.append(
                {
                    'type': 'total',
                    'title': '💡 توفير مقترح: %.2f ر.س شهرياً' % kpis['monthly_saving'],
                    'text': 'أكبر فرصة: %s' % biggest['product'],
                    'meta': '',
                    'company_id': biggest['company_id'],
                    'product_id': biggest['product_id'],
                }
            )
        order = {'sharp': 0, 'savings': 1, 'repeated': 2, 'total': 3}
        return sorted(alerts, key=lambda alert: order[alert['type']])[:8]

    @api.model
    def dashboard(self, params=None):
        ids, start, end, _threshold, _lookback = self._parse_params(params)
        historical_ids = self._historical_product_ids()
        domain = GOODS_LINE_DOMAIN + [('company_id', 'in', ids), ('move_id.move_type', '=', 'in_invoice'),
                  ('move_id.state', '=', 'posted'), ('display_type', '=', 'product'),
                  ('product_id', '!=', False),
                  ('product_id', 'not in', historical_ids),
                  ('move_id.invoice_date', '>=', start - timedelta(days=180)),
                  ('move_id.invoice_date', '<=', end)]
        grouped = self.env['account.move.line'].sudo()._read_group(domain, ['product_id'])
        categories = self.env['product.product'].sudo().browse([p.id for (p,) in grouped]).mapped('categ_id')
        ancestors = self.env['product.category'].sudo().search([('id', 'parent_of', categories.ids)]) if categories else categories
        result = self._calculate(params, historical_ids=historical_ids)
        result['categories'] = sorted([{'id': c.id, 'name': c.complete_name} for c in ancestors], key=lambda c: c['name'])
        result['alerts'] = self._alerts(result['rows'], result['kpis'])
        result['rows'] = result['rows'][:200]
        return result

    @api.model
    def detail(self, product_id, params=None):
        params = {k: v for k, v in (params or {}).items() if k not in ('search', 'category_id')}
        rows = self._calculate(params, product_id)['rows']
        return rows[0] if rows else False

    @api.model
    def notify_manager(self, product_id, params=None):
        row = self.detail(product_id, params)
        company_id = self.env.company.id
        if not row:
            raise ValidationError('لا توجد مشتريات للصنف في الفترة')
        summary = 'مراقبة سعر الشراء: %s · %s (#%s)' % (row['product'], row['company'], company_id)
        template = self.env['product.template'].browse(row['template_id'])
        template.check_access('read')
        activity = self.env['mail.activity'].sudo()
        model_id = self.env['ir.model']._get_id('product.template')
        if activity.search_count(
            [
                ('res_model_id', '=', model_id),
                ('res_id', '=', template.id),
                ('summary', '=', summary),
            ]
        ):
            return 'already'
        note = (
            'آخر سعر قبل الضريبة %.2f، المورد %s، أفضل مورد %s بسعر %.2f، التوفير الشهري المتوقع %.2f.'
            % (
                row['last'],
                row['vendor'],
                row['best'] or '—',
                row['best_price'] or 0,
                row['monthly_saving'],
            )
        )
        group = self.env.ref('baseer_access_roles.group_owner')
        users = group.all_user_ids.filtered(
            lambda u: u.active and not u.share and company_id in u.company_ids.ids
        )
        # The note is an authorized report action; product write is not required.
        template.sudo().message_post(
            body=note, subtype_xmlid='mail.mt_note', partner_ids=[], notify_skip_followers=True
        )
        for user in users or self.env.user:
            activity.with_context(
                mail_activity_quick_update=True,
                mail_notify_force_send=False,
                mail_create_nosubscribe=True,
            ).create(
                {
                    'res_model_id': model_id,
                    'res_id': template.id,
                    'activity_type_id': self.env.ref('mail.mail_activity_data_todo').id,
                    'user_id': user.id,
                    'summary': summary,
                    'note': note,
                }
            )
        return 'created'

    @api.model
    def export_xlsx(self, params=None, product_id=None):
        """Export the same scoped data as the dashboard and item detail."""
        if product_id:
            params = {k: v for k, v in (params or {}).items() if k not in ('search', 'category_id')}
        _ids, start, end, threshold, _lookback = self._parse_params(params)
        data = self._calculate(params, product_id)
        output = BytesIO()
        workbook = xlsxwriter.Workbook(
            output,
            {
                'in_memory': True,
                'strings_to_formulas': False,
                'strings_to_urls': False,
            },
        )
        header = workbook.add_format({'bold': True, 'bg_color': '#714B67', 'font_color': 'white'})
        number = workbook.add_format({'num_format': '#,##0.00'})

        def write_table(sheet, start_row, entries, columns):
            for col, (label, _key) in enumerate(columns):
                sheet.write(start_row, col, label, header)
            for offset, entry in enumerate(entries, 1):
                for col, (_label, key) in enumerate(columns):
                    value = entry.get(key)
                    if value is not None:
                        sheet.write(
                            start_row + offset,
                            col,
                            value,
                            number if isinstance(value, (int, float)) else None,
                        )
            sheet.freeze_panes(start_row + 1, 0)
            sheet.autofilter(start_row, 0, start_row + len(entries), len(columns) - 1)

        sheet = workbook.add_worksheet('الملخص')
        sheet.right_to_left()
        sheet.set_column(0, 22, 20)
        sheet.write(0, 0, 'مراقبة أسعار المشتريات', header)
        sheet.write(
            1, 0, 'الفترة: %s إلى %s · الحد: %s%%' % (start, end, threshold)
        )
        labels = [
            ('increased', 'أصناف مرتفعة'),
            ('extra', 'زيادة التكلفة'),
            ('decreased', 'أصناف منخفضة'),
            ('saving', 'توفير الانخفاض'),
            ('opportunities', 'فرص التوفير'),
            ('monthly_saving', 'التوفير الشهري'),
        ]
        for index, (key, label) in enumerate(labels if not product_id else [], 3):
            sheet.write(index, 0, label, header)
            value = data['kpis'][key]
            if value is not None:
                sheet.write_number(index, 1, value, number)
        columns = [
            ('الصنف', 'product'),
            ('الفئة', 'category'),
            ('المورد', 'vendor'),
            ('العملة', 'currency'),
            ('آخر سعر قبل الضريبة', 'last'),
            ('السعر السابق', 'previous'),
            ('متوسط 3 أشهر', 'avg'),
            ('التغير %', 'change'),
        ]
        for index in range(6):
            key = 'month_%s' % index
            columns.append(('الشهر %s' % (index + 1), key))
            for row in data['rows']:
                row[key] = row['monthly'][index]
        columns += [
            ('أفضل مورد', 'best'),
            ('سعره', 'best_price'),
            ('توفير للوحدة', 'diff'),
            ('توفير شهري', 'monthly_saving'),
            ('الحالة', 'status'),
        ]
        if product_id and data['rows']:
            row = data['rows'][0]
            item_kpis = [
                ('آخر سعر قبل الضريبة', row['last'], row['vendor']),
                ('السعر السابق', row['previous'], None),
                ('متوسط 3 أشهر', row['avg'], None),
                ('أقل سعر في 6 أشهر', row['lowest'], None),
                ('أفضل مورد', row['best_price'], row['best']),
            ]
            for index, (label, value, vendor) in enumerate(item_kpis, 3):
                sheet.write(index, 0, label, header)
                if value is not None:
                    sheet.write_number(index, 1, value, number)
                if vendor:
                    sheet.write(index, 2, vendor)
            sheet.write(10, 0, 'التحليل', header)
            sheet.write(10, 1, row['analysis'])
            sheet.write(11, 0, 'فرصة التوفير', header)
            sheet.write(11, 1, row['banner'])
        write_table(sheet, 13, data['rows'], columns)
        if product_id and data['rows']:
            row = data['rows'][0]
            supplier_columns = [
                ('المورد', 'name'),
                ('آخر سعر', 'price'),
                ('المتوسط', 'avg'),
                ('عدد المشتريات', 'count'),
                ('التاريخ', 'date'),
            ]
            history_columns = [
                ('التاريخ', 'date'),
                ('الفاتورة', 'ref'),
                ('معرّف الفاتورة', 'move_id_text'),
                ('وحدة الشراء', 'purchase_uom'),
                ('الكمية بوحدة الشراء', 'purchase_qty'),
                ('السعر لكل وحدة الشراء', 'purchase_price'),
                ('المورد', 'vendor'),
                ('الكمية', 'qty'),
                ('السعر', 'price'),
                ('الفرق', 'difference'),
            ]
            for entry in row['history']:
                entry['move_id_text'] = str(entry['move_id'])
            for title, entries, cols in [
                ('الموردون', row['suppliers'], supplier_columns),
                ('السجل', row['history'], history_columns),
            ]:
                ws = workbook.add_worksheet(title)
                ws.right_to_left()
                ws.set_column(0, len(cols), 22)
                write_table(ws, 0, entries, cols)
                if title == 'السجل':
                    total_row = len(entries) + 2
                    ws.write(total_row, 0, 'الإجمالي', header)
                    ws.write_number(total_row, 7, sum(line['qty'] for line in entries), number)
                    ws.write_number(
                        total_row, 8, sum(line['qty'] * line['price'] for line in entries), number
                    )
        if product_id and data['rows'] and data['rows'][0]['excluded']:
            ws = workbook.add_worksheet('مستبعد')
            ws.right_to_left()
            ws.set_column(0, 7, 24)
            write_table(ws, 0, data['rows'][0]['excluded'], [
                ('التاريخ', 'date'), ('الفاتورة', 'ref'), ('المورد', 'vendor'),
                ('وحدة الشراء', 'purchase_uom'), ('وحدة الصنف', 'uom'),
                ('الكمية', 'quantity'), ('السبب', 'reason')])
        workbook.close()
        return output.getvalue()
