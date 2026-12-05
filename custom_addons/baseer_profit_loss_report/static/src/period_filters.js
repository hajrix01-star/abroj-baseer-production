/** @odoo-module **/

import { Component, useState } from "@odoo/owl";
import { Dropdown } from "@web/core/dropdown/dropdown";
import { DropdownItem } from "@web/core/dropdown/dropdown_item";
import { useDropdownState } from "@web/core/dropdown/dropdown_hooks";

const MS_PER_DAY = 86400000;
const ISO_DATE_RE = /^(\d{4})-(\d{2})-(\d{2})$/;
const MAX_CUSTOM_SPAN_DAYS = 366;
const YEAR_LIST_COUNT = 6;
const MAX_LOOKBACK_YEARS = 10;

const LABELS = {
    ar: {
        period: "الفترة",
        month: "الشهر",
        quarter: "الربع",
        fiscal_year: "السنة",
        custom: "مخصص",
        months: [
            "يناير", "فبراير", "مارس", "أبريل", "مايو", "يونيو",
            "يوليو", "أغسطس", "سبتمبر", "أكتوبر", "نوفمبر", "ديسمبر",
        ],
        quarters: [
            { index: 1, label: "الربع الأول", short: "ربع 1", sub: "يناير – مارس", firstMonth: "01" },
            { index: 2, label: "الربع الثاني", short: "ربع 2", sub: "أبريل – يونيو", firstMonth: "04" },
            { index: 3, label: "الربع الثالث", short: "ربع 3", sub: "يوليو – سبتمبر", firstMonth: "07" },
            { index: 4, label: "الربع الرابع", short: "ربع 4", sub: "أكتوبر – ديسمبر", firstMonth: "10" },
        ],
        thisMonth: "هذا الشهر",
        lastMonth: "الشهر الماضي",
        thisQuarter: "هذا الربع",
        lastQuarter: "الربع الماضي",
        currentTag: "الحالية",
        fromDate: "من تاريخ",
        toDate: "إلى تاريخ",
        apply: "تطبيق",
        reset: "إعادة ضبط",
        previous: "السابق",
        next: "التالي",
        prevYear: "السنة السابقة",
        nextYear: "السنة التالية",
        basis: "الأساس",
        basisShortPayment: "الدفع الفعلي",
        basisShortAccrual: "المحاسبي",
        basisPaymentTitle: "تاريخ الدفع الفعلي",
        basisPaymentSub: "يُحتسب عند السداد الفعلي",
        basisAccrualTitle: "الأساس المحاسبي",
        basisAccrualSub: "يُحتسب بتاريخ القيد المحاسبي",
        errMissingDates: "حدد تاريخي البداية والنهاية",
        errInvalidRange: "تاريخ البداية بعد تاريخ النهاية",
        errMaxSpan: "الحد الأقصى للفترة 366 يومًا",
    },
    en: {
        period: "Period",
        month: "Month",
        quarter: "Quarter",
        fiscal_year: "Year",
        custom: "Custom",
        months: [
            "Jan", "Feb", "Mar", "Apr", "May", "Jun",
            "Jul", "Aug", "Sep", "Oct", "Nov", "Dec",
        ],
        quarters: [
            { index: 1, label: "Q1", short: "Q1", sub: "Jan – Mar", firstMonth: "01" },
            { index: 2, label: "Q2", short: "Q2", sub: "Apr – Jun", firstMonth: "04" },
            { index: 3, label: "Q3", short: "Q3", sub: "Jul – Sep", firstMonth: "07" },
            { index: 4, label: "Q4", short: "Q4", sub: "Oct – Dec", firstMonth: "10" },
        ],
        thisMonth: "This month",
        lastMonth: "Last month",
        thisQuarter: "This quarter",
        lastQuarter: "Last quarter",
        currentTag: "Current",
        fromDate: "From date",
        toDate: "To date",
        apply: "Apply",
        reset: "Reset",
        previous: "Previous",
        next: "Next",
        prevYear: "Previous year",
        nextYear: "Next year",
        basis: "Basis",
        basisShortPayment: "Payment date",
        basisShortAccrual: "Accrual",
        basisPaymentTitle: "Payment date",
        basisPaymentSub: "Recognized when payment is made",
        basisAccrualTitle: "Accrual",
        basisAccrualSub: "Recognized on accounting entry date",
        errMissingDates: "Select both start and end dates",
        errInvalidRange: "Start date is after end date",
        errMaxSpan: "Maximum period is 366 days",
    },
};

