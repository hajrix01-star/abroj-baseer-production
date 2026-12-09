/** @odoo-module **/

import { Component, onMounted, onWillStart, useState } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { user, userBus } from "@web/core/user";
import { useBus, useService } from "@web/core/utils/hooks";
import { useSetupAction } from "@web/search/action_hook";
import { ReportSelector } from "@baseer_reports_menu/report_selector";

const copy = {
    ar: {
        title: "التقارير",
        choose: "اختر تقريرًا",
        loading: "جارٍ تحميل التقارير…",
        empty: "لا توجد تقارير متاحة لصلاحياتك.",
        error: "تعذر فتح التقرير. تحقق من صلاحياتك ثم أعد المحاولة.",
    },
    en: {
        title: "Reports",
        choose: "Choose a report",
        loading: "Loading reports…",
        empty: "No reports are available for your access rights.",
        error: "Could not open the report. Check your access rights and try again.",
    },
};

const accountingMenus = {
    vat: "baseer_report_engine_vat.menu_vat",
};

const LEGACY_RECEIVABLE = "aged_receivable";
const RECEIVABLE_MENU = "baseer_report_engine.menu_aged_receivable";
const LEGACY_LEDGER = "general_ledger";
const LEDGER_GROUPS = ["account.group_account_readonly", "account.group_account_user", "account.group_account_manager"];

export function legacyReceivableActionOptions(menus, context = {}) {
    if (!menus.some((menu) => menu.xmlid === RECEIVABLE_MENU && menu.actionID)) {
        return null;
    }
    const cutoff = context?.baseer_options?.cutoff_date || context?.cutoff_date;
    const options = { stackPosition: "replaceCurrentAction" };
    if (typeof cutoff === "string" && /^\d{4}-\d{2}-\d{2}$/.test(cutoff)) {
        options.additionalContext = { baseer_legacy_receivable_cutoff: cutoff };
    }
    return options;
}

export function legacyLedgerActionOptions(context) {
    const { date_from, date_to, journal_ids } = context?.baseer_options || context || {};
    const input = {};
    if ([date_from, date_to].every((value) => typeof value === "string" && /^\d{4}-\d{2}-\d{2}$/.test(value))
        && date_from <= date_to) {
        Object.assign(input, { date_from, date_to });
    }
    if (Array.isArray(journal_ids) && journal_ids.every((id) => Number.isSafeInteger(id) && id > 0)) {
        input.journal_ids = [...new Set(journal_ids)];
    }
    return {
        stackPosition: "replaceCurrentAction",
        additionalContext: { baseer_legacy_general_ledger_options: input },
    };
}

export async function allowedReports(definitions, hasGroup) {
    const allowed = await Promise.all(definitions.map(async (definition) => {
        if (!definition.groups?.length || definition.kind !== "component" || !definition.component) {
            return null;
        }
        const matches = await Promise.all(definition.groups.map((group) => hasGroup(group)));
        if (!matches.some(Boolean)) { return null; }
        if (definition.requiredGroups?.length) {
            const required = await Promise.all(definition.requiredGroups.map((group) => hasGroup(group)));
            if (!required.some(Boolean)) { return null; }
        }
        return definition;
    }));
    return allowed.filter(Boolean).sort((left, right) => left.sequence - right.sequence);
}

export function initialReportKey(options) {
    return options.find((option) => option.key === "profit_loss")?.key || options[0]?.key || "";
}

export function reportsWithoutAccountingDuplicates(reports, menus, activeCompanyCount) {
    const visibleActions = new Set(menus.filter((menu) => menu.actionID && menu.xmlid).map((menu) => menu.xmlid));
    return reports
        .filter((report) => {
            if (report.key === LEGACY_RECEIVABLE || report.key === LEGACY_LEDGER) { return false; }
            // The accounting VAT report requires one active company.
            if (report.key === "vat" && activeCompanyCount !== 1) { return true; }
            return !visibleActions.has(accountingMenus[report.key]);
        })
        .map((report) => {
            if (report.key === "profit_loss" && visibleActions.has("baseer_report_engine.menu_profit_and_loss")) {
                return { ...report, label: {
                    ar: "الربح والخسارة شامل الضريبة",
                    en: "Profit and Loss (VAT Inclusive)",
                } };
            }
            return report;
        });
}

