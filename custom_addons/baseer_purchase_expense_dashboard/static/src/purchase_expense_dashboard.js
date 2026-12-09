import { Component, onWillDestroy, onWillStart, onWillUpdateProps, useEffect, useRef, useState } from "@odoo/owl";
import { BaseerDashboardDateFilter, BaseerDateFilterDropdown } from "@baseer_sales_dashboard/dashboard_integration";
import { _t } from "@web/core/l10n/translation";
import { localization } from "@web/core/l10n/localization";
import { useService } from "@web/core/utils/hooks";

const coordinate = (value) => value === null || value === undefined ? null : Number(value);
const lastTwelveMonths = { type: "relative", period: "last_12_months" };
const businessErrors = new Set([
    "odoo.exceptions.UserError", "odoo.exceptions.ValidationError", "odoo.exceptions.AccessError",
]);

class PurchaseMovementDateFilterDropdown extends BaseerDateFilterDropdown {
    get dateOptions() {
        return super.dateOptions.filter((option) => option.type);
    }
}

class PurchaseMovementDateFilter extends BaseerDashboardDateFilter {
    static components = {
        ...BaseerDashboardDateFilter.components,
        DateFilterDropdown: PurchaseMovementDateFilterDropdown,
    };
}

export class BaseerPurchaseExpenseDashboard extends Component {
    static template = "baseer_purchase_expense_dashboard.PurchaseExpenseDashboard";
    static components = { PurchaseMovementDateFilter };
    static props = { dashboardId: Number, dateFilter: { type: [Object, { value: null }], optional: true } };

    setup() {
        this.orm = useService("orm");
        this.action = useService("action");
        this.state = useState({
            payload: null, loading: true, error: "",
            movement: null, movementLoading: true, movementError: "", movementDate: lastTwelveMonths,
        });
        this.rootRef = useRef("dashboard");
        this.movementRef = useRef("movementChart");
        this.generation = 0;
        this.movementGeneration = 0;
        this.chart = null;
        this.disposed = false;
        onWillStart(() => {
            this.load();
            this.loadMovement();
        });
        onWillUpdateProps((nextProps) => {
            const newDashboard = nextProps.dashboardId !== this.props.dashboardId;
            if (newDashboard || nextProps.dateFilter !== this.props.dateFilter) {
                this.load(nextProps);
            }
            if (newDashboard) {
                this.state.movementDate = lastTwelveMonths;
                this.loadMovement(nextProps.dashboardId);
            }
        });
        useEffect(() => {
            this.drawMovementChart();
            return () => this.destroyChart();
        }, () => [this.state.movement, this.movementRef.el]);
        onWillDestroy(() => {
            this.disposed = true;
            this.destroyChart();
        });
    }

    get labels() {
        return {
            title: _t("Supplier bills and expenses"),
            subtitle: _t("Posted supplier bills and refunds in the active company"),
            count: _t("Documents"), total: _t("Total purchases and expenses"),
            residual: _t("Unpaid balance"), paid: _t("Paid"),
            taxBasis: _t("All amounts include tax"),
            timeline: _t("Monthly movement"), timelineNote: _t("Purchases and settlements by invoice month, including tax"),
            timelineAccessible: _t("Monthly purchases, paid amounts and purchase-to-sales ratio"),
            movementDate: _t("Monthly movement period"), movementLoading: _t("Loading monthly movement…"),
            movementError: _t("Monthly movement could not be loaded."),
            movementEmpty: _t("No amounts to display for this period."), movementSettled: _t("Settled on invoices"),
            movementDetails: _t("Monthly values"), movementSales: _t("Sales"),
            movementPurchases: _t("Purchases"), movementRatio: _t("Purchase-to-sales ratio"),
            movementSalesAccess: _t("Your current permissions do not include sales for this chart."),
            movementSalesUnavailable: _t("Sales could not be determined for this period."),
            movementRatioNote: _t("The ratio is shown for months with positive sales, including tax."),
            vendors: _t("Top suppliers"), vendor: _t("Supplier"), categories: _t("Purchase categories"), category: _t("Category"),
            grossAmount: _t("Amount including tax"), salesRatio: _t("Share of approved sales including tax"),
            ratioBasis: _t("Supplier cost including tax ÷ approved sales including tax"),
            categoryNote: _t("Stored spend allocations, grouped by analytic plan and account; missing shares remain unclassified"),
            ratioUnavailable: _t("No approved gross sales were recorded for this period, so purchase-to-sales percentages are unavailable."),
            noVendors: _t("No suppliers in the selected period."), noCategories: _t("No purchase lines in the selected period."),
            month: _t("Month"), refresh: _t("Refresh"), source: _t("View source bills"),
            loading: _t("Loading supplier bills…"), retry: _t("Try again"),
            empty: _t("No posted supplier bills or refunds in this period."),
            currencyNotice: _t("supplier bills in a foreign currency are excluded because this view does not mix currencies."),
        };
    }

    get hasData() { return (this.state.payload?.cards?.count?.value || 0) > 0; }
    get canRenderChart() { return Boolean(globalThis.Chart); }
    get period() {
        const value = this.state.payload?.filters;
        return value ? `${value.date_from} — ${value.date_to}` : "";
    }

    get movementPeriod() {
        const value = this.state.movement?.filters;
        return value ? `${value.date_from} — ${value.date_to}` : "";
    }

