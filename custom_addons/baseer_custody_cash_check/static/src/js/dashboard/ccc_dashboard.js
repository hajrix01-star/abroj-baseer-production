/** @odoo-module **/
import { Component, onWillStart, useState } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { _t } from "@web/core/l10n/translation";
import { AMOUNTS, buildDomain, formatRow, latestRecord } from "./ccc_helpers";

const MODEL = "baseer.custody.cash.check";
const fields = ["name", "date", "user_id", "representative_partner_id", ...AMOUNTS];
const localDate = (date) => `${date.getFullYear()}-${`${date.getMonth() + 1}`.padStart(2, "0")}-${`${date.getDate()}`.padStart(2, "0")}`;

export class CustodyCashDashboard extends Component {
    static template = "baseer_custody_cash_check.Dashboard";
    static props = ["*"];
    setup() {
        this.orm = useService("orm");
        this.action = useService("action");
        this.notification = useService("notification");
        this.state = useState({ rows: [], representatives: [], filters: { from: "", to: "", representative: "" }, capped: false, loading: true, quick: "all" });
        this.requestId = 0;
        this.allRepresentatives = _t("كل المندوبين");
        this.cards = [
            { key: "rep_remaining", label: _t("الباقي مع المندوب") },
            { key: "till_remaining", label: _t("الكاش في الصندوق") },
            { key: "custody_difference", label: _t("فرق العهدة") },
            { key: "cash_difference", label: _t("فرق الصندوق") },
        ];
        onWillStart(() => this.reload());
    }
    get latest() { return latestRecord(this.state.rows); }
    async reload() {
        const request = ++this.requestId;
        this.state.loading = true;
        try {
            const [rows, groups] = await Promise.all([
                this.orm.searchRead(MODEL, buildDomain(this.state.filters), fields, { limit: 501, order: "date desc, id desc" }),
                this.orm.call(MODEL, "read_group", [[], ["representative_partner_id"], ["representative_partner_id"]], { lazy: false }),
            ]);
            if (request !== this.requestId) return;
            this.state.representatives = groups.filter((group) => group.representative_partner_id).map((group) => group.representative_partner_id).sort((a, b) => a[1].localeCompare(b[1]));
            this.state.capped = rows.length > 500;
            this.state.rows = rows.slice(0, 500).map(formatRow);
        } finally {
            if (request === this.requestId) this.state.loading = false;
        }
    }
    filterChanged() { this.state.quick = "custom"; return this.reload(); }
    quickFilter(kind) {
        const today = new Date();
        let start = new Date(today);
        if (kind === "week") start.setDate(start.getDate() - 6);
        if (kind === "month") start.setDate(1);
        this.state.filters.from = kind === "all" ? "" : localDate(start);
        this.state.filters.to = kind === "all" ? "" : localDate(today);
        this.state.quick = kind;
        return this.reload();
    }
    onRowKeydown(ev, id) {
        if (ev.key === "Enter" || ev.key === " ") {
            ev.preventDefault();
            this.openDialog(id);
        }
    }
    async openDialog(id = false) {
        const action = await this.orm.call(MODEL, id ? "action_open_dialog" : "action_new_dialog", id ? [[id]] : [[]]);
        await this.action.doAction(action, { onClose: () => this.reload() });
    }
    async exportRows(method) {
        if (!this.state.rows.length || this.state.loading) return;
        const action = await this.orm.call(MODEL, method, [this.state.rows.map((row) => row.id)]);
        if (action) await this.action.doAction(action);
        else this.notification.add(_t("تعذر تصدير السجلات"), { type: "warning" });
    }
}
registry.category("actions").add("baseer_ccc_dashboard", CustodyCashDashboard);
