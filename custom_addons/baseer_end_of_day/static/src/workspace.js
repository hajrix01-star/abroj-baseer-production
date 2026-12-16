/** @odoo-module **/

import { Component, onWillDestroy, onWillStart, onWillUpdateProps, useExternalListener, useRef, useState } from "@odoo/owl";
import { ConfirmationDialog } from "@web/core/confirmation_dialog/confirmation_dialog";
import { Dialog } from "@web/core/dialog/dialog";
import { _t } from "@web/core/l10n/translation";
import { registry } from "@web/core/registry";
import { user } from "@web/core/user";
import { useAutofocus, useService } from "@web/core/utils/hooks";
import { useSetupAction } from "@web/search/action_hook";
import { listView } from "@web/views/list/list_view";
import { formView } from "@web/views/form/form_view";
import { EndDayArchive } from "./archive";
import { EndDayManagementSummary } from "./summary";
import { EndDayEntryDialog, EndDayReceiptViewer, normalizeEndDayAmount } from "./entry_dialogs";
import { renderPurchaseInvoice } from "./print_invoice";

const REPORT = "baseer.end.day.report";
const SESSION = "baseer.end.day.session.choice";
const LINE = "baseer.end.day.line";
const TERMINAL = "baseer.end.day.terminal";
const PAYMENT_REFRESH_MS = 15000;
const MAX_DELETE_REASON_LENGTH = 400;
const DEVICE_AMOUNT_PATTERN = /^(?:\d+(?:\.\d{0,2})?|\.\d{1,2})$/;
const REPORT_FIELDS = [
    "business_date", "state", "can_delete_draft", "can_delete_confirmed", "session_choice_ids", "card_method_choice_ids", "note",
    "can_edit_confirmed", "correction_revision",
    "prepared_by_id", "currency_id", "deposit_amount", "skewer_deposit", "show_skewer_deposit",
    "sales_total", "card_total", "terminal_total", "card_difference", "cash_total",
    "custody_total", "custody_remaining", "purchases_total", "purchases_ratio",
    "has_purchases_ratio", "purchases_month_total", "sales_month_total",
    "purchases_month_ratio", "has_purchases_month_ratio", "terminal_ids",
    "cash_line_ids", "custody_line_ids",
];
const LINE_FIELDS = [
    "type", "item_id", "supplier_id", "employee_id", "is_advance", "amount",
    "weight_kg", "track_weight_kg", "invoice_reference", "note", "receipt_photo_ids",
    "gas_cylinder_count", "track_gas_cylinders",
    "vendor_bill_status", "vendor_bill_can_open", "vendor_bill_can_prepare", "deletable_vendor_bill_id",
];
const numberFormat = new Intl.NumberFormat("en", {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
});

function cents(value) {
    return Math.sign(value) * Math.round(Math.abs(value) * 100);
}

function expenseEntryKey() {
    if (crypto.randomUUID) {
        return crypto.randomUUID();
    }
    const bytes = crypto.getRandomValues(new Uint8Array(16));
    bytes[6] = (bytes[6] & 0x0f) | 0x40;
    bytes[8] = (bytes[8] & 0x3f) | 0x80;
    const hex = Array.from(bytes, (byte) => byte.toString(16).padStart(2, "0")).join("");
    return [hex.slice(0, 8), hex.slice(8, 12), hex.slice(12, 16), hex.slice(16, 20), hex.slice(20)].join("-");
}

class EndDayPendingDeleteModal extends Dialog {
    static props = { ...Dialog.props, pending: Boolean };

    onEscape() {
        if (!this.props.pending) {
            return super.onEscape();
        }
    }
}

class EndDayDeleteConfirmedDialog extends Component {
    static template = "baseer_end_of_day.EndDayDeleteConfirmedDialog";
    static components = { EndDayPendingDeleteModal };
    static props = { close: Function, onDelete: Function, onDeleted: Function, onOpenArchive: Function };

    setup() {
        this.state = useState({ reason: "", pending: false, error: "" });
        this.reasonId = `end-day-delete-reason-${this.env.dialogData.id}`;
        this.maxReasonLength = MAX_DELETE_REASON_LENGTH;
        useAutofocus({ refName: "deleteReason" });
    }