    async load(props = this.props) {
        const generation = ++this.generation;
        this.state.loading = true;
        this.state.error = "";
        try {
            const payload = await this.orm.call("spreadsheet.dashboard", "get_baseer_supplier_bill_metrics", [
                [props.dashboardId], { native: props.dateFilter ?? null },
            ], { include_timeline: false });
            if (!this.disposed && generation === this.generation) { this.state.payload = payload; }
        } catch (error) {
            if (!this.disposed && generation === this.generation) {
                this.state.error = (businessErrors.has(error?.data?.name) && error.data.message) ||
                    _t("The dashboard could not be loaded. Please try again.");
            }
        } finally {
            if (!this.disposed && generation === this.generation) { this.state.loading = false; }
        }
    }

    updateMovementDate(value) {
        this.state.movementDate = value || lastTwelveMonths;
        this.loadMovement();
    }

    async loadMovement(dashboardId = this.props.dashboardId) {
        const generation = ++this.movementGeneration;
        this.state.movementLoading = true;
        this.state.movementError = "";
        this.state.movement = null;
        try {
            const movement = await this.orm.call("spreadsheet.dashboard", "get_baseer_supplier_bill_movement", [
                [dashboardId], { native: this.state.movementDate },
            ]);
            if (!this.disposed && generation === this.movementGeneration) { this.state.movement = movement; }
        } catch (error) {
            if (!this.disposed && generation === this.movementGeneration) {
                this.state.movementError = (businessErrors.has(error?.data?.name) && error.data.message) ||
                    this.labels.movementError;
            }
        } finally {
            if (!this.disposed && generation === this.movementGeneration) { this.state.movementLoading = false; }
        }
    }

    destroyChart() {
        this.chart?.destroy();
        this.chart = null;
    }

    drawMovementChart() {
        this.destroyChart();
        const ChartConstructor = globalThis.Chart;
        const movement = this.state.movement;
        if (!ChartConstructor || !this.movementRef.el || !movement?.has_data || this.disposed) { return; }
        const rows = movement.timeline;
        const hasRatios = rows.some((row) => row.sales_ratio.available);
        const rtl = localization.direction === "rtl";
        const font = getComputedStyle(this.rootRef.el).fontFamily;
        const currency = movement.company.currency;
        this.chart = new ChartConstructor(this.movementRef.el, {
            type: "bar",
            data: {
                labels: rows.map((row) => row.label),
                datasets: [{
                    type: "bar", label: this.labels.total, metric: "total", order: 2, yAxisID: "y",
                    data: rows.map((row) => coordinate(row.total.value)),
                    borderColor: "#3385c4", backgroundColor: "#69afe5",
                    borderWidth: 0, borderRadius: 2, maxBarThickness: 42, spanGaps: false,
                }, {
                    type: "line", label: this.labels.movementSettled, metric: "paid", order: 1, yAxisID: "y",
                    data: rows.map((row) => coordinate(row.paid.value)),
                    borderColor: "#ba7428", backgroundColor: "#ba7428", borderWidth: 2,
                    pointRadius: 2, pointHoverRadius: 6, tension: 0, fill: false, spanGaps: false,
                }, ...(hasRatios ? [{
                    type: "line", label: this.labels.movementRatio, metric: "sales_ratio", order: 0,
                    yAxisID: "percentage", data: rows.map((row) => coordinate(row.sales_ratio.value)),
                    borderColor: "#6941a5", backgroundColor: "#6941a5", borderWidth: 2,
                    pointRadius: 3, pointHoverRadius: 6, tension: 0, fill: false, spanGaps: false,
                }] : [])],
            },
            options: {
                responsive: true, maintainAspectRatio: false, animation: false,
                font: { family: font }, interaction: { mode: "index", intersect: false },
                plugins: {
                    legend: { display: true, position: "top", rtl, textDirection: rtl ? "rtl" : "ltr", onClick: () => {}, labels: { boxWidth: 18, boxHeight: 8, padding: 18, font: { family: font, size: 12 } } },
                    tooltip: {
                        rtl, textDirection: rtl ? "rtl" : "ltr", titleFont: { family: font }, bodyFont: { family: font },
                        callbacks: {
                            label: (context) => {
                                const metric = context.dataset.metric;
                                const amount = rows[context.dataIndex][metric].display;
                                const unit = metric === "sales_ratio" ? "%" : ` ${currency}`;
                                return `${context.dataset.label}: ${amount}${unit}`;
                            },
                        },
                    },
                },
                scales: {
                    x: { grid: { display: false }, ticks: { maxRotation: 0, autoSkip: true, maxTicksLimit: 7, font: { family: font, size: 11 } } },
                    y: {
                        position: rtl ? "right" : "left", beginAtZero: true,
                        grid: { color: "rgba(128,128,128,0.12)" },
                        ticks: { callback: (value) => String(value), font: { family: font, size: 11 } },
                    },
                    percentage: {
                        axis: "y", display: hasRatios, position: rtl ? "left" : "right", beginAtZero: true,
                        grid: { drawOnChartArea: false },
                        ticks: { callback: (value) => `${value}%`, font: { family: font, size: 11 } },
                    },
                },
            },
        });
    }

    openSources() {
        if (this.state.payload?.source_action) { return this.action.doAction(this.state.payload.source_action); }
    }
}