export class BaseerReportsHub extends Component {
    static template = "baseer_reports_menu.Hub";
    static components = { ReportSelector };
    static props = ["*"];

    setup() {
        this.lang = user.lang?.startsWith("ar") ? "ar" : "en";
        this.requestedReportKey = this.props.action?.context?.baseer_report_key;
        this.menu = useService("menu");
        this.action = useService("action");
        const restoreKey = this.props.state?.baseerReportsHubKey;
        const requestedKey = this.requestedReportKey || restoreKey;
        const forwardReceivables = requestedKey === LEGACY_RECEIVABLE;
        const forwardLedger = requestedKey === LEGACY_LEDGER;
        const forwardLegacyReport = forwardReceivables || forwardLedger;
        this.permittedReports = [];
        this.state = useState({ ready: false, options: [], selectedKey: "", error: "" });
        useSetupAction({ getLocalState: () => ({ baseerReportsHubKey: this.state.selectedKey }) });
        const refreshOptions = () => {
            if (this.state.ready && !this.state.error) {
                this.updateOptions(this.state.selectedKey);
            }
        };
        useBus(this.env.bus, "MENUS:APP-CHANGED", refreshOptions);
        useBus(userBus, "ACTIVE_COMPANIES_CHANGED", refreshOptions);
        onMounted(async () => {
            if (!forwardLegacyReport) { return; }
            try {
                const context = this.props.action?.context;
                const hasLedgerAccess = forwardLedger && (await Promise.all(LEDGER_GROUPS.map((group) => user.hasGroup(group)))).some(Boolean);
                const options = forwardLedger
                    ? (hasLedgerAccess ? legacyLedgerActionOptions(context) : null)
                    : legacyReceivableActionOptions(this.menu.getAll(), context);
                if (!options) {
                    this.state.error = this.labels.error;
                    this.state.ready = true;
                    return;
                }
                const action = forwardLedger
                    ? "baseer_report_engine.action_legacy_general_ledger"
                    : "baseer_report_engine.action_legacy_aged_receivable";
                await this.action.doAction(action, options);
            } catch {
                this.state.error = this.labels.error;
                this.state.ready = true;
            }
        });
        onWillStart(async () => {
            if (forwardLegacyReport) { return; }
            try {
                const reports = registry.category("baseer_reports");
                const definitions = this.requestedReportKey
                    ? [reports.get(this.requestedReportKey, null)].filter(Boolean)
                    : reports.getAll();
                this.permittedReports = await allowedReports(definitions, (group) => user.hasGroup(group));
                this.updateOptions(this.props.state?.baseerReportsHubKey);
            } catch (error) {
                this.state.error = this.labels.error;
            } finally {
                this.state.ready = true;
            }
        });
    }

    updateOptions(previousKey) {
        const options = this.requestedReportKey
            ? this.permittedReports
            : reportsWithoutAccountingDuplicates(this.permittedReports, this.menu.getAll(), user.activeCompanies.length);
        this.state.options = options;
        this.state.selectedKey = options.some((option) => option.key === previousKey)
            ? previousKey : initialReportKey(options);
    }

    get options() { return this.state.options; }
    get labels() { return copy[this.lang]; }
    get selectedReport() { return this.options.find((option) => option.key === this.state.selectedKey); }
    get selectedComponent() { return this.selectedReport?.component; }
    get reportProps() {
        const props = { embedded: true };
        if (!this.requestedReportKey) {
            Object.assign(props, {
                reportOptions: this.options,
                selectedReportKey: this.state.selectedKey,
                reportSelectorLabel: this.labels.choose,
                onReportSelect: (key) => this.selectReport(key),
            });
        }
        if (this.selectedReport?.useActionState) {
            props.reportState = this.props.state;
        }
        return props;
    }
    selectReport(key) {
        const option = this.options.find((item) => item.key === key);
        if (!option) { return; }
        this.state.selectedKey = key;
        this.state.error = "";
    }
}

registry.category("actions").add("baseer_reports_hub", BaseerReportsHub);