    get title() {
        return _t("Delete saved report");
    }

    get canDelete() {
        const reason = this.state.reason.trim();
        return reason.length > 0 && reason.length <= this.maxReasonLength && !this.state.pending;
    }

    async confirm() {
        if (!this.canDelete) {
            return;
        }
        this.state.pending = true;
        this.state.error = "";
        try {
            const deleted = await this.props.onDelete(this.state.reason.trim());
            if (deleted !== true) {
                this.state.error = _t("Could not confirm deletion. Try again or reopen the archive.");
                return;
            }
        } catch (error) {
            this.state.error = error?.data?.message || _t("Could not confirm deletion. Try again or reopen the archive.");
            return;
        } finally {
            this.state.pending = false;
        }
        this.props.close();
        await this.props.onDeleted();
    }

    async openArchive() {
        this.props.close();
        await this.props.onOpenArchive();
    }
}

class EndDayWorkspace extends Component {
    static template = "baseer_end_of_day.Workspace";
    static components = { EndDayArchive, EndDayManagementSummary };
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
            reconciliation: null,
            reconciliationError: "",
            expandedMethod: null,
            terminals: [],
            cash: [],
            custody: [],
            busy: false,
            sessionSearch: "",
            canViewManagementSummary: false,
            managementSummary: false,
            editingConfirmed: false,
        });
        this.sessionSearchIndex = 0;
        this.sessionsPicker = useRef("sessionsPicker");
        this.reconciliationRevision = 0;
        this.nextTerminalKey = 0;
        this.originalTerminals = new Map();
        useExternalListener(window, "click", this.closeOutsidePicker, { capture: true });
        useExternalListener(document, "visibilitychange", () => {
            if (!document.hidden && this.state.input.sessionIds?.length) {
                this.queueReconciliation(0);
            }
        });
        onWillDestroy(() => this.invalidateReconciliation());
        useSetupAction({
            beforeLeave: ({ forceLeave } = {}) => this.beforeLeave(forceLeave),
            beforeUnload: (event) => {
                if (this.hasPendingChanges) {
                    event.preventDefault();
                    event.returnValue = "";
                }
            },
        });
        onWillStart(() => Promise.all([
            this.loadManagementAccess(),
            this.props.archive ? undefined : this.load(this.props.resId),
        ]));
        onWillUpdateProps((props) => {
            if (!props.archive && props.resId !== this.props.resId && props.resId !== this.state.id) {
                this.state.managementSummary = false;
                return this.load(props.resId);
            }
        });
    }

    get confirmed() {
        return this.state.report.state === "confirmed";
    }

    get editable() {
        return !this.confirmed || this.state.editingConfirmed;
    }

    closeOutsidePicker(event) {
        const { el } = this.sessionsPicker;
        if (el?.open && !el.contains(event.target)) {
            el.open = false;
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

    async load(id, { keepEditing = false } = {}) {
        this.invalidateReconciliation();
        this.state.reconciliation = null;
        this.state.reconciliationError = "";
        this.state.expandedMethod = null;
        this.state.id = id || null;
        if (!id) {
            const defaults = await this.orm.call(REPORT, "default_get", [[
                "business_date", "deposit_amount", "skewer_deposit", "show_skewer_deposit", "prepared_by_id",
            ]]);
            this.state.report = { ...defaults, state: "draft" };
            this.state.terminals = [];
            this.state.cash = [];
            this.state.custody = [];
        } else {
            const [report] = await this.orm.read(REPORT, [id], REPORT_FIELDS);
            if (!report) {
                throw new Error(_t("This report is no longer available."));
            }
            const [terminals, expenses, reconciliation] = await Promise.all([
                this.readRows(TERMINAL, report.terminal_ids, ["name", "amount", "method_choice_id"]),
                this.readRows(LINE, [...report.cash_line_ids, ...report.custody_line_ids], LINE_FIELDS),
                report.state === "confirmed" ? this.orm.call(REPORT, "get_saved_reconciliation", [[id]]) : null,
            ]);
            this.state.report = report;
            this.state.reconciliation = reconciliation;
            this.state.terminals = terminals.map((device) => ({
                id: device.id,
                key: `saved-${device.id}`,
                name: device.name,
                amount: String(device.amount),
                methodId: device.method_choice_id?.[0] || false,
                methodName: device.method_choice_id?.[1] || "",
            }));
            this.state.cash = expenses.filter((line) => line.type === "cash");
            this.state.custody = expenses.filter((line) => line.type === "custody");
        }
        const data = this.state.report;
        this.state.editingConfirmed = Boolean(keepEditing && data.can_edit_confirmed);
        this.state.input = {
            date: data.business_date || "",
            sessionIds: data.session_choice_ids || [],
            methodIds: data.card_method_choice_ids || [],
            deposit: data.deposit_amount || "",
            skewer: data.skewer_deposit || "",
            note: data.note || "",
        };
        this.originalTerminals = new Map(this.state.terminals.map((device) => [device.id, { ...device }]));
        this.savedHeader = this.draftHeader();
        this.savedInput = this.inputSignature();
        this.state.sessionSearch = "";
        this.state.sessions = await this.readSessions("");
        if (!this.confirmed && this.state.input.sessionIds.length) {
            this.queueReconciliation(0);
        }
    }

    inputSignature() {
        const { date, sessionIds, methodIds, deposit, skewer, note } = this.state.input;
        const devices = this.state.terminals.filter((device) => device.id || device.amount.trim())
            .map(({ key, amount }) => [key, amount]);
        return JSON.stringify([date, sessionIds, methodIds, Number(deposit), Number(skewer), note || "", devices]);
    }

    get hasPendingChanges() {
        return !this.props.archive && this.editable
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

    async changeDate(event) {
        this.state.input.date = event.target.value;
        this.state.input.sessionIds = [];
        this.state.input.methodIds = [];
        this.state.sessions = [];
        this.refreshSelectedSessions();
        await this.updateSessions();
    }

    toggleSession(id, checked) {
        const { sessionIds } = this.state.input;
        this.state.input.sessionIds = checked ? [...sessionIds, id] : sessionIds.filter((value) => value !== id);
        this.refreshSelectedSessions();
    }

    refreshSelectedSessions() {
        this.state.reconciliation = null;
        this.state.reconciliationError = "";
        this.state.expandedMethod = null;
        this.queueReconciliation(80);
    }

    invalidateReconciliation() {
        clearTimeout(this.reconciliationTimer);
        this.reconciliationRevision++;
    }

    queueReconciliation(delay) {
        this.invalidateReconciliation();
        if (!this.confirmed && this.state.input.sessionIds.length) {
            const revision = this.reconciliationRevision;
            this.reconciliationTimer = setTimeout(() => this.readReconciliation(revision), delay);
        }
    }

    async readReconciliation(revision) {
        if (revision !== this.reconciliationRevision || document.hidden) {
            return;
        }
        if (this.reconciliationInFlight || this.state.busy) {
            this.reconciliationTimer = setTimeout(() => this.readReconciliation(revision), 240);
            return;
        }
        this.reconciliationInFlight = true;
        try {
            const data = await this.orm.call(REPORT, "preview_reconciliation", [
                this.state.input.date, this.state.input.sessionIds, [], this.state.id || false,
            ]);
            if (revision === this.reconciliationRevision) {
                this.state.reconciliation = data;
                this.state.reconciliationError = "";
                if (data.has_open_sessions) {
                    this.queueReconciliation(PAYMENT_REFRESH_MS);
                }
            }
        } catch (error) {
            if (revision === this.reconciliationRevision) {
                this.state.reconciliationError = error?.data?.message || _t("Could not refresh session payments.");
                this.queueReconciliation(PAYMENT_REFRESH_MS);
            }
        } finally {
            this.reconciliationInFlight = false;
        }
    }

    get paymentMethods() {
        const methods = this.state.reconciliation?.methods || [];
        if (!this.editable || !methods.length) {
            return methods;
        }
        const amountsByMethod = new Map();
        for (const device of this.state.terminals) {
            if (!device.methodId) {
                continue;
            }
            const amount = normalizeEndDayAmount(device.amount);
            if (!amount && !device.id) {
                continue;
            }
            const current = amountsByMethod.get(device.methodId);
            const total = current === null || !DEVICE_AMOUNT_PATTERN.test(amount)
                ? null : (current ?? 0) + cents(amount);
            amountsByMethod.set(device.methodId, total);
        }
        return methods.map((method) => {
            const amount = amountsByMethod.get(method.id);
            return {
                ...method,
                settled: amount == null ? null : amount / 100,
                difference: amount == null ? null : (amount - cents(method.recorded)) / 100,
            };
        });
    }

    get paymentDifference() {
        const methods = this.paymentMethods;
        const matched = methods.filter((method) => method.difference != null);
        return {
            amount: matched.length ? matched.reduce((total, method) => total + cents(method.difference), 0) / 100 : null,
            partial: matched.length > 0 && matched.length < methods.length,
        };
    }

    get canShowRatios() {
        const { reconciliation, report, input } = this.state;
        return this.confirmed || (reconciliation && report.business_date === input.date
            && reconciliation.sales_total === report.sales_total
            && input.sessionIds.length === report.session_choice_ids?.length
            && input.sessionIds.every((id) => report.session_choice_ids.includes(id)));
    }

    get legacyTerminals() {
        return this.state.terminals.filter((device) => !device.methodId);
    }

    get orphanedTerminals() {
        if (!this.state.reconciliation && this.state.input.sessionIds.length) {
            return [];
        }
        const methods = new Set(this.paymentMethods.map((method) => method.id));
        return this.state.terminals.filter((device) => device.methodId && (device.id || device.amount.trim())
            && !methods.has(device.methodId));
    }

    methodName(method) {
        const duplicate = this.state.reconciliation.methods.some((entry) => entry.id !== method.id && entry.name === method.name);
        return duplicate ? `${method.name} · ${method.id}` : method.name;
    }

    devicesFor(methodId) {
        return this.state.terminals.filter((device) => device.methodId === methodId);
    }

    toggleMethod(method) {
        const open = this.state.expandedMethod !== method.id;
        this.state.expandedMethod = open ? method.id : null;
        if (open && !this.devicesFor(method.id).length) {
            this.addDevice(method);
        }
    }

    addDevice(method) {
        if (!this.editable || !method.accepts_devices) {
            return;
        }
        const names = new Set(this.state.terminals.map((device) => device.name));
        let number = 1;
        while (names.has(String(number))) {
            number++;
        }
        this.addSettlement(method, String(number), "");
    }

    addSettlement(method, name, amount) {
        this.state.terminals.push({
            id: null, key: `new-${++this.nextTerminalKey}`, name, amount,
            methodId: method.id, methodName: method.name,
        });
    }

    editMethodSettlement(method, event) {
        const [entry] = this.devicesFor(method.id);
        const amount = event.target.value;
        if (entry) {
            if (amount === "") {
                this.removeDevice(entry);
            } else {
                this.editDevice(entry, event);
            }
        } else if (amount !== "") {
            this.addSettlement(method, `${method.name} · ${method.id}`, amount);
        }
    }

    editDevice(device, event) {
        device.amount = event.target.value;
    }

    removeDevice(device) {
        this.state.terminals = this.state.terminals.filter((entry) => entry.key !== device.key);
    }

    get deviceCommands() {
        const commands = [];
        const currentIds = new Set(this.state.terminals.map((device) => device.id));
        for (const [id, device] of this.originalTerminals) {
            if (device.methodId && !currentIds.has(id)) {
                commands.push([2, id, 0]);
            }
        }
        for (const device of this.state.terminals.filter((entry) => entry.methodId)) {
            const amount = normalizeEndDayAmount(device.amount);
            if (!amount && !device.id) {
                continue;
            }
            if (!DEVICE_AMOUNT_PATTERN.test(amount)) {
                throw new Error(_t("Enter a valid settlement amount."));
            }
            if (!device.id) {
                commands.push([0, 0, { name: device.name, amount, method_choice_id: device.methodId }]);
            } else if (Number(amount) !== Number(this.originalTerminals.get(device.id).amount)) {
                commands.push([1, device.id, { amount }]);
            }
        }
        return commands;
    }

    showAmountPlaceholder(field) {
        if (Number(this.state.input[field]) === 0) {
            this.state.input[field] = "";
        }
    }

    money(value) {
        return numberFormat.format(value ?? 0);
    }

    variance(value) {
        return value == null ? "—" : `${value > 0 ? "+" : ""}${this.money(value)}`;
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

    draftHeader() {
        const input = this.state.input;
        return {
            business_date: input.date,
            session_choice_ids: [[6, 0, input.sessionIds]],
            card_method_choice_ids: [[6, 0, input.methodIds]],
            deposit_amount: Number(input.deposit) || 0,
            ...(this.state.report.show_skewer_deposit ? { skewer_deposit: Number(input.skewer) || 0 } : {}),
            note: input.note,
        };
    }

    async persistReport({ confirm = false, field, command, draftBillId = false } = {}) {
        if (!this.state.input.date) {
            throw new Error(_t("Select the business date."));
        }
        const header = this.draftHeader();
        const values = this.state.id ? Object.fromEntries(Object.entries(header).filter(([key, value]) =>
            JSON.stringify(value) !== JSON.stringify(this.savedHeader?.[key]))) : header;
        const commands = this.deviceCommands;
        if (commands.length) {
            values.terminal_ids = commands;
        }
        if (field) {
            values[field] = [...(values[field] || []), command];
        }
        const expectedDevices = (values.terminal_ids || []).filter(([operation]) => operation !== 0)
            .map(([, id]) => {
                const original = this.originalTerminals.get(id);
                return { id, amount: original.amount, method_id: original.methodId };
            });
        if (this.state.editingConfirmed) {
            this.state.id = await this.orm.call(REPORT, "save_confirmed_correction", [
                [this.state.id], values, this.state.report.correction_revision, expectedDevices, draftBillId,
            ]);
        } else {
            this.state.id = await this.orm.call(REPORT, "save_reconciliation_report", [
                values, this.state.id || false, confirm, expectedDevices,
            ]);
        }
        this.props.updateActionState?.({ resId: this.state.id });
        return this.state.id;
    }

    save() {
        return this.run(async () => {
            if (!this.state.input.sessionIds.length) {
                throw new Error(_t("Select the business date and at least one session."));
            }
            await this.load(await this.persistReport({ confirm: true }));
            this.notification.add(_t("Report saved."), { type: "success" });
        });
    }

    startEditingConfirmed() {
        if (this.state.report.can_edit_confirmed) {
            this.state.editingConfirmed = true;
        }
    }

    async finishEditingConfirmed() {
        if (await this.beforeLeave(false)) {
            await this.run(() => this.load(this.state.id));
        }
    }

    canEditExpense(row) {
        return this.editable && (!this.confirmed || ["none", "pending"].includes(row.vendor_bill_status));
    }

    deleteVendorBillDraft(row) {
        this.dialog.add(ConfirmationDialog, {
            title: _t("Delete vendor bill draft"),
            body: _t("Delete the draft and its contents? The expense and its original photos will stay in the report."),
            confirmLabel: _t("Delete vendor bill draft"),
            confirm: () => this.run(async () => {
                const id = await this.persistReport({ draftBillId: row.deletable_vendor_bill_id });
                await this.load(id, { keepEditing: true });
                this.notification.add(_t("Vendor bill draft deleted."), { type: "success" });
            }, true),
        });
    }

    deleteDraft() {
        this.dialog.add(ConfirmationDialog, {
            title: _t("Delete draft"),
            body: _t("Delete this draft, its entries, and any linked vendor bill drafts?"),
            confirmLabel: _t("Delete draft"),
            confirm: () => this.run(async () => {
                await this.orm.unlink(REPORT, [this.state.id]);
                this.savedInput = null;
                this.invalidateReconciliation();
                await this.showArchive();
                this.notification.add(_t("Draft deleted."), { type: "success" });
            }, true),
        });
    }

    deleteConfirmed() {
        if (!this.state.report.can_delete_confirmed || this.state.busy) {
            return;
        }
        const reportId = this.state.id;
        this.dialog.add(EndDayDeleteConfirmedDialog, {
            onDelete: (reason) => this.orm.call(REPORT, "action_delete_confirmed", [[reportId], reason]),
            onOpenArchive: () => this.showArchive(),
            onDeleted: async () => {
                this.savedInput = null;
                this.state.report.can_delete_confirmed = false;
                this.invalidateReconciliation();
                this.notification.add(_t("Saved report deleted."), { type: "success" });
                await this.showArchive();
            },
        });
    }

    openEntry(kind, entry = null) {
        const field = { terminal: "terminal_ids", cash: "cash_line_ids", custody: "custody_line_ids" }[kind];
        const entryKey = !entry && kind !== "terminal" ? expenseEntryKey() : null;
        let printRequest;
        this.dialog.add(EndDayEntryDialog, {
            kind,
            companyId: this.company.id,
            currencyLabel: this.state.report.currency_id?.[1] || "",
            entry,
            onSave: (values) => this.run(async () => {
                const newValues = entryKey ? { ...values, type: kind, client_entry_key: entryKey } : values;
                const command = entry ? [1, entry.id, values] : [0, 0, newValues];
                await this.load(await this.persistReport({ field, command }), { keepEditing: this.state.editingConfirmed });
            }, true),
            onRemove: entry ? () => this.run(async () => {
                await this.load(await this.persistReport({ field, command: [2, entry.id, 0] }), {
                    keepEditing: this.state.editingConfirmed,
                });
            }, true) : undefined,
            onPrint: kind === "terminal" || this.confirmed ? undefined : async (values) => {
                const { date, sessionIds } = this.state.input;
                if (!date || !sessionIds.length) {
                    return _t("Select the business date and at least one session.");
                }
                const itemValues = { ...values, type: kind };
                const reportId = this.state.id || false;
                const lineId = entry?.id || false;
                const signature = JSON.stringify([date, sessionIds, itemValues, reportId, lineId]);
                if (printRequest?.signature !== signature) {
                    printRequest = { signature, key: expenseEntryKey() };
                }
                const args = [date, sessionIds, itemValues, printRequest.key, reportId, lineId, entryKey || false];
                if (!printRequest.image) {
                    const html = await this.orm.call(REPORT, "action_print_draft_item", [...args, true]);
                    printRequest.image = await renderPurchaseInvoice(html);
                }
                const result = await this.orm.call(
                    REPORT, "action_print_draft_item", [...args, false, printRequest.image]
                );
                if (result) {
                    await this.action.doAction(result);
                }
                printRequest = undefined;
            },
        });
    }

    openReceiptPhotos(row) {
        this.dialog.add(EndDayReceiptViewer, {
            photos: row.receipt_photo_ids.map((id) => ({ id })),
        });
    }

    vendorBillStatus(status) {
        return {
            pending: _t("Bill needs review"),
            draft: _t("Draft supplier bill"),
            posted: _t("Posted supplier bill"),
            cancel: _t("Cancelled supplier bill"),
        }[status];
    }

    openVendorBill(row) {
        return this.sendAction(LINE, "action_open_vendor_bill", row.id);
    }

    async prepareVendorBill(row) {
        await this.run(async () => {
            const result = await this.orm.call(LINE, "action_prepare_vendor_bill", [[row.id]]);
            await this.load(this.state.id);
            if (result) {
                await this.action.doAction(result);
            }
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

    async loadManagementAccess() {
        try {
            this.state.canViewManagementSummary = await this.orm.call(REPORT, "can_view_management_summary", []);
        } catch {
            this.state.canViewManagementSummary = false;
        }
    }

    showManagementSummary() {
        this.state.managementSummary = true;
    }

    showEntry() {
        if (this.props.archive) {
            return this.newReport();
        }
        this.state.managementSummary = false;
    }

    showArchive() {
        if (this.props.archive) {
            this.state.managementSummary = false;
            return;
        }
        return this.action.switchView("list");
    }

    openReport(id) {
        if (!this.props.archive && id && id === this.state.id) {
            this.state.managementSummary = false;
            return;
        }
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
