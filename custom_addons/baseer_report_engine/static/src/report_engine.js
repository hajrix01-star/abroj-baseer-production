/** @odoo-module **/

import { Component, onWillStart, useState } from "@odoo/owl";
import { _t } from "@web/core/l10n/translation";
import { Many2XAutocomplete } from "@web/views/fields/relational_utils";
import { TagsList } from "@web/core/tags_list/tags_list";
import { Dropdown } from "@web/core/dropdown/dropdown";
import { DropdownItem } from "@web/core/dropdown/dropdown_item";
import { formatFloat } from "@web/views/fields/formatters";
import { useSetupAction } from "@web/search/action_hook";
import { registry } from "@web/core/registry";
import { useBus, useService } from "@web/core/utils/hooks";
import { user, userBus } from "@web/core/user";

export class BaseerReportEngine extends Component {
    static template = "baseer_report_engine.Report";
    static props = ["*"];
    static components = { Dropdown, DropdownItem, Many2XAutocomplete, TagsList };

    setup() {
        this.orm = useService("orm");
        this.actionService = useService("action");
        const context = this.props.action?.context;
        this.reportCode = context?.report_code || this.props.action?.params?.report_code;
        this.legacyReceivable = this.reportCode === "aged_receivable"
            && context?.baseer_legacy_receivable === true;
        this.legacyGeneralLedger = this.reportCode === "general_ledger"
            && context?.baseer_legacy_general_ledger === true;
        this.singleCompanyReport = this.legacyReceivable || this.legacyGeneralLedger;
        this.legacyLedgerFilterCompanyId = this.legacyGeneralLedger ? this.activeCompanyId : undefined;
        this.companyScopeGeneration = 0;
        this.state = useState({
            loading: true,
            exporting: false,
            error: "",
            labels: {},
            presets: [],
            units: [],
            journals: [],
            analyticAccounts: [],
            agingLabels: {}, accountTypes: [], partnerNames: {}, categoryNames: {},
            analyticEnabled: false,
            reportName: "",
            dateMode: "as_of",
            options: {},
            payload: null,
            folded: {},
            accounts: {},
            search: "",
            agedSort: null,
        });
        this.restoredState = this.props.state?.baseerReport;
        useSetupAction({ getLocalState: () => ({ baseerReport: {
            options: this.plainOptions(), folded: { ...this.state.folded },
            accounts: JSON.parse(JSON.stringify(this.state.accounts)), search: this.state.search,
            agedSort: this.state.agedSort,
            ...(this.singleCompanyReport ? { companyId: this.activeCompanyId } : {}),
        } }) });
        this.requestToken = 0;
        useBus(userBus, "ACTIVE_COMPANIES_CHANGED", () => this.reload());
        onWillStart(() => this.reload());
    }

    get accountLabel() { return _t("Account:"); }
    get partnersLabel() { return _t("Partners"); }
    get categoriesLabel() { return _t("Partner Categories"); }
    get partnerLabel() { return _t("Partner"); }
    get unreconciledLabel() { return _t("Unreconciled Entries"); }
    get activeCompanyId() { return Number(user.activeCompany?.id) || 0; }
    get reportContext() {
        return this.singleCompanyReport ? { allowed_company_ids: [this.activeCompanyId] } : {};
    }

    callReport(method, args) {
        return this.orm.call("baseer.report.engine", method, args,
            this.singleCompanyReport ? { context: this.reportContext } : undefined);
    }

    async openReportAction(method, args) {
        const generation = this.companyScopeGeneration;
        const context = this.reportContext;
        const action = await this.callReport(method, args);
        if (generation !== this.companyScopeGeneration) return;
        if (this.singleCompanyReport) {
            action.context = { ...action.context, ...context };
        }
        await this.actionService.doAction(action);
    }

    get rtl() {
        return (user.lang || "").startsWith("ar");
    }

    get isAged() { return ["aged_receivable", "aged_payable"].includes(this.reportCode); }
    get isPartnerLedger() { return this.reportCode === "partner_ledger" || this.isAged; }
    get isLedger() { return ["ledger", "partner_ledger", "aged"].includes(this.state.payload?.report.report_kind); }
    get isCashFlow() { return this.state.payload?.report.report_kind === "cash_flow"; }
    get showComparisonFilter() { return !this.isLedger && !this.isCashFlow; }
    get showAnalyticFilter() { return this.state.analyticEnabled && !this.isPartnerLedger && !this.isCashFlow; }
    get isGrid() { return ["account_grid", "ledger", "partner_ledger", "aged"].includes(this.state.payload?.report.report_kind); }

