/** @odoo-module **/

import { Component, onWillStart, onWillUpdateProps, useExternalListener, useRef, useState } from "@odoo/owl";
import { ConfirmationDialog } from "@web/core/confirmation_dialog/confirmation_dialog";
import { _t } from "@web/core/l10n/translation";
import { registry } from "@web/core/registry";
import { user } from "@web/core/user";
import { useService } from "@web/core/utils/hooks";
import { useSetupAction } from "@web/search/action_hook";
import { listView } from "@web/views/list/list_view";
import { formView } from "@web/views/form/form_view";
import { EndDayArchive } from "./archive";
import { EndDayEntryDialog } from "./entry_dialogs";

const REPORT = "baseer.end.day.report";
const SESSION = "baseer.end.day.session.choice";
const METHOD = "baseer.end.day.method.choice";
const LINE = "baseer.end.day.line";
const TERMINAL = "baseer.end.day.terminal";
const PAYMENT = "baseer.end.day.payment";
const REPORT_FIELDS = [
    "business_date", "state", "session_choice_ids", "card_method_choice_ids", "note",
    "prepared_by_id", "currency_id", "deposit_amount", "skewer_deposit",
    "sales_total", "card_total", "terminal_total", "card_difference", "cash_total",
    "custody_total", "custody_remaining", "purchases_total", "purchases_ratio",
    "has_purchases_ratio", "purchases_month_total", "sales_month_total",
    "purchases_month_ratio", "has_purchases_month_ratio", "terminal_ids",
    "payment_line_ids", "cash_line_ids", "custody_line_ids",
];
const LINE_FIELDS = [
    "type", "item_id", "supplier_id", "employee_id", "is_advance", "amount",
    "invoice_reference", "note",
];
const numberFormat = new Intl.NumberFormat("en", {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
});

class EndDayWorkspace extends Component {
    static template = "baseer_end_of_day.Workspace";
    static components = { EndDayArchive };
    static props = ["archive?", "resId?", "updateActionState?", "*"];

    setup() {
        this.orm = useService("orm");
        this.action = useService("action");
        this.dialog = useService("dialog");
        this.notification = useService("notification");
        this.company = user.activeCompany;
        this.state = useState({
            id: null,
            report: {},
            input: {},
            sessions: [],
            methods: [],
            payments: [],
            terminals: [],
            cash: [],
            custody: [],
            busy: false,
            sessionSearch: "",
        });
        this.sessionSearchIndex = 0;
        this.pickers = [useRef("sessionsPicker"), useRef("methodsPicker")];
        useExternalListener(window, "click", this.closeOutsidePickers, { capture: true });
        useSetupAction({
            beforeLeave: ({ forceLeave } = {}) => this.beforeLeave(forceLeave),
            beforeUnload: (event) => {
                if (this.hasPendingChanges) {
                    event.preventDefault();
                    event.returnValue = "";
                }
            },
        });
        onWillStart(() => this.props.archive ? undefined : this.load(this.props.resId));
        onWillUpdateProps((props) => {
            if (!props.archive && props.resId !== this.props.resId && props.resId !== this.state.id) {
                return this.load(props.resId);
            }
        });
    }

    get confirmed() {
        return this.state.report.state === "confirmed";
    }

    closeOutsidePickers(event) {
        for (const { el } of this.pickers) {
            if (el?.open && !el.contains(event.target)) {
                el.open = false;
            }
        }
    }

    onPickerKeydown(event) {
        const picker = event.currentTarget;
        if (event.key === "Escape" && picker.open) {
            event.preventDefault();
            picker.open = false;
            picker.querySelector("summary").focus();
        }
    }

    async readRows(model, ids, fields) {
        return ids?.length ? this.orm.read(model, ids, fields) : [];
    }