function pad2(value) {
    return String(value).padStart(2, "0");
}

function parseIsoDate(iso) {
    if (typeof iso !== "string") {
        return null;
    }
    const match = ISO_DATE_RE.exec(iso);
    if (!match) {
        return null;
    }
    return {
        year: Number(match[1]),
        month: Number(match[2]),
        day: Number(match[3]),
    };
}

function localTodayIso() {
    const now = new Date();
    return `${now.getFullYear()}-${pad2(now.getMonth() + 1)}-${pad2(now.getDate())}`;
}

function monthAnchor(year, month) {
    return `${year}-${pad2(month)}-01`;
}

function quarterAnchor(year, quarterIndex) {
    const firstMonth = (quarterIndex - 1) * 3 + 1;
    return `${year}-${pad2(firstMonth)}-01`;
}

function fiscalYearAnchor(year) {
    // Companies use a calendar fiscal year; the server resolves the full year from Dec 31.
    return `${year}-12-31`;
}

export class PeriodBasisFilters extends Component {
    static template = "baseer_profit_loss_report.PeriodBasisFilters";
    static components = { Dropdown, DropdownItem };
    static props = {
        filters: Object,
        primaryPeriod: { type: Object, optional: true },
        lang: String,
        loading: { type: Boolean, optional: true },
        defaults: { type: Object, optional: true },
        today: { type: String, optional: true },
        onSelectPeriod: Function,
        onApplyCustom: Function,
        onNavigate: Function,
        onSetBasis: Function,
        onReset: Function,
    };

    setup() {
        this.customDropdownState = useDropdownState();
        this.state = useState({
            monthYear: this.todayYear,
            quarterYear: this.todayYear,
            customFrom: "",
            customTo: "",
            customError: "",
        });
    }

    get isRtl() {
        return this.props.lang === "ar";
    }

    get labels() {
        return this.isRtl ? LABELS.ar : LABELS.en;
    }

    get prevIcon() {
        return this.isRtl ? "fa fa-chevron-right" : "fa fa-chevron-left";
    }

    get nextIcon() {
        return this.isRtl ? "fa fa-chevron-left" : "fa fa-chevron-right";
    }

    get todayIso() {
        return parseIsoDate(this.props.today) ? this.props.today : localTodayIso();
    }

    get todayParts() {
        return parseIsoDate(this.todayIso);
    }

    get todayYear() {
        return this.todayParts.year;
    }

    get todayMonth() {
        return this.todayParts.month;
    }

    get todayQuarter() {
        return Math.floor((this.todayMonth - 1) / 3) + 1;
    }

    get minYear() {
        return this.todayYear - MAX_LOOKBACK_YEARS;
    }

    get activeKind() {
        return this.props.filters?.period?.kind || "month";
    }

    get currentBasis() {
        return this.props.filters?.recognition_basis || "payment";
    }

    get appliedStartParts() {
        const startIso = this.props.primaryPeriod?.date_from || this.props.filters?.period?.anchor_date || "";
        return parseIsoDate(startIso);
    }

    get selectedMonth() {
        if (this.activeKind !== "month" || !this.appliedStartParts) {
            return null;
        }
        return { year: this.appliedStartParts.year, month: this.appliedStartParts.month };
    }

    get selectedQuarter() {
        if (this.activeKind !== "quarter" || !this.appliedStartParts) {
            return null;
        }
        const quarter = Math.floor((this.appliedStartParts.month - 1) / 3) + 1;
        return { year: this.appliedStartParts.year, quarter };
    }

    get selectedYear() {
        if (this.activeKind !== "fiscal_year") {
            return null;
        }
        const yearParts = parseIsoDate(this.props.primaryPeriod?.date_to)
            || parseIsoDate(this.props.filters?.period?.anchor_date);
        return yearParts ? yearParts.year : null;
    }

    isActive(kind) {
        return this.activeKind === kind;
    }

    segmentText(kind) {
        if (!this.isActive(kind)) {
            return this.labels[kind];
        }
        const serverLabel = this.props.primaryPeriod?.display_label || this.props.primaryPeriod?.label;
        if (serverLabel) {
            return serverLabel;
        }
        if (kind === "month" && this.selectedMonth) {
            return `${this.labels.months[this.selectedMonth.month - 1]} ${this.selectedMonth.year}`;
        }
        if (kind === "quarter" && this.selectedQuarter) {
            const q = this.labels.quarters[this.selectedQuarter.quarter - 1];
            return `${q.short} ${this.selectedQuarter.year}`;
        }
        if (kind === "fiscal_year" && this.selectedYear) {
            return String(this.selectedYear);
        }
        if (kind === "custom") {
            const period = this.props.filters?.period || {};
            if (period.date_from && period.date_to) {
                return `${period.date_from} — ${period.date_to}`;
            }
        }
        return this.labels[kind];
    }