    get lines() {
        const search = this.state.search.trim().toLocaleLowerCase();
        const lines = (this.state.payload?.lines || []).filter((line) => !this.isHidden(line) && (!this.isGrid || !search || line.display === "total" || line.name.toLocaleLowerCase().includes(search)));
        if (!this.isAged || !this.state.agedSort) return lines;
        const { key, direction } = this.state.agedSort;
        const partners = lines.filter(line => line.foldable && line.partner_id);
        // Partner rows have no invoice date. Keep their original order for that column.
        if (key !== "invoice_date") {
            partners.sort((a, b) => direction * (Number(a.amounts.find(amount => amount.key === key)?.value || 0) - Number(b.amounts.find(amount => amount.key === key)?.value || 0)));
        }
        let index = 0;
        return lines.map(line => line.foldable && line.partner_id ? partners[index++] : line);
    }

    sortAged(key) {
        const current = this.state.agedSort;
        this.state.agedSort = current?.key !== key ? { key, direction: 1 }
            : current.direction === 1 ? { key, direction: -1 } : null;
    }

    get byCode() {
        const map = {};
        for (const line of this.state.payload?.lines || []) {
            map[line.code] = line;
        }
        return map;
    }

    isHidden(line) {
        let parent = line.parent_code;
        while (parent) {
            if (this.state.folded[parent]) {
                return true;
            }
            parent = this.byCode[parent]?.parent_code;
        }
        return false;
    }

    plainOptions(direction = 0) {
        const options = this.state.options || {};
        return {
            preset: options.preset || "this_month",
            as_of: options.as_of || false,
            date_from: options.date_from || false,
            date_to: options.date_to || false,
            anchor_date: options.anchor_date || false,
            comparison: Number(options.comparison || 0),
            comparison_unit: options.comparison_unit || "month",
            comparison_mode: options.comparison_mode || "previous",
            posted_only: !!options.posted_only,
            hide_zero: !!options.hide_zero,
            journal_ids: [...(options.journal_ids || [])],
            analytic_account_ids: [...(options.analytic_account_ids || [])],
            unfold_all: this.isCashFlow ? (this.state.payload?.lines || []).filter(line => line.foldable).every(line => !this.state.folded[line.code]) : !!options.unfold_all,
            ...(this.isCashFlow ? { unfolded_lines: (this.state.payload?.lines || []).filter(line => line.foldable && !this.state.folded[line.code]).map(line => line.code) } : {}),
            unfolded_accounts: options.unfolded_accounts || [],
            ...(this.isPartnerLedger ? { unfolded_partners: (this.state.payload?.lines || []).filter(line => line.foldable && !this.state.folded[line.code]).map(line => line.partner_id) } : {}),
            ...(this.isPartnerLedger ? { account_types: options.account_types || ["receivable", "payable"], partner_ids: options.partner_ids || [], partner_category_ids: options.partner_category_ids || [], unreconciled: !!options.unreconciled } : {}),
            ...(this.isAged ? { aging_basis: options.aging_basis || "due_date", period_length: options.period_length || 30 } : {}),
            direction,
        };
    }