    async load(id) {
        this.state.id = id || null;
        if (!id) {
            const defaults = await this.orm.call(REPORT, "default_get", [[
                "business_date", "deposit_amount", "skewer_deposit", "prepared_by_id",
            ]]);
            this.state.report = { ...defaults, state: "draft" };
            this.state.payments = [];
            this.state.terminals = [];
            this.state.cash = [];
            this.state.custody = [];
        } else {
            const [report] = await this.orm.read(REPORT, [id], REPORT_FIELDS);
            if (!report) {
                throw new Error(_t("This report is no longer available."));
            }
            const [payments, terminals, expenses] = await Promise.all([
                this.readRows(PAYMENT, report.payment_line_ids, ["payment_method_label", "amount"]),
                this.readRows(TERMINAL, report.terminal_ids, ["name", "amount"]),
                this.readRows(LINE, [...report.cash_line_ids, ...report.custody_line_ids], LINE_FIELDS),
            ]);
            this.state.report = report;
            this.state.payments = payments;
            this.state.terminals = terminals;
            this.state.cash = expenses.filter((line) => line.type === "cash");
            this.state.custody = expenses.filter((line) => line.type === "custody");
        }
        const data = this.state.report;
        this.state.input = {
            date: data.business_date || "",
            sessionIds: data.session_choice_ids || [],
            methodIds: data.card_method_choice_ids || [],
            deposit: data.deposit_amount || "",
            skewer: data.skewer_deposit || "",
            note: data.note || "",
        };
        this.savedInput = this.inputSignature();
        this.state.sessionSearch = "";
        const [sessions, methods] = await Promise.all([
            this.readSessions(""),
            this.orm.searchRead(METHOD, [["company_id", "=", this.company.id]], ["name"], {
                limit: 100,
                order: "name, id",
            }),
        ]);
        this.state.sessions = sessions;
        this.state.methods = methods;
    }

    inputSignature() {
        const { date, sessionIds, methodIds, deposit, skewer, note } = this.state.input;
        return JSON.stringify([date, sessionIds, methodIds, Number(deposit), Number(skewer), note || ""]);
    }

    get hasPendingChanges() {
        return !this.props.archive && !this.confirmed
            && Boolean(this.savedInput) && this.inputSignature() !== this.savedInput;
    }

    beforeLeave(forceLeave) {
        if (forceLeave || !this.hasPendingChanges) {
            return true;
        }
        if (this.state.busy) {
            return false;
        }
        return new Promise((resolve) => {
            this.dialog.add(ConfirmationDialog, {
                body: _t("Leave this report without saving your latest changes?"),
                confirmLabel: _t("Discard changes"),
                confirm: () => resolve(true),
                cancel: () => resolve(false),
            }, { onClose: () => resolve(false) });
        });
    }

    async readSessions(search) {
        const fields = ["name", "business_date"];
        const [recent, selected] = await Promise.all([
            this.orm.call(SESSION, "lookup_for_report_day", [this.state.input.date, search]),
            this.readRows(SESSION, this.state.input.sessionIds, fields),
        ]);
        return [...new Map([...recent, ...selected].map((session) => [session.id, session])).values()];
    }

    async searchSessions(event) {
        this.state.sessionSearch = event.target.value;
        await this.updateSessions();
    }

    async updateSessions() {
        const request = ++this.sessionSearchIndex;
        try {
            const rows = await this.readSessions(this.state.sessionSearch);
            if (request === this.sessionSearchIndex) {
                this.state.sessions = rows;
            }
        } catch (error) {
            if (request === this.sessionSearchIndex) {
                this.showError(error);
            }
        }
    }

    get availableSessions() {
        const { date, sessionIds } = this.state.input;
        return this.state.sessions.filter((row) => row.business_date === date || sessionIds.includes(row.id));
    }

    get sessionLabel() {
        const ids = this.state.input.sessionIds;
        const labels = this.state.sessions.filter((row) => ids.includes(row.id)).map((row) => row.name);
        return labels.join("، ") || _t("Select sessions");
    }

    get methodLabel() {
        const ids = this.state.input.methodIds;
        const labels = this.state.methods.filter((row) => ids.includes(row.id)).map((row) => row.name);
        return labels.join("، ") || _t("Select card methods");
    }

    async changeDate(event) {
        this.state.input.date = event.target.value;
        this.state.input.sessionIds = [];
        this.state.input.methodIds = [];
        this.state.sessions = [];
        await this.updateSessions();
    }

    toggleChoice(field, id, checked) {
        const values = this.state.input[field];
        this.state.input[field] = checked ? [...values, id] : values.filter((value) => value !== id);
    }

