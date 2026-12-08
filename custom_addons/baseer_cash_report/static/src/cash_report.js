/** @odoo-module **/

import { Component, onMounted, onWillDestroy, useState } from "@odoo/owl";
import { download } from "@web/core/network/download";
import { registry } from "@web/core/registry";
import { user } from "@web/core/user";
import { useService } from "@web/core/utils/hooks";
import { useSetupAction } from "@web/search/action_hook";
import { ReportSelector } from "@baseer_reports_menu/report_selector";

const MODEL = "baseer.cash.report.viewer";
const MONTH = /^(?!0000)\d{4}-(0[1-9]|1[0-2])$/;
const TITLES = { ar: "حركة النقد حسب الفئات (معاينة)", en: "Cash Movement by Category (Preview)" };
const COPY = {
    ar: {
        company: "الشركة", month: "الشهر", addMonth: "إضافة الشهر", onlyMonth: "هذا الشهر فقط",
        months: "الأشهر المحددة", includeTax: "شامل الضريبة", excludeTax: "بدون الضريبة المثبتة",
        apply: "تطبيق الفلاتر", refresh: "تحديث", retry: "إعادة المحاولة", exports: "تصدير التقرير",
        loading: "جارٍ تحميل حركة النقد…", exporting: "جارٍ التصدير…", opening: "جارٍ فتح القيود…",
        empty: "لا توجد حركة نقدية للفلاتر المختارة.", blank: "لا توجد قيمة", notes: "ملاحظات التقرير",
        loadError: "تعذّر تحميل تقرير حركة النقد. تحقق من الصلاحيات والفترة ثم أعد المحاولة.",
        noCompanies: "لا توجد شركة مسندة متاحة لصلاحياتك.",
        exportError: "تعذّر تصدير تقرير حركة النقد. أعد المحاولة.",
        drillError: "تعذّر فتح القيود المرتبطة بهذه القيمة.",
        invalidMonth: "اختر شهرًا صالحًا.", maxMonths: "اختر 12 شهرًا بحد أقصى.",
        monthSpan: "يجب أن تقع الأشهر المختارة ضمن فترة مدتها 24 شهرًا.",
        removeMonth: "إزالة الشهر", drill: "فتح القيود", expand: "توسيع", collapse: "طي",
        select: "اختر تقريرًا", unapplied: "تغيّرت الفلاتر. طبّقها لعرض النتائج المحدّثة.",
    },
    en: {
        company: "Company", month: "Month", addMonth: "Add month", onlyMonth: "This month only",
        months: "Selected months", includeTax: "Include VAT", excludeTax: "Exclude evidenced VAT",
        apply: "Apply filters", refresh: "Refresh", retry: "Retry", exports: "Export report",
        loading: "Loading cash movement…", exporting: "Exporting…", opening: "Opening journal items…",
        empty: "There is no cash movement for the selected filters.", blank: "No value", notes: "Report notes",
        loadError: "Could not load cash movement. Check your access and reporting period, then try again.",
        noCompanies: "No assigned company is available for your access rights.",
        exportError: "Could not export cash movement. Try again.",
        drillError: "Could not open the journal items for this value.",
        invalidMonth: "Choose a valid month.", maxMonths: "Select no more than 12 months.",
        monthSpan: "Selected months must fit within a 24-month span.",
        removeMonth: "Remove month", drill: "Open journal items", expand: "Expand", collapse: "Collapse",
        select: "Choose a report", unapplied: "Filters changed. Apply them to update the results.",
    },
};

function snapshot(options) {
    return { company_id: options.company_id, months: [...options.months], include_tax: options.include_tax };
}

function monthIndex(month) {
    return Number(month.slice(0, 4)) * 12 + Number(month.slice(5));
}