    async reload() {
        if (!this.reportCode) {
            this.state.loading = false;
            this.state.error = "Missing report.";
            return;
        }
        if (this.singleCompanyReport) {
            this.companyScopeGeneration++;
            this.requestToken++;
            this.state.payload = null;
            this.state.options = {};
            this.state.partnerNames = {};
            this.state.categoryNames = {};
            this.state.exporting = false;
            if (this.restoredState?.companyId !== this.activeCompanyId) this.restoredState = null;
        }
        const generation = this.companyScopeGeneration;
        this.state.loading = true;
        this.state.error = "";
        this.state.accounts = {};
        try {
            const bootstrap = await this.callReport("get_bootstrap", [this.reportCode]);
            if (generation !== this.companyScopeGeneration) return;
            this.state.labels = bootstrap.labels;
            this.state.presets = bootstrap.presets;
            this.state.units = bootstrap.units;
            this.state.journals = bootstrap.journals;
            this.state.accountTypes = bootstrap.account_types || [];
            this.state.agingLabels = bootstrap.aging_labels || {};
            this.state.analyticAccounts = bootstrap.analytic_accounts;
            this.state.analyticEnabled = bootstrap.analytic_enabled;
            this.state.reportName = bootstrap.report.name;
            this.state.dateMode = bootstrap.report.date_mode;
            const context = this.props.action?.context;
            const cutoff = this.legacyReceivable && context?.baseer_legacy_receivable_cutoff;
            const ledgerFilters = this.legacyGeneralLedger && context?.baseer_legacy_general_ledger_options;
            const ledgerJournalIds = this.legacyLedgerFilterCompanyId === this.activeCompanyId
                && ledgerFilters?.journal_ids;
            const activeJournalIds = new Set(bootstrap.journals.map((journal) => journal.id));
            this.state.options = this.restoredState?.options || {
                ...bootstrap.defaults, ...context?.baseer_options,
                ...(cutoff ? { preset: "custom", as_of: cutoff } : {}),
                ...(ledgerFilters?.date_from && ledgerFilters.date_to ? {
                    preset: "custom", date_from: ledgerFilters.date_from, date_to: ledgerFilters.date_to,
                } : {}),
                ...(Array.isArray(ledgerJournalIds) ? {
                    journal_ids: ledgerJournalIds.filter((id) => activeJournalIds.has(id)),
                } : {}),
            };
            this.state.search = this.restoredState?.search || "";
            this.state.agedSort = this.restoredState?.agedSort || null;
            await this.loadReport();
            if (generation !== this.companyScopeGeneration) return;
            if (this.isPartnerLedger) await this.loadSelectionNames();
            if (generation !== this.companyScopeGeneration) return;
            if (this.restoredState) {
                this.state.folded = this.restoredState.folded || {};
                const saved = this.restoredState.accounts || {};
                if (this.isLedger) {
                    for (const line of this.state.payload.lines) {
                        if (this.isPartnerLedger && !this.state.folded[line.code] && line.foldable) {
                            await this.loadLedger(line, 0);
                            if (generation !== this.companyScopeGeneration) return;
                        }
                        const count = (saved[line.code]?.rows || []).filter((row) => row.type === "item").length;
                        while (this.state.accounts[line.code]?.has_more &&
                               this.state.accounts[line.code].rows.filter((row) => row.type === "item").length < count) {
                            const previousOffset = this.state.accounts[line.code].next_offset;
                            await this.loadLedger(line, previousOffset);
                            if (generation !== this.companyScopeGeneration) return;
                            if (this.state.accounts[line.code]?.next_offset === previousOffset) break;
                        }
                    }
                } else {
                    this.state.accounts = saved;
                }
                this.restoredState = null;
            }
            const target = this.props.action?.context?.baseer_options?.unfolded_accounts?.[0];
            if (target) setTimeout(() => document.querySelector(`[data-ledger-account="${target[0]}-${target[1]}"]`)?.scrollIntoView({block: "center"}), 100);
        } catch (error) {
            if (generation !== this.companyScopeGeneration) return;
            this.state.loading = false;
            this.state.error = error?.data?.message || this.state.labels.error || "Error";
        }
    }

    async loadReport(direction = 0) {
        const token = ++this.requestToken;
        const options = this.plainOptions(direction);
        this.state.loading = true;
        this.state.error = "";
        try {
            const payload = await this.callReport("get_report", [this.reportCode, options]);
            if (token !== this.requestToken) {
                return;
            }
            this.state.payload = payload;
            this.state.options = payload.options;
            this.state.reportName = payload.report.name;
            this.state.dateMode = payload.report.date_mode;
            const folded = {};
            for (const line of payload.lines) {
                if (line.foldable && line.has_accounts) {
                    folded[line.code] = true;
                }
            }
            this.state.folded = folded;
            this.state.accounts = {};
            if (this.isAged && this.state.options.unfold_all) {
                await this.unfoldAll();
                if (token !== this.requestToken) return;
            }
            if (this.isLedger) {
                for (const line of payload.lines) {
                    if (line.ledger) {
                        this.state.folded[line.code] = false;
                        this.state.accounts[line.code] = line.ledger;
                    }
                }
            }
        } catch (error) {
            if (token === this.requestToken) {
                this.state.error = error?.data?.message || this.state.labels.error || "Error";
            }
        } finally {
            if (token === this.requestToken) {
                this.state.loading = false;
            }
        }
    }

