/** @odoo-module **/

import { Component, onMounted, onPatched, onWillDestroy, useRef, useState } from "@odoo/owl";
import { _t } from "@web/core/l10n/translation";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";

const REPORT = "baseer.end.day.report";
const LINE = "baseer.end.day.line";
const NUMBER_FORMAT = new Intl.NumberFormat("en-US", {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
});

export class EndDayManagementSummary extends Component {
    static template = "baseer_end_of_day.EndDayManagementSummary";
    static props = ["*"];

    setup() {
        this.orm = useService("orm");
        this.action = useService("action");
        this.notification = useService("notification");
        this.summaryRequest = 0;
        this.detailsRequest = 0;
        this.detailsHeading = useRef("detailsHeading");
        this.revealDetails = false;
        this.state = useState({
            from: "",
            to: "",
            reportState: "confirmed",
            summary: null,
            summaryLoading: true,
            summaryError: false,
            selected: null,
            source: "all",
            billStatus: "all",
            details: null,
            detailsLoading: false,
            detailsError: false,
            openingBill: false,
        });
        this.billLabels = {
            none: _t("No bill"),
            pending: _t("Bill needs review"),
            draft: _t("Draft"),
            posted: _t("Posted"),
            cancel: _t("Cancelled"),
        };
        this.billStatuses = Object.keys(this.billLabels);
        this.sourceLabels = { cash: _t("Cash"), custody: _t("Custody") };
        onMounted(() => this.loadSummary());
        onPatched(() => {
            if (this.revealDetails && this.detailsHeading.el) {
                this.revealDetails = false;
                this.detailsHeading.el.focus();
            }
        });
        onWillDestroy(() => {
            this.summaryRequest++;
            this.detailsRequest++;
        });
    }

    get rangeError() {
        return Boolean(this.state.from && this.state.to && this.state.from > this.state.to);
    }

    money(value) {
        return value == null ? "—" : NUMBER_FORMAT.format(value);
    }

    dateLabel(value) {
        return value ? value.split("-").reverse().join("/") : "—";
    }

    get cards() {
        const values = this.state.summary.cards;
        return [
            { key: "report_count", label: _t("Reports"), value: values.report_count, count: true },
            { key: "sales", label: _t("Session sales"), value: values.sales },
            { key: "cash_expenses", label: _t("Cash expenses"), value: values.cash_expenses },
            { key: "custody_expenses", label: _t("Custody expenses"), value: values.custody_expenses },
            { key: "remaining_custody", label: _t("Remaining custody"), value: values.remaining_custody },
            { key: "remaining_cash", label: _t("Remaining cash"), value: values.remaining_cash },
        ];
    }

    pageCount(data) {
        return Math.max(1, Math.ceil(data.total_count / data.page_size));
    }

    setSummaryFilter(key, event) {
        this.state[key] = event.target.value;
        this.loadSummary();
    }

    setDetailsFilter(key, event) {
        this.state[key] = event.target.value;
        this.loadDetails();
    }

    async loadSummary(page = 0) {
        const request = ++this.summaryRequest;
        this.detailsRequest++;
        this.state.summaryError = false;
        if (this.rangeError) {
            this.state.summaryLoading = false;
            return;
        }
        this.state.summaryLoading = true;
        try {
            const summary = await this.orm.call(REPORT, "get_management_summary", [], {
                date_from: this.state.from || false,
                date_to: this.state.to || false,
                report_state: this.state.reportState,
                page,
            });
            if (request !== this.summaryRequest) {
                return;
            }
            this.state.from = summary.date_from;
            this.state.to = summary.date_to;
            this.state.reportState = summary.report_state;
            this.state.summary = summary;
            this.selectReport(summary.reports[0] || null);
        } catch {
            if (request === this.summaryRequest) {
                this.state.summaryError = true;
            }
        } finally {
            if (request === this.summaryRequest) {
                this.state.summaryLoading = false;
            }
        }
    }

    selectReport(row, reveal = false) {
        this.revealDetails = reveal;
        this.state.selected = row;
        this.state.source = "all";
        this.state.billStatus = "all";
        this.state.details = null;
        this.state.detailsLoading = false;
        this.state.detailsError = false;
        if (row) {
            this.loadDetails();
        }
    }

    async loadDetails(page = 0) {
        const request = ++this.detailsRequest;
        this.state.detailsError = false;
        this.state.detailsLoading = true;
        try {
            const details = await this.orm.call(REPORT, "get_management_report_details", [this.state.selected.id], {
                source: this.state.source,
                bill_status: this.state.billStatus,
                page,
            });
            if (request === this.detailsRequest) {
                this.state.details = details;
            }
        } catch {
            if (request === this.detailsRequest) {
                this.state.detailsError = true;
            }
        } finally {
            if (request === this.detailsRequest) {
                this.state.detailsLoading = false;
            }
        }
    }

    async openBill(line) {
        if (this.state.openingBill || !line.bill_can_open) {
            return;
        }
        const request = this.detailsRequest;
        this.state.openingBill = true;
        try {
            const action = await this.orm.call(LINE, "action_open_vendor_bill", [[line.id]]);
            if (request === this.detailsRequest && action) {
                await this.action.doAction(action);
            }
        } catch {
            if (request === this.detailsRequest) {
                this.notification.add(_t("Could not open the supplier bill."), { type: "warning" });
            }
        } finally {
            this.state.openingBill = false;
        }
    }

    openReport() {
        return this.action.doAction({
            type: "ir.actions.act_window",
            name: _t("End-of-Day Report"),
            res_model: REPORT,
            res_id: this.state.selected.id,
            views: [[false, "form"]],
            target: "current",
        });
    }
}

registry.category("actions").add("baseer_end_of_day.management_summary", EndDayManagementSummary);
