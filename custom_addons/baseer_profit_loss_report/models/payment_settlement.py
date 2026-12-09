"""Payment-basis allocations and outstanding document balances for P&L."""

from datetime import date
from decimal import Decimal

from odoo import _, api, models
from odoo.exceptions import ValidationError
from odoo.fields import Domain

from .profit_loss import (
    PARTNER_SETTLEMENT_TYPES,
    SECTION_KEYS,
    UNPAID_CUSTOMER_KEY,
    UNPAID_VENDOR_KEY,
)


class ProfitLossPaymentSettlement(models.AbstractModel):
    _inherit = 'baseer.profit.loss.report'

    @staticmethod
    def _payment_scope(period, extra_domain=None):
        if period.get('_basis') != 'payment':
            return None
        scope = {
            'company': period['_company'],
            'start': period['_start'],
            'end': period['_end'],
            'journal_ids': period['_journal_ids'],
        }
        if extra_domain is not None:
            scope['extra_domain'] = extra_domain
        return scope

    @api.model
    def _custody_account_ids(self, company):
        ids = set()
        for field_name in (
            'baseer_procurement_representative_petty_cash_account_id',
            'baseer_procurement_custody_account_id',
        ):
            if field_name in company._fields:
                account = company[field_name]
                if account:
                    account.check_access('read')
                    ids.add(account.id)
        return frozenset(ids)

    @staticmethod
    def _is_tax_line(line):
        return bool(
            line.display_type == 'tax'
            or line.tax_line_id
            or line.tax_repartition_line_id
            or (line.tax_tag_ids and line.account_id.internal_group == 'liability')
        )

    def _payroll_journal_id(self, company):
        """Return the company payroll distribution journal, if configured.

        Payroll journal entries (BPAY) are recognized on their accounting date
        even under payment basis. The field lives on res.company when
        baseer_payroll is installed; this module does not depend on it.
        """
        if 'baseer_payroll_journal_id' not in company._fields:
            return False
        journal = company.baseer_payroll_journal_id
        return journal.id if journal else False

    def _is_payroll_distribution_move(self, move, payroll_journal_id):
        return bool(payroll_journal_id and move.journal_id.id == payroll_journal_id)

    @classmethod
    def _classify_move_lines(cls, move_lines, custody_ids):
        """Classify a move with P&L lines into Type B (partner AR/AP), A (liquidity), or D (non-cash)."""
        non_pnl = [
            line for line in move_lines
            if line.account_id
            and line.display_type not in ('line_section', 'line_note')
            and line.account_id.account_type not in SECTION_KEYS
            and not cls._is_tax_line(line)
        ]
        settlement_lines = [
            line for line in non_pnl
            if line.account_id.account_type in PARTNER_SETTLEMENT_TYPES
            and line.account_id.id not in custody_ids
        ]
        if settlement_lines:
            return 'B', settlement_lines
        if any(
            line.account_id.account_type == 'asset_cash' or line.account_id.id in custody_ids
            for line in non_pnl
        ):
            return 'A', []
        return 'D', []

    @staticmethod
    def _partial_recognition_date(partial, counterpart):
        dates = [
            partial.max_date,
            partial.debit_move_id.date,
            partial.credit_move_id.date,
            counterpart.move_id.date,
        ]
        payment = (
            (counterpart.payment_id if 'payment_id' in counterpart._fields else False)
            or (counterpart.move_id.origin_payment_id
                if 'origin_payment_id' in counterpart.move_id._fields else False)
        )
        if payment and payment.date:
            dates.append(payment.date)
        valid = [value for value in dates if value]
        return max(valid) if valid else None

    @api.model
    def _batch_partials_for_lines(self, company, line_ids):
        by_line = {}
        unique_ids = sorted(set(line_ids))
        if not unique_ids:
            return by_line
        Partial = self.env['account.partial.reconcile']
        Partial.browse().check_access('read')
        seen_partials = Partial.browse()
        for offset in range(0, len(unique_ids), self.SECURITY_BATCH):
            chunk = unique_ids[offset:offset + self.SECURITY_BATCH]
            seen_partials |= Partial.search([
                ('company_id', '=', company.id),
                '|', ('debit_move_id', 'in', chunk),
                ('credit_move_id', 'in', chunk),
            ])
        if not seen_partials:
            return by_line
        seen_partials.check_access('read')
        amls = seen_partials.mapped('debit_move_id') | seen_partials.mapped('credit_move_id')
        amls.check_access('read')
        moves = amls.mapped('move_id')
        moves.check_access('read')
        payments = self.env['account.payment']
        if 'origin_payment_id' in moves._fields:
            payments |= moves.mapped('origin_payment_id')
        if 'payment_id' in amls._fields:
            payments |= amls.mapped('payment_id')
        if payments:
            payments.check_access('read')
        line_id_set = set(unique_ids)
        for partial in seen_partials:
            debit_line = partial.debit_move_id
            credit_line = partial.credit_move_id
            if debit_line.id in line_id_set:
                by_line.setdefault(debit_line.id, []).append((partial, credit_line))
            if credit_line.id in line_id_set:
                by_line.setdefault(credit_line.id, []).append((partial, debit_line))
        return by_line

    @api.model
    def _type_b_paid_ratio(self, move, settlement_lines, partials_by_line, start, end):
        ar_ap_total = sum(
            (abs(self._decimal(line.balance)) for line in settlement_lines),
            Decimal('0'),
        )
        if ar_ap_total <= 0:
            return Decimal('0'), Decimal('1')
        paid = Decimal('0')
        seen_ids = set()
        for sl in settlement_lines:
            for partial, counterpart in partials_by_line.get(sl.id, ()):
                if partial.id in seen_ids:
                    continue
                if counterpart.move_id == move or counterpart.move_id.state != 'posted':
                    continue
                rec_date = self._partial_recognition_date(partial, counterpart)
                if rec_date and start <= rec_date <= end:
                    seen_ids.add(partial.id)
                    paid += self._decimal(partial.amount)
        if paid <= 0:
            return Decimal('0'), Decimal('1')
        return paid, ar_ap_total

    @api.model
    def _candidate_settled_move_ids(self, company, start, end):
        """Identity-only census of moves with AR/AP reconciliations near [start, end]."""
        self.env['account.partial.reconcile'].flush_model([
            'company_id', 'max_date', 'debit_move_id', 'credit_move_id',
        ])
        self.env['account.move.line'].flush_model(['date', 'move_id', 'account_id'])
        move_flush = ['date', 'state', 'company_id']
        origin_stored = (
            'origin_payment_id' in self.env['account.move']._fields
            and self.env['account.move']._fields['origin_payment_id'].store
        )
        payment_date_stored = (
            'date' in self.env['account.payment']._fields
            and self.env['account.payment']._fields['date'].store
        )
        if origin_stored:
            move_flush.append('origin_payment_id')
        self.env['account.move'].flush_model(move_flush)
        if origin_stored and payment_date_stored:
            self.env['account.payment'].flush_model(['date', 'move_id', 'company_id'])
            self.env.cr.execute('''
                WITH matched AS (
                    SELECT d.move_id AS dm_id, c.move_id AS cm_id
                    FROM account_partial_reconcile p
                    JOIN account_move_line d ON d.id = p.debit_move_id
                    JOIN account_move_line c ON c.id = p.credit_move_id
                    JOIN account_account a ON a.id = d.account_id
                    JOIN account_move dm ON dm.id = d.move_id
                    JOIN account_move cm ON cm.id = c.move_id
                    LEFT JOIN account_payment dp ON dp.id = dm.origin_payment_id
                    LEFT JOIN account_payment cp ON cp.id = cm.origin_payment_id
                    WHERE p.company_id = %s
                      AND a.account_type IN ('asset_receivable', 'liability_payable')
                      AND (
                          (p.max_date >= %s AND p.max_date <= %s)
                          OR (d.date >= %s AND d.date <= %s)
                          OR (c.date >= %s AND c.date <= %s)
                          OR (dm.date >= %s AND dm.date <= %s)
                          OR (cm.date >= %s AND cm.date <= %s)
                          OR (dp.date >= %s AND dp.date <= %s)
                          OR (cp.date >= %s AND cp.date <= %s)
                      )
                )
                SELECT dm_id FROM matched
                UNION
                SELECT cm_id FROM matched
            ''', [
                company.id,
                start, end, start, end, start, end,
                start, end, start, end, start, end, start, end,
            ])
        else:
            self.env.cr.execute('''
                WITH matched AS (
                    SELECT d.move_id AS dm_id, c.move_id AS cm_id
                    FROM account_partial_reconcile p
                    JOIN account_move_line d ON d.id = p.debit_move_id
                    JOIN account_move_line c ON c.id = p.credit_move_id
                    JOIN account_account a ON a.id = d.account_id
                    JOIN account_move dm ON dm.id = d.move_id
                    JOIN account_move cm ON cm.id = c.move_id
                    WHERE p.company_id = %s
                      AND a.account_type IN ('asset_receivable', 'liability_payable')
                      AND (
                          (p.max_date >= %s AND p.max_date <= %s)
                          OR (d.date >= %s AND d.date <= %s)
                          OR (c.date >= %s AND c.date <= %s)
                          OR (dm.date >= %s AND dm.date <= %s)
                          OR (cm.date >= %s AND cm.date <= %s)
                      )
                )
                SELECT dm_id FROM matched
                UNION
                SELECT cm_id FROM matched
            ''', [
                company.id,
                start, end, start, end, start, end, start, end, start, end,
            ])
        return {row[0] for row in self.env.cr.fetchall() if row[0]}

    @api.model
    def _candidate_later_settled_line_ids(self, company, as_of_date, account_type):
        """Identity-only census of AR/AP lines reconciled after as_of_date."""
        self.env['account.partial.reconcile'].flush_model([
            'company_id', 'max_date', 'debit_move_id', 'credit_move_id',
        ])
        self.env['account.move.line'].flush_model(['date', 'move_id', 'account_id'])
        move_flush = ['date', 'state', 'company_id']
        origin_stored = (
            'origin_payment_id' in self.env['account.move']._fields
            and self.env['account.move']._fields['origin_payment_id'].store
        )
        payment_date_stored = (
            'date' in self.env['account.payment']._fields
            and self.env['account.payment']._fields['date'].store
        )
        if origin_stored:
            move_flush.append('origin_payment_id')
        self.env['account.move'].flush_model(move_flush)
        if origin_stored and payment_date_stored:
            self.env['account.payment'].flush_model(['date', 'move_id', 'company_id'])
            self.env.cr.execute('''
                WITH matched AS (
                    SELECT p.debit_move_id AS d_id, p.credit_move_id AS c_id
                    FROM account_partial_reconcile p
                    JOIN account_move_line d ON d.id = p.debit_move_id
                    JOIN account_move_line c ON c.id = p.credit_move_id
                    JOIN account_account a ON a.id = d.account_id
                    JOIN account_move dm ON dm.id = d.move_id
                    JOIN account_move cm ON cm.id = c.move_id
                    LEFT JOIN account_payment dp ON dp.id = dm.origin_payment_id
                    LEFT JOIN account_payment cp ON cp.id = cm.origin_payment_id
                    WHERE p.company_id = %s
                      AND a.account_type = %s
                      AND (
                          p.max_date > %s
                          OR d.date > %s
                          OR c.date > %s
                          OR dm.date > %s
                          OR cm.date > %s
                          OR dp.date > %s
                          OR cp.date > %s
                      )
                )
                SELECT d_id FROM matched
                UNION
                SELECT c_id FROM matched
            ''', [
                company.id, account_type,
                as_of_date, as_of_date, as_of_date,
                as_of_date, as_of_date, as_of_date, as_of_date,
            ])
        else:
            self.env.cr.execute('''
                WITH matched AS (
                    SELECT p.debit_move_id AS d_id, p.credit_move_id AS c_id
                    FROM account_partial_reconcile p
                    JOIN account_move_line d ON d.id = p.debit_move_id
                    JOIN account_move_line c ON c.id = p.credit_move_id
                    JOIN account_account a ON a.id = d.account_id
                    JOIN account_move dm ON dm.id = d.move_id
                    JOIN account_move cm ON cm.id = c.move_id
                    WHERE p.company_id = %s
                      AND a.account_type = %s
                      AND (
                          p.max_date > %s
                          OR d.date > %s
                          OR c.date > %s
                          OR dm.date > %s
                          OR cm.date > %s
                      )
                )
                SELECT d_id FROM matched
                UNION
                SELECT c_id FROM matched
            ''', [
                company.id, account_type,
                as_of_date, as_of_date, as_of_date, as_of_date, as_of_date,
            ])
        return {row[0] for row in self.env.cr.fetchall() if row[0]}

    def _derive_payment_allocations(self, full, extra_domain):
        """Restrict one unfiltered allocation result to ``extra_domain``."""
        AML = self.env['account.move.line'].with_context(active_test=False)
        candidates = full['candidate_lines'].filtered_domain(extra_domain)
        keep = set(candidates.ids)
        move_ids = set(candidates.mapped('move_id').ids)
        line_ratios = [(line, ratio) for line, ratio in full['line_ratios'] if line.id in keep]
        return {
            'lines': AML.browse([line.id for line, _ratio in line_ratios]),
            'line_ratios': line_ratios,
            'ratio_by_line_id': {line.id: ratio for line, ratio in line_ratios},
            'ratio_by_move_id': {
                move_id: ratio for move_id, ratio in full['ratio_by_move_id'].items()
                if move_id in move_ids
            },
            'candidate_lines': candidates,
        }

    def _shared_payment_adjustments(self, company, start, end, journal_ids, alloc):
        """Scaled VAT additions for ``alloc['lines']`` from one pass shared by the request.

        Tax proof is per entry and per account, and report subsets are whole
        accounts, so proving every contributing line once and slicing it gives
        the same additions as proving each slice separately.
        """
        cache = self.env.context.get('_baseer_pl_payment_alloc')
        key = ('inclusive_adjustments', company.id, start, end, tuple(journal_ids or ()))
        scaled_all = cache.get(key) if cache is not None else None
        if scaled_all is None and self.env.context.get('_baseer_pl_alloc_direct'):
            if not alloc['lines']:
                return {}
            raw = self._inclusive_adjustments(Domain('id', 'in', alloc['lines'].ids))
            currency = company.currency_id
            ratio_by_line = alloc['ratio_by_line_id']
            result = {}
            for line, delta in raw.items():
                num, den = ratio_by_line.get(line.id, (Decimal('1'), Decimal('1')))
                scaled = self._scale_amount(delta, num, den, currency)
                if scaled:
                    result[line] = scaled
            return result
        if scaled_all is None:
            full = self._collect_payment_allocations(company, start, end, journal_ids)
            scaled_all = {}
            if full['lines']:
                raw = self._inclusive_adjustments(Domain('id', 'in', full['lines'].ids))
                currency = company.currency_id
                for line, delta in raw.items():
                    num, den = full['ratio_by_line_id'].get(line.id, (Decimal('1'), Decimal('1')))
                    scaled = self._scale_amount(delta, num, den, currency)
                    if scaled:
                        scaled_all[line] = scaled
            if cache is not None:
                cache[key] = scaled_all
        keep = set(alloc['lines'].ids)
        return {line: delta for line, delta in scaled_all.items() if line.id in keep}

    def _with_payment_alloc_cache(self):
        """Reuse payment allocations only within this request, not across the cursor."""
        if self.env.context.get('_baseer_pl_payment_alloc') is None:
            return self.with_context(_baseer_pl_payment_alloc={})
        return self

    @api.model
    def _collect_payment_allocations(self, company, start, end, journal_ids, extra_domain=None,
                                     derive=False):
        """Return verified P&L lines and pro-rata (numerator, denominator) ratios for payment basis.

        ``derive=True`` (report screens only) answers an ``extra_domain`` from one
        unfiltered pass shared by the whole request. Move recognition is decided
        from all lines of the move, so filtering the contributing lines of that
        pass gives exactly the same lines and ratios as a filtered search, without
        repeating the settlement and classification work for every section.
        """
        cache = self.env.context.get('_baseer_pl_payment_alloc')
        journal_key = tuple(journal_ids or ())
        cache_key = (
            company.id, start, end, journal_key,
            repr(extra_domain) if extra_domain is not None else None,
        )
        if derive and extra_domain is not None and cache is not None:
            if cache_key in cache:
                return cache[cache_key]
            unfiltered_key = (company.id, start, end, journal_key, None)
            if not (self.env.context.get('_baseer_pl_alloc_direct') and unfiltered_key not in cache):
                full = self._collect_payment_allocations(company, start, end, journal_ids)
                return self._derive_payment_allocations(full, extra_domain)
        if cache is not None and cache_key in cache:
            return cache[cache_key]
        AML = self.env['account.move.line'].with_context(active_test=False)
        base_pnl = (
            Domain('company_id', '=', company.id)
            & Domain('parent_state', '=', 'posted')
            & Domain('account_id.account_type', 'in', list(SECTION_KEYS))
            & Domain('display_type', 'not in', ['line_section', 'line_note'])
        )
        if journal_ids:
            base_pnl &= Domain('journal_id', 'in', journal_ids)
        if extra_domain is not None:
            base_pnl &= extra_domain

        def search_verified(dom):
            found = AML.browse()
            cursor = 0
            while True:
                batch = AML.search(dom & Domain('id', '>', cursor),
                                   order='id', limit=self.SECURITY_BATCH)
                if not batch:
                    break
                self._verify_links(batch)
                found |= batch
                cursor = batch[-1].id
                if len(batch) < self.SECURITY_BATCH:
                    break
            return found

        in_period = search_verified(base_pnl & Domain('date', '>=', start) & Domain('date', '<=', end))
        settled_move_ids = self._candidate_settled_move_ids(company, start, end)
        extra_move_ids = sorted(settled_move_ids - set(in_period.mapped('move_id').ids))
        settled = AML.browse()
        for offset in range(0, len(extra_move_ids), self.SECURITY_BATCH):
            chunk = extra_move_ids[offset:offset + self.SECURITY_BATCH]
            settled |= search_verified(base_pnl & Domain('move_id', 'in', chunk))
        candidate_lines = in_period | settled
        if not candidate_lines:
            result = {
                'lines': AML.browse(),
                'line_ratios': [],
                'ratio_by_line_id': {},
                'ratio_by_move_id': {},
                'candidate_lines': AML.browse(),
            }
            if cache is not None:
                cache[cache_key] = result
            return result

        candidate_moves = candidate_lines.mapped('move_id')
        all_move_lines = AML.browse()
        move_id_list = sorted(candidate_moves.ids)
        for offset in range(0, len(move_id_list), self.SECURITY_BATCH):
            chunk = move_id_list[offset:offset + self.SECURITY_BATCH]
            batch = AML.search([('move_id', 'in', chunk)])
            batch.check_access('read')
            batch.mapped('account_id').check_access('read')
            all_move_lines |= batch
        lines_by_move = {}
        for line in all_move_lines:
            lines_by_move.setdefault(line.move_id.id, []).append(line)

        custody_ids = self._custody_account_ids(company)
        payroll_journal_id = self._payroll_journal_id(company)
        move_types = {}
        settlement_by_move = {}
        all_settlement_ids = []
        for move in candidate_moves:
            kind, settlement_lines = self._classify_move_lines(
                lines_by_move.get(move.id, ()), custody_ids,
            )
            if self._is_payroll_distribution_move(move, payroll_journal_id):
                # Recognize payroll (and deductions on the same entry) on the
                # distribution date. Later payable payments are not Type P, so
                # the salary is not counted again.
                kind = 'P'
            move_types[move.id] = kind
            if kind == 'B':
                settlement_by_move[move.id] = settlement_lines
                all_settlement_ids.extend(sl.id for sl in settlement_lines)

        partials_by_line = self._batch_partials_for_lines(company, all_settlement_ids)
        ratio_by_move_id = {}
        for move in candidate_moves:
            kind = move_types[move.id]
            if kind == 'B':
                num, den = self._type_b_paid_ratio(
                    move, settlement_by_move[move.id], partials_by_line, start, end,
                )
                if num > 0:
                    ratio_by_move_id[move.id] = (num, den)
            else:
                ratio_by_move_id[move.id] = (Decimal('1'), Decimal('1'))

        contributing_ids = []
        line_ratios = []
        ratio_by_line_id = {}
        for line in candidate_lines.sorted('id'):
            if line.display_type in ('line_section', 'line_note'):
                continue
            move_id = line.move_id.id
            kind = move_types.get(move_id)
            if kind != 'B':
                if not line.date or not (start <= line.date <= end):
                    continue
            ratio = ratio_by_move_id.get(move_id)
            if not ratio:
                continue
            contributing_ids.append(line.id)
            line_ratios.append((line, ratio))
            ratio_by_line_id[line.id] = ratio

        contributing_lines = AML.browse(contributing_ids)
        result = {
            'lines': contributing_lines,
            'line_ratios': line_ratios,
            'ratio_by_line_id': ratio_by_line_id,
            'ratio_by_move_id': ratio_by_move_id,
            'candidate_lines': candidate_lines,
        }
        if cache is not None:
            cache[cache_key] = result
        return result

    @api.model
    def _unpaid_documents_as_of(self, company, as_of_date, kind):
        """Return (total_residual, documents) for unpaid posted bills/invoices as of as_of_date.

        Company-wide (journal filter never applies). Refunds are signed so the
        total represents the net amount still owed to vendors / by customers.
        """
        if kind == UNPAID_VENDOR_KEY:
            move_types = ('in_invoice', 'in_refund')
            account_type = 'liability_payable'
            sign = Decimal('-1')
        elif kind == UNPAID_CUSTOMER_KEY:
            move_types = ('out_invoice', 'out_refund')
            account_type = 'asset_receivable'
            sign = Decimal('1')
        else:
            raise ValidationError(_('Select a valid report detail.'))

        AML = self.env['account.move.line'].with_context(active_test=False)
        custody_ids = self._custody_account_ids(company)
        later_ids = self._candidate_later_settled_line_ids(company, as_of_date, account_type)
        open_or_later = Domain('reconciled', '=', False) | Domain('amount_residual', '!=', 0)
        if later_ids:
            open_or_later |= Domain('id', 'in', sorted(later_ids))
        domain = (
            Domain('company_id', '=', company.id)
            & Domain('parent_state', '=', 'posted')
            & Domain('move_id.move_type', 'in', list(move_types))
            & Domain('date', '<=', as_of_date)
            & Domain('account_id.account_type', '=', account_type)
            & open_or_later
        )
        if custody_ids:
            domain &= Domain('account_id', 'not in', sorted(custody_ids))

        lines = AML.browse()
        cursor = 0
        while True:
            batch = AML.search(domain & Domain('id', '>', cursor),
                               order='id', limit=self.SECURITY_BATCH)
            if not batch:
                break
            self._verify_links(batch)
            lines |= batch
            cursor = batch[-1].id
            if len(batch) < self.SECURITY_BATCH:
                break
        if not lines:
            return Decimal('0'), []

        partials_by_line = self._batch_partials_for_lines(company, lines.ids)
        owed_by_move = {}
        moves_by_id = {}
        for sl in lines:
            bal = self._decimal(sl.balance)
            if not bal:
                continue
            move = sl.move_id
            reconciled = Decimal('0')
            seen_ids = set()
            for partial, counterpart in partials_by_line.get(sl.id, ()):
                if partial.id in seen_ids:
                    continue
                if counterpart.move_id == move or counterpart.move_id.state != 'posted':
                    continue
                if bal < 0 and partial.credit_move_id != sl:
                    continue
                if bal > 0 and partial.debit_move_id != sl:
                    continue
                rec_date = self._partial_recognition_date(partial, counterpart)
                if rec_date and rec_date <= as_of_date:
                    seen_ids.add(partial.id)
                    reconciled += self._decimal(partial.amount)
            residual_bal = bal + reconciled if bal < 0 else bal - reconciled
            owed = sign * residual_bal
            if owed:
                moves_by_id[move.id] = move
                owed_by_move[move.id] = owed_by_move.get(move.id, Decimal('0')) + owed

        unpaid_moves = self.env['account.move'].browse([
            move_id for move_id, amount in owed_by_move.items() if amount
        ])
        # Contact names are optional detail on already authorized documents.
        readable_partners = unpaid_moves.mapped('partner_id')._filtered_access('read')
        partner_names = {partner.id: partner.display_name for partner in readable_partners}

        docs = []
        total = Decimal('0')
        for move_id, amount in owed_by_move.items():
            if not amount:
                continue
            move = moves_by_id[move_id]
            doc_date = move.invoice_date or move.date
            docs.append({
                'move_id': move.id,
                'date': doc_date,
                'move_name': move.name or '',
                'partner_name': partner_names.get(move.partner_id.id, ''),
                'amount': amount,
            })
            total += amount
        docs.sort(key=lambda item: (item['date'] or date.min, item['move_id']))
        return total, docs