    onPreset(event) {
        this.state.options.preset = event.target.value;
        this.state.options.anchor_date = false;
        this.loadReport();
    }

    onDate(event) {
        this.state.options[event.target.name] = event.target.value;
        this.state.options.preset = "custom";
        this.state.options.anchor_date = false;
        if (this.state.dateMode === "as_of" || (this.isPartnerLedger && this.state.options.date_from && this.state.options.date_to && this.state.options.date_from <= this.state.options.date_to)) this.loadReport();
    }

    setAgingBasis(basis) {
        this.state.options.aging_basis = basis;
        this.loadReport();
    }

    setPeriodLength(event) {
        const value = Number(event.target.value);
        if (Number.isSafeInteger(value) && value > 0 && value !== this.state.options.period_length) {
            this.state.options.period_length = value;
            this.loadReport();
        } else {
            event.target.value = this.state.options.period_length;
        }
    }

    onComparison(event) {
        const value = Number(event.target.value);
        this.state.options.comparison = Math.max(0, Math.min(12, Number.isInteger(value) ? value : 0));
        this.loadReport();
    }

    onUnit(event) {
        this.state.options.comparison_unit = event.target.value;
        this.loadReport();
    }

    onToggle(name, event) {
        this.state.options[name] = event.target.checked;
        this.loadReport();
    }

    onJournal(event) {
        const id = Number(event.target.value);
        const selected = new Set(this.state.options.journal_ids || []);
        if (event.target.checked) {
            selected.add(id);
        } else {
            selected.delete(id);
        }
        this.state.options.journal_ids = [...selected];
        this.loadReport();
    }

    onAnalytic(event) {
        const id = Number(event.target.value);
        const selected = new Set(this.state.options.analytic_account_ids || []);
        if (event.target.checked) {
            selected.add(id);
        } else {
            selected.delete(id);
        }
        this.state.options.analytic_account_ids = [...selected];
        this.loadReport();
    }

    async toggleLine(line) {
        this.state.folded[line.code] = !this.state.folded[line.code];
        if (!this.state.folded[line.code] && line.has_accounts && !this.state.accounts[line.code]) {
            await this.loadAccounts(line.code);
        }
    }

    async toggleLedger(line) {
        this.state.folded[line.code] = !this.state.folded[line.code];
        if (this.isPartnerLedger) {
            if (!this.state.folded[line.code] && !this.state.accounts[line.code]) await this.loadLedger(line, 0);
            this.state.options.unfold_all = false;
            return;
        }
        const pair = [line.account_id, line.company_id];
        if (this.state.options.unfold_all) {
            this.state.options.unfold_all = false;
            this.state.options.unfolded_accounts = this.state.payload.lines
                .filter((row) => row.foldable && !this.state.folded[row.code])
                .map((row) => [row.account_id, row.company_id]);
        }
        this.state.options.unfolded_accounts = (this.state.options.unfolded_accounts || []).filter(([a, c]) => a !== pair[0] || c !== pair[1]);
        if (!this.state.folded[line.code]) {
            this.state.options.unfolded_accounts.push(pair);
            if (!this.state.accounts[line.code]) await this.loadLedger(line, 0);
        }
    }

    async loadLedger(line, offset) {
        const generation = this.companyScopeGeneration;
        try {
            const page = await this.callReport("get_ledger_lines",
                [this.reportCode, this.plainOptions(), this.isPartnerLedger ? line.partner_id : line.account_id, this.isPartnerLedger ? false : line.company_id, offset]);
            if (generation !== this.companyScopeGeneration) return;
            const old = offset ? this.state.accounts[line.code]?.rows || [] : [];
            this.state.accounts[line.code] = { ...page, rows: [...old, ...page.rows] };
        } catch (error) {
            if (generation === this.companyScopeGeneration) this.state.error = error?.data?.message || this.state.labels.error || "Error";
        }
    }