    get canPrevMonthYear() {
        return this.state.monthYear > this.minYear;
    }

    get canNextMonthYear() {
        return this.state.monthYear < this.todayYear;
    }

    get canPrevQuarterYear() {
        return this.state.quarterYear > this.minYear;
    }

    get canNextQuarterYear() {
        return this.state.quarterYear < this.todayYear;
    }

    get monthItems() {
        const year = this.state.monthYear;
        const selected = this.selectedMonth;
        return this.labels.months.map((label, idx) => {
            const month = idx + 1;
            const anchor = monthAnchor(year, month);
            const isSelected = Boolean(selected && selected.year === year && selected.month === month);
            const disabled = year > this.todayYear || (year === this.todayYear && month > this.todayMonth);
            const classes = ["o_baseer_plf_grid_item"];
            if (isSelected) {
                classes.push("is-selected");
            }
            if (disabled) {
                classes.push("is-disabled");
            }
            return {
                key: anchor,
                label,
                anchor,
                selected: isSelected,
                disabled,
                closingMode: disabled ? "none" : "all",
                className: classes.join(" "),
                attrs: disabled
                    ? { type: "button", disabled: true, "aria-disabled": "true", "data-anchor": anchor }
                    : { type: "button", "data-anchor": anchor },
            };
        });
    }

    get monthQuickActions() {
        const prevMonthYear = this.todayMonth === 1 ? this.todayYear - 1 : this.todayYear;
        const prevMonth = this.todayMonth === 1 ? 12 : this.todayMonth - 1;
        return [
            {
                key: "this_month",
                label: this.labels.thisMonth,
                anchor: monthAnchor(this.todayYear, this.todayMonth),
                attrs: { type: "button" },
            },
            {
                key: "last_month",
                label: this.labels.lastMonth,
                anchor: monthAnchor(prevMonthYear, prevMonth),
                attrs: { type: "button" },
            },
        ];
    }

    get quarterItems() {
        const year = this.state.quarterYear;
        const selected = this.selectedQuarter;
        return this.labels.quarters.map((q) => {
            const anchor = quarterAnchor(year, q.index);
            const isSelected = Boolean(selected && selected.year === year && selected.quarter === q.index);
            const disabled = year > this.todayYear || (year === this.todayYear && q.index > this.todayQuarter);
            const classes = ["o_baseer_plf_quarter_item"];
            if (isSelected) {
                classes.push("is-selected");
            }
            if (disabled) {
                classes.push("is-disabled");
            }
            return {
                key: anchor,
                label: q.label,
                sub: q.sub,
                anchor,
                selected: isSelected,
                disabled,
                closingMode: disabled ? "none" : "all",
                className: classes.join(" "),
                attrs: disabled
                    ? { type: "button", disabled: true, "aria-disabled": "true", "data-anchor": anchor }
                    : { type: "button", "data-anchor": anchor },
            };
        });
    }

    get quarterQuickActions() {
        const prevQuarterYear = this.todayQuarter === 1 ? this.todayYear - 1 : this.todayYear;
        const prevQuarter = this.todayQuarter === 1 ? 4 : this.todayQuarter - 1;
        return [
            {
                key: "this_quarter",
                label: this.labels.thisQuarter,
                anchor: quarterAnchor(this.todayYear, this.todayQuarter),
                attrs: { type: "button" },
            },
            {
                key: "last_quarter",
                label: this.labels.lastQuarter,
                anchor: quarterAnchor(prevQuarterYear, prevQuarter),
                attrs: { type: "button" },
            },
        ];
    }

    get yearItems() {
        const items = [];
        for (let offset = 0; offset < YEAR_LIST_COUNT; offset += 1) {
            const year = this.todayYear - offset;
            const anchor = fiscalYearAnchor(year);
            const isSelected = this.selectedYear === year;
            const disabled = year > this.todayYear;
            const classes = ["o_baseer_plf_year_item"];
            if (isSelected) {
                classes.push("is-selected");
            }
            if (disabled) {
                classes.push("is-disabled");
            }
            items.push({
                key: anchor,
                label: String(year),
                anchor,
                isCurrent: year === this.todayYear,
                selected: isSelected,
                disabled,
                closingMode: disabled ? "none" : "all",
                className: classes.join(" "),
                attrs: disabled
                    ? { type: "button", disabled: true, "aria-disabled": "true", "data-anchor": anchor }
                    : { type: "button", "data-anchor": anchor },
            });
        }
        return items;
    }