export function displayCashValue(exact, type) {
    if (exact === null || exact === undefined) {
        return "—";
    }
    const [integer, fraction] = exact.split(".");
    const digits = integer.replace(/\B(?=(\d{3})+(?!\d))/g, ",");
    const value = fraction === undefined ? digits : `${digits}.${fraction}`;
    return type === "baseer_percentage" ? `${value}%` : value;
}

export class CashMovementPreview extends Component {
    static template = "baseer_cash_report.CashMovementPreview";
    static components = { ReportSelector };
    static props = ["*"];

    setup() {
        this.orm = useService("orm");
        this.action = useService("action");
        this.notification = useService("notification");
        this.lang = user.lang?.startsWith("ar") ? "ar" : "en";
        this.monthFormatter = new Intl.DateTimeFormat(this.lang === "ar" ? "ar-SA" : "en-GB", {
            year: "numeric", month: "long", timeZone: "UTC", calendar: "gregory", numberingSystem: "latn",
        });
        this.requestId = 0;
        this.state = useState({
            companies: [], draft: null, month: "", monthError: "", applied: null, payload: null,
            folded: {}, loading: true, error: "", exporting: false, drilling: false,
        });
        useSetupAction({ getLocalState: () => ({ nativeCashPreview: this.state.applied && {
            options: snapshot(this.state.applied), folded: { ...this.state.folded },
        } }) });
        onMounted(() => this.bootstrap());
        onWillDestroy(() => { this.requestId++; });
    }

    get labels() { return COPY[this.lang]; }
    get title() { return TITLES[this.lang]; }
    get dirty() {
        return Boolean(this.state.draft && (!this.state.applied ||
            JSON.stringify(this.state.draft) !== JSON.stringify(this.state.applied)));
    }
    get canUseResult() {
        return Boolean(this.state.payload && !this.state.loading && !this.state.error && !this.dirty);
    }
    get companyName() {
        return this.state.companies.find(({ id }) => id === this.state.applied?.company_id)?.name;
    }
    get currencyName() {
        return this.state.payload?.currency?.name || this.state.payload?.currency?.code;
    }
    get columns() { return this.state.payload?.columns.slice(1) || []; }
    get notes() {
        return this.state.payload?.lines.filter((line) => line.meta?.baseer_role === "note") || [];
    }
    get visibleLines() {
        const visibleParents = new Set();
        return this.state.payload.lines.filter((line) => {
            if (line.meta?.baseer_role === "note" ||
                (line.parent_id && !visibleParents.has(line.parent_id))) {
                return false;
            }
            if (!this.state.folded[line.id]) {
                visibleParents.add(line.id);
            }
            return true;
        });
    }

    async bootstrap() {
        const requestId = ++this.requestId;
        this.state.loading = true;
        this.state.error = "";
        try {
            const result = await this.orm.call(MODEL, "bootstrap", []);
            if (requestId !== this.requestId) { return; }
            this.state.companies = result.companies;
            if (!result.companies.length) {
                this.state.error = this.labels.noCompanies;
                return;
            }
            const previous = this.props.reportState?.nativeCashPreview;
            const available = result.companies.some(({ id }) => id === previous?.options?.company_id);
            this.state.draft = snapshot(available ? previous.options : result.options);
            this.state.month = this.state.draft.months[0];
            this.state.folded = available ? { ...previous.folded } : {};
        } catch {
            if (requestId === this.requestId) { this.state.error = this.labels.loadError; }
        } finally {
            if (requestId === this.requestId) { this.state.loading = false; }
        }
        if (requestId === this.requestId && !this.state.error && this.state.draft) {
            await this.apply();
        }
    }