    async openPartner(line) {
        await this.openReportAction("get_partner_action", [line.partner_id]);
    }

    async loadSelectionNames() {
        const generation = this.companyScopeGeneration;
        const options = this.legacyReceivable ? { context: this.reportContext } : undefined;
        for (const [key, model, names] of [["partner_ids", "res.partner", "partnerNames"], ["partner_category_ids", "res.partner.category", "categoryNames"]]) {
            const ids = this.state.options[key] || [];
            const records = ids.length ? await this.orm.read(model, ids, ["display_name"], options) : [];
            if (generation !== this.companyScopeGeneration) return;
            this.state[names] = Object.fromEntries(records.map(r => [r.id, r.display_name]));
        }
    }
    tags(key) {
        const names = key === "partner_ids" ? this.state.partnerNames : this.state.categoryNames;
        return (this.state.options[key] || []).map(id => ({ id, text: names[id] || String(id), onDelete: () => this.removeSelection(key, id) }));
    }
    async selectRecords(key, records) {
        const generation = this.companyScopeGeneration;
        this.state.options[key] = [...new Set([...(this.state.options[key] || []), ...records.map(r => r.id)])];
        await this.loadSelectionNames();
        if (generation !== this.companyScopeGeneration) return;
        await this.loadReport();
    }
    removeSelection(key, id) { this.state.options[key] = this.state.options[key].filter(x => x !== id); this.loadReport(); }
    selectAccountType(key) {
        const selected = new Set(this.state.options.account_types);
        if (!selected.has(key)) selected.add(key);
        else if (selected.size > 1) selected.delete(key);
        else return;
        this.state.options.account_types = this.state.accountTypes.map(x => x.key).filter(x => selected.has(x));
        this.loadReport();
    }

    async openGeneralLedger(line) {
        await this.openReportAction("get_general_ledger_action",
            [this.reportCode, this.plainOptions(), line.account_id, line.company_id]);
    }

    async openMove(id) {
        await this.openReportAction("get_move_action", [id]);
    }

    async loadAccounts(code) {
        this.state.accounts[code] = { loading: true, rows: [] };
        try {
            const result = await this.callReport(
                "get_line_accounts",
                [this.reportCode, this.plainOptions(), code],
            );
            this.state.accounts[code] = { loading: false, rows: result.accounts };
        } catch (error) {
            this.state.accounts[code] = { loading: false, rows: [] };
            this.state.error = error?.data?.message || this.state.labels.error || "Error";
        }
    }

    accountRows(line) {
        if (this.state.folded[line.code]) {
            return [];
        }
        return this.state.accounts[line.code]?.rows || [];
    }

    async openAmount(line, amount, accountId = false, companyId = false) {
        if (!amount.drill) {
            return;
        }
        await this.openReportAction(
            "get_move_line_action",
            [this.reportCode, this.plainOptions(), line.source_code || line.code, amount.key, accountId ?? false, companyId ?? false],
        );
    }

    async exportPdf() {
        const generation = this.companyScopeGeneration;
        this.state.exporting = true;
        try {
            await this.openReportAction("export_pdf", [this.reportCode, this.plainOptions()]);
        } catch (error) {
            if (generation === this.companyScopeGeneration) this.state.error = error?.data?.message || this.state.labels.error || "Error";
        } finally {
            if (generation === this.companyScopeGeneration) this.state.exporting = false;
        }
    }

    async exportXlsx() {
        const generation = this.companyScopeGeneration;
        this.state.exporting = true;
        try {
            const result = await this.callReport("export_xlsx", [this.reportCode, this.plainOptions()]);
            if (generation !== this.companyScopeGeneration) return;
            const binary = atob(result.content);
            const bytes = new Uint8Array(binary.length);
            for (let index = 0; index < binary.length; index++) {
                bytes[index] = binary.charCodeAt(index);
            }
            const url = URL.createObjectURL(new Blob([bytes], { type: result.mimetype }));
            const link = document.createElement("a");
            link.href = url;
            link.download = result.filename;
            link.click();
            URL.revokeObjectURL(url);
        } catch (error) {
            if (generation === this.companyScopeGeneration) this.state.error = error?.data?.message || this.state.labels.error || "Error";
        } finally {
            if (generation === this.companyScopeGeneration) this.state.exporting = false;
        }
    }