    get isPrevDisabled() {
        return Boolean(this.props.loading || this.activeKind === "custom");
    }

    get isNextDisabled() {
        if (this.props.loading || this.activeKind === "custom") {
            return true;
        }
        const dateTo = this.props.primaryPeriod?.date_to;
        return Boolean(dateTo && dateTo >= this.todayIso);
    }

    get basisTriggerText() {
        const shortLabel = this.currentBasis === "accrual"
            ? this.labels.basisShortAccrual
            : this.labels.basisShortPayment;
        return `${this.labels.basis}: ${shortLabel}`;
    }

    get basisItems() {
        return [
            {
                key: "payment",
                title: this.labels.basisPaymentTitle,
                sub: this.labels.basisPaymentSub,
                selected: this.currentBasis === "payment",
                className: this.currentBasis === "payment" ? "o_baseer_plf_basis_item is-selected" : "o_baseer_plf_basis_item",
                attrs: { type: "button" },
            },
            {
                key: "accrual",
                title: this.labels.basisAccrualTitle,
                sub: this.labels.basisAccrualSub,
                selected: this.currentBasis === "accrual",
                className: this.currentBasis === "accrual" ? "o_baseer_plf_basis_item is-selected" : "o_baseer_plf_basis_item",
                attrs: { type: "button" },
            },
        ];
    }

    get isModified() {
        const defaultKind = this.props.defaults?.period?.kind || "month";
        const defaultBasis = this.props.defaults?.recognition_basis || "payment";
        if (this.currentBasis !== defaultBasis) {
            return true;
        }
        if (this.activeKind !== defaultKind) {
            return true;
        }
        if (this.activeKind === "month") {
            const refParts = parseIsoDate(this.props.defaults?.period?.anchor_date) || this.todayParts;
            const current = this.selectedMonth;
            if (current && (current.year !== refParts.year || current.month !== refParts.month)) {
                return true;
            }
        }
        return false;
    }

    onOpen(kind) {
        if (kind === "month") {
            this.state.monthYear = this.selectedMonth ? this.selectedMonth.year : this.todayYear;
        } else if (kind === "quarter") {
            this.state.quarterYear = this.selectedQuarter ? this.selectedQuarter.year : this.todayYear;
        } else if (kind === "custom") {
            const period = this.props.filters?.period || {};
            const primary = this.props.primaryPeriod;
            this.state.customFrom = primary?.date_from || period.date_from || "";
            this.state.customTo = primary?.date_to || period.date_to || "";
            this.state.customError = "";
        }
    }

    stepMonthYear(delta) {
        const next = this.state.monthYear + delta;
        if (next >= this.minYear && next <= this.todayYear) {
            this.state.monthYear = next;
        }
    }

    stepQuarterYear(delta) {
        const next = this.state.quarterYear + delta;
        if (next >= this.minYear && next <= this.todayYear) {
            this.state.quarterYear = next;
        }
    }

    selectItem(kind, item) {
        if (item.disabled) {
            return;
        }
        this.props.onSelectPeriod(kind, item.anchor);
    }

    navigate(direction) {
        if (direction < 0 && this.isPrevDisabled) {
            return;
        }
        if (direction > 0 && this.isNextDisabled) {
            return;
        }
        this.props.onNavigate(this.activeKind, direction);
    }

    onCustomInput(field, ev) {
        this.state[field] = ev.target.value;
        this.state.customError = "";
    }

    applyCustom() {
        const from = this.state.customFrom;
        const to = this.state.customTo;
        if (!from || !to) {
            this.state.customError = this.labels.errMissingDates;
            return;
        }
        if (from > to) {
            this.state.customError = this.labels.errInvalidRange;
            return;
        }
        const spanDays = (Date.parse(to) - Date.parse(from)) / MS_PER_DAY;
        if (!Number.isFinite(spanDays) || spanDays >= MAX_CUSTOM_SPAN_DAYS) {
            this.state.customError = this.labels.errMaxSpan;
            return;
        }
        this.state.customError = "";
        this.props.onApplyCustom(from, to);
        this.customDropdownState.close();
    }
}
