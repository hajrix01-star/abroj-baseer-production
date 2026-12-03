/** @odoo-module **/
import { Component, onWillStart, useState } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { _t } from "@web/core/l10n/translation";
import { user } from "@web/core/user";
import { ALL_AMOUNTS, COLUMNS, GROUPS, buildDomain, formatRow, latestRecord, monthBounds, monthOptions } from "./ccc_helpers";

const MODEL = "baseer.custody.cash.check";
const fields = ["name", "date", "user_id", "representative_partner_id", "official_counted_incomplete", "official_counted_cash_note", ...ALL_AMOUNTS];

export class CustodyCashDashboard extends Component {
    static template = "baseer_custody_cash_check.Dashboard";
    static props = ["*"];
    setup() {
        this.orm = useService("orm");
        this.action = useService("action");
        this.notification = useService("notification");
        this.timeZone = user.context.tz || Intl.DateTimeFormat().resolvedOptions().timeZone || "Asia/Riyadh";
        const options = monthOptions({ timeZone: this.timeZone });
        const month = options[0].value;
        this.state = useState({ rows: [], representatives: [], months: options, month, filters: { ...monthBounds(month, this.timeZone), representative: "" }, capped: false, loading: true });
        this.requestId = 0;
        this.allRepresentatives = _t("كل المندوبين");
        this.groups = GROUPS.map((group) => ({ ...group, label: _t(group.label) }));
        this.columns = COLUMNS.map((col) => ({ ...col, label: _t(col.label), subtitle: col.subtitle ? _t(col.subtitle) : "" }));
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
            const [rows, groups, earliest] = await Promise.all([
                this.orm.searchRead(MODEL, buildDomain(this.state.filters), fields, { limit: 501, order: "date desc, id desc" }),
                this.orm.call(MODEL, "read_group", [[], ["representative_partner_id"], ["representative_partner_id"]], { lazy: false }),
                this.orm.searchRead(MODEL, [], ["date"], { limit: 1, order: "date asc, id asc" }),
            ]);
            if (request !== this.requestId) return;
            this.state.months = monthOptions({ timeZone: this.timeZone, earliestRecordDate: earliest[0]?.date });
            this.state.representatives = groups.filter((group) => group.representative_partner_id).map((group) => group.representative_partner_id).sort((a, b) => a[1].localeCompare(b[1]));
            this.state.capped = rows.length > 500;
            this.state.rows = rows.slice(0, 500).map(formatRow);
        } finally {
            if (request === this.requestId) this.state.loading = false;
        }
    }
    filterChanged() { return this.reload(); }
    monthChanged() {
        Object.assign(this.state.filters, this.state.month ? monthBounds(this.state.month, this.timeZone) : { from: "", to: "" });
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