    get periodLabel() {
        const column = this.state.payload?.columns[0];
        if (!column) return this.state.labels.period;
        if (this.isAged) {
            const date = new Date(`${this.state.options.date_to}T12:00:00`);
            const locale = (user.lang || "en_US").replace("_", "-");
            return `${this.state.labels.as_of} ${new Intl.DateTimeFormat(locale).format(date)}`;
        }
        if (this.isGrid || this.isCashFlow) {
            const date = new Date(`${this.state.options.date_to}T12:00:00`);
            const locale = (user.lang || "en_US").replace("_", "-");
            const start = new Date(`${this.state.options.date_from}T12:00:00`);
            if (this.state.options.preset === "custom") {
                const format = new Intl.DateTimeFormat(locale);
                return `${format.format(start)} – ${format.format(date)}`;
            }
            if (this.state.options.preset === "this_year") return String(date.getFullYear());
            if (this.state.options.preset === "this_quarter") {
                return `${new Intl.DateTimeFormat(locale, { month: "short" }).format(start)} – ${new Intl.DateTimeFormat(locale, { month: "short", year: "numeric" }).format(date)}`;
            }
            return new Intl.DateTimeFormat(locale, { month: "short", year: "numeric" }).format(date);
        }
        if (this.state.dateMode === "as_of") {
            const locale = (user.lang || "en_US").replace("_", "-");
            return this.rtl ? `${this.state.labels.as_of} ${column.date_to.split("-").reverse().join("/")}` : `${this.state.labels.as_of} ${new Intl.DateTimeFormat(locale).format(new Date(`${column.date_to}T12:00:00`))}`;
        }
        if (this.state.options.preset === "custom") return column.label;
        const date = new Date(`${column.date_to}T12:00:00`);
        const locale = (user.lang || "en_US").replace("_", "-");
        const unit = this.state.options.comparison_unit;
        if (unit === "year") return String(date.getFullYear());
        if (unit === "quarter") {
            const start = new Date(`${column.fiscal_start}T12:00:00`);
            const months = (date.getFullYear() - start.getFullYear()) * 12 + date.getMonth() - start.getMonth();
            return `Q${Math.floor(months / 3) + 1} ${date.getFullYear()}`;
        }
        return new Intl.DateTimeFormat(locale, { month: "short", year: "numeric" }).format(date);
    }

    get dateRows() {
        const keys = this.state.dateMode === "as_of" ? ["today", "this_month", "this_quarter", "this_year"] : ["this_month", "this_quarter", "this_year"];
        return keys.map((key) => ({ key, label: key === "today" ? this.state.presets.find(p => p.key === key)?.label : this.state.dateMode === "as_of" ? (key === "this_month" ? _t("End of Month") : this.state.labels[{this_quarter: "end_quarter", this_year: "end_year"}[key]]) : this.state.units.find(p => p.key === key.replace("this_", ""))?.label }));
    }

    dateRowPeriod(key) {
        const anchor = new Date(`${this.state.options.anchor_date || this.state.options.date_to}T12:00:00`);
        const locale = (user.lang || "en_US").replace("_", "-");
        const fmt = (date, options) => new Intl.DateTimeFormat(locale, options).format(date);
        if (key === "this_month") return fmt(anchor, {month: "long", year: "numeric"});
        const col = this.state.payload?.columns[0];
        const fiscal = new Date(`${col?.fiscal_start || (this.isPartnerLedger && !this.isAged ? this.state.options.date_from : this.state.options.date_to)}T12:00:00`);
        if (key === "this_year") {
            const end = new Date(fiscal); end.setFullYear(end.getFullYear() + 1); end.setDate(end.getDate() - 1);
            return fiscal.getFullYear() === end.getFullYear() ? String(end.getFullYear()) : `${fiscal.getFullYear()} - ${end.getFullYear()}`;
        }
        const months = (anchor.getFullYear() - fiscal.getFullYear()) * 12 + anchor.getMonth() - fiscal.getMonth();
        const start = new Date(fiscal); start.setMonth(start.getMonth() + Math.floor(months / 3) * 3);
        const end = new Date(start); end.setMonth(end.getMonth() + 3); end.setDate(end.getDate() - 1);
        return `${fmt(start, {month: "short"})} - ${fmt(end, {month: "short", year: "numeric"})}`;
    }