    async apply() {
        if (!this.state.draft || this.state.loading || this.state.drilling || this.state.exporting) { return; }
        const requestId = ++this.requestId;
        const options = snapshot(this.state.draft);
        this.state.loading = true;
        this.state.error = "";
        try {
            const result = await this.orm.call(MODEL, "load_report", [options]);
            if (requestId !== this.requestId) { return; }
            const folded = Object.fromEntries(result.lines.filter((line) => line.unfoldable).map((line) => [
                line.id, this.state.folded[line.id] ?? !line.unfolded,
            ]));
            this.state.payload = result;
            this.state.applied = options;
            this.state.folded = folded;
        } catch (error) {
            if (requestId !== this.requestId) { return; }
            const serverMessage = error?.data?.name === "odoo.exceptions.UserError" && error.data.message;
            this.state.error = typeof serverMessage === "string" && serverMessage.trim()
                ? serverMessage : this.labels.loadError;
        } finally {
            if (requestId === this.requestId) { this.state.loading = false; }
        }
    }

    changeCompany(event) { this.state.draft.company_id = Number(event.target.value); }
    changeVat(event) { this.state.draft.include_tax = event.target.checked; }
    changeMonth(event) {
        this.state.month = event.target.value;
        this.state.monthError = "";
    }
    monthLabel(month) { return this.monthFormatter.format(new Date(`${month}-01T00:00:00Z`)); }
    columnLabel(column) { return column.baseer_month ? this.monthLabel(column.baseer_month) : column.name; }
    addMonth() { this.selectMonth(false); }
    replaceMonths() { this.selectMonth(true); }
    selectMonth(replace) {
        const month = this.state.month;
        if (!MONTH.test(month)) {
            this.state.monthError = this.labels.invalidMonth;
            return;
        }
        const months = replace ? [month] : [...new Set([...this.state.draft.months, month])].sort();
        if (months.length > 12) {
            this.state.monthError = this.labels.maxMonths;
            return;
        }
        if (monthIndex(months.at(-1)) - monthIndex(months[0]) >= 24) {
            this.state.monthError = this.labels.monthSpan;
            return;
        }
        this.state.draft.months = months;
        this.state.monthError = "";
    }
    removeMonth(month) {
        if (this.state.draft.months.length <= 1) { return; }
        this.state.draft.months = this.state.draft.months.filter((selected) => selected !== month);
        this.state.monthError = "";
    }

    exactValue(line, column) {
        return this.state.payload.meta.exact_rows?.[line.id]?.[column.expression_label];
    }
    displayValue(line, column) { return displayCashValue(this.exactValue(line, column), column.figure_type); }
    isDrillable(line, column) {
        return Boolean(line.meta?.baseer_source_drilldown && this.exactValue(line, column) != null);
    }
    toggleRow(line) { this.state.folded[line.id] = !this.state.folded[line.id]; }
    async drill(line, column) {
        if (!this.canUseResult || this.state.drilling || !this.isDrillable(line, column)) { return; }
        const requestId = this.requestId;
        const options = snapshot(this.state.applied);
        this.state.drilling = true;
        try {
            const result = await this.orm.call(MODEL, "drill_report", [options, line.id, column.expression_label]);
            if (requestId === this.requestId && this.canUseResult) { await this.action.doAction(result); }
        } catch {
            if (requestId === this.requestId) { this.notification.add(this.labels.drillError, { type: "danger" }); }
        } finally {
            if (requestId === this.requestId) { this.state.drilling = false; }
        }
    }
    async exportFile(format) {
        if (!this.canUseResult || this.state.exporting || !["xlsx", "pdf"].includes(format)) { return; }
        const requestId = this.requestId;
        const filters = JSON.stringify(snapshot(this.state.applied));
        this.state.exporting = true;
        try {
            await download({ url: "/baseer/cash_report/export", data: { filters, file_format: format } });
        } catch {
            if (requestId === this.requestId) { this.notification.add(this.labels.exportError, { type: "danger" }); }
        } finally {
            if (requestId === this.requestId) { this.state.exporting = false; }
        }
    }
}

registry.category("baseer_reports").add("cash_category_preview", {
    key: "cash_category_preview",
    label: TITLES,
    sequence: 65,
    kind: "component",
    component: CashMovementPreview,
    useActionState: true,
    groups: ["baseer_cash_report.group_cash_report_reader"],
});