    showAmountPlaceholder(field) {
        if (Number(this.state.input[field]) === 0) {
            this.state.input[field] = "";
        }
    }

    money(value) {
        return numberFormat.format(value ?? 0);
    }

    showError(error) {
        this.notification.add(error?.data?.message || error?.message || _t("Could not update the report."), {
            type: "danger",
        });
    }

    async run(callback, rethrow = false) {
        if (this.state.busy) {
            return;
        }
        this.state.busy = true;
        try {
            await callback();
        } catch (error) {
            this.showError(error);
            if (rethrow) {
                throw error;
            }
        } finally {
            this.state.busy = false;
        }
    }

    async persistDraft() {
        const input = this.state.input;
        if (!input.date) {
            throw new Error(_t("Select the business date."));
        }
        const values = {
            business_date: input.date,
            session_choice_ids: [[6, 0, input.sessionIds]],
            card_method_choice_ids: [[6, 0, input.methodIds]],
            deposit_amount: Number(input.deposit) || 0,
            skewer_deposit: Number(input.skewer) || 0,
            note: input.note,
        };
        if (this.state.id) {
            await this.orm.write(REPORT, [this.state.id], values);
        } else {
            const [id] = await this.orm.create(REPORT, [values]);
            this.state.id = id;
            this.props.updateActionState?.({ resId: id });
        }
        this.savedInput = this.inputSignature();
        return this.state.id;
    }

    readSales() {
        return this.run(async () => this.load(await this.persistDraft()));
    }

    save() {
        return this.run(async () => {
            if (!this.state.input.sessionIds.length) {
                throw new Error(_t("Select the business date and at least one session."));
            }
            const id = await this.persistDraft();
            await this.orm.call(REPORT, "action_confirm", [[id]]);
            await this.load(id);
            this.notification.add(_t("Report saved."), { type: "success" });
        });
    }

    openEntry(kind, entry = null) {
        const model = kind === "terminal" ? TERMINAL : LINE;
        this.dialog.add(EndDayEntryDialog, {
            kind,
            companyId: this.company.id,
            currencyLabel: this.state.report.currency_id?.[1] || "",
            entry,
            onSave: (values) => this.run(async () => {
                const reportId = await this.persistDraft();
                if (entry) {
                    await this.orm.write(model, [entry.id], values);
                } else {
                    const context = kind === "terminal" ? {} : { type: kind };
                    await this.orm.create(model, [{ ...values, ...context, report_id: reportId }]);
                }
                await this.load(reportId);
            }, true),
            onRemove: entry ? () => this.run(async () => {
                const reportId = await this.persistDraft();
                await this.orm.unlink(model, [entry.id]);
                await this.load(reportId);
            }, true) : undefined,
        });
    }

    async sendAction(model, method, id) {
        await this.run(async () => {
            const result = await this.orm.call(model, method, [[id]]);
            if (result) {
                await this.action.doAction(result);
            }
        });
    }

    printThermal() {
        return this.sendAction(REPORT, "action_print_thermal", this.state.id);
    }

    printA4() {
        return this.sendAction(REPORT, "action_print_a4", this.state.id);
    }

    shareA4() {
        return this.sendAction(REPORT, "action_share_a4", this.state.id);
    }

    showArchive() {
        return this.action.switchView("list");
    }

    openReport(id) {
        return this.action.switchView("form", { resId: id });
    }

    newReport() {
        return this.openReport(false);
    }

    get expensePanels() {
        return [
            { kind: "cash", title: _t("Cash Expenses"), total: _t("Cash total"), rows: this.state.cash, amount: this.state.report.cash_total },
            { kind: "custody", title: _t("Petty cash purchases"), total: _t("Petty cash purchases"), rows: this.state.custody, amount: this.state.report.custody_total },
        ];
    }
}

registry.category("views").add("baseer_end_day_archive", {
    ...listView,
    Controller: EndDayWorkspace,
    props: (props) => ({ ...props, archive: true }),
});
registry.category("views").add("baseer_end_day_workspace", {
    ...formView,
    Controller: EndDayWorkspace,
    props: (props) => ({ ...props, archive: false }),
});