    chooseDate(key, direction = 0) {
        this.state.options.preset = key;
        if (key === "today") this.state.options.anchor_date = false;
        this.loadReport(direction);
    }

    async openDraftEntries() {
        await this.openReportAction("get_draft_entries_action", [this.reportCode, this.plainOptions()]);
    }

    selectPreset(key) {
        this.state.options.preset = key;
        this.state.options.anchor_date = false;
        this.loadReport();
    }

    setComparison(mode) {
        this.state.options.comparison_mode = mode === "year" ? "year" : "previous";
        this.state.options.comparison = mode === "none" ? 0 : Math.max(1, this.state.options.comparison || 0);
        this.loadReport();
    }

    async unfoldAll() {
        if (this.isPartnerLedger) {
            this.state.options.unfold_all = true;
            const token = this.requestToken;
            const generation = this.companyScopeGeneration;
            try {
                const pages = await this.callReport("get_partner_items_batch",
                    [this.reportCode, this.plainOptions()]);
                if (token !== this.requestToken || !this.state.options.unfold_all) return;
                for (const line of this.state.payload.lines.filter(line => line.foldable)) {
                    this.state.folded[line.code] = false;
                    const page = pages[line.partner_id];
                    if (page && !this.state.accounts[line.code]) {
                        this.state.accounts[line.code] = { ...page, rows: [...(page.initial ? [page.initial] : []), ...page.items] };
                    }
                }
            } catch (error) {
                if (generation === this.companyScopeGeneration) this.state.error = error?.data?.message || this.state.labels.error || "Error";
            }
            return;
        }
        if (this.isLedger) { this.state.options.unfold_all = true; await this.loadReport(); return; }
        const lines = this.state.payload?.lines || [];
        this.state.folded = {};
        const codes = lines.filter((line) => line.has_accounts).map((line) => line.code);
        if (!codes.length) return;
        try {
            const results = await this.callReport("get_lines_accounts",
                [this.reportCode, this.plainOptions(), codes]);
            for (const result of results) {
                this.state.accounts[result.line_code] = { loading: false, rows: result.accounts };
            }
        } catch (error) {
            this.state.error = error?.data?.message || this.state.labels.error || "Error";
        }
    }

    foldAll() {
        if (this.isPartnerLedger) this.state.options.unfold_all = false;
        if (this.isLedger) { this.state.options.unfold_all = false; this.state.options.unfolded_accounts = []; }
        this.state.folded = Object.fromEntries((this.state.payload?.lines || []).filter((line) => line.foldable && line.has_accounts).map((line) => [line.code, true]));
    }

    rowClass(line) {
        return `o_bre_${line.display} o_bre_level_${line.level}` +
            (line.foldable ? " o_bre_foldable" : "") +
            (line.has_accounts && !this.state.folded[line.code] ? " o_bre_open" : "") +
            (this.state.dateMode === "range" && line.display === "total" && !this.isPartnerLedger ? " o_bre_band" : "");
    }

    columnLabel(column) {
        if (this.isCashFlow && column.key === "c0") return this.periodLabel;
        if (this.state.dateMode === "range" && column.kind === "period" && this.state.options.preset === "this_year") {
            const start = column.date_from?.slice(0, 4);
            const end = column.date_to?.slice(0, 4);
            if (start === end) return end;
        }
        return column.label;
    }

    formatAmount(amount) {
        if (amount.value === null) return "—";
        const percent = amount.key === "variation_percent";
        const digits = percent ? 2 : this.state.payload.currency.decimals;
        const value = formatFloat(Number(amount.value), { digits: [16, digits] }) + (percent ? "%" : "");
        if (!this.isLedger || percent) return value;
        const currency = this.state.payload.currency;
        return currency.position === "after" ? `${value} ${currency.symbol}` : `${currency.symbol} ${value}`;
    }

    amountClass(amount) {
        if (amount.negative) {
            return "is-negative";
        }
        if (amount.zero) {
            return "is-zero";
        }
        return "";
    }
}

registry.category("actions").add("baseer_report_engine", BaseerReportEngine);
