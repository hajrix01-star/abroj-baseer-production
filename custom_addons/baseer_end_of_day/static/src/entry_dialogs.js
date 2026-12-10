/** @odoo-module **/

import { Component, useState } from "@odoo/owl";
import { AutoComplete } from "@web/core/autocomplete/autocomplete";
import { Dialog } from "@web/core/dialog/dialog";
import { _t } from "@web/core/l10n/translation";
import { useService } from "@web/core/utils/hooks";

const ITEM_MODEL = "baseer.end.day.item";

function relation(value) {
    if (Array.isArray(value)) {
        return { id: value[0], name: value[1] };
    }
    return value?.id ? { id: value.id, name: value.display_name || value.name } : null;
}

export function normalizeEndDayAmount(value) {
    return value.trim()
        .replace(/[٠-٩]/g, (digit) => String(digit.charCodeAt(0) - 0x660))
        .replace(/[۰-۹]/g, (digit) => String(digit.charCodeAt(0) - 0x6f0))
        .replace(/[٫,]/g, ".");
}

function amountNumber(value) {
    const normalized = normalizeEndDayAmount(value);
    if (!/^(?:\d+(?:\.\d{1,2})?|\.\d{1,2})$/.test(normalized)) {
        return NaN;
    }
    return Number(normalized);
}

function message(error, fallback) {
    return error?.data?.message || fallback;
}

export class EndDayEntryDialog extends Component {
    static template = "baseer_end_of_day.EndDayEntryDialog";
    static components = { AutoComplete, Dialog };
    static props = {
        kind: { type: String, validate: (value) => ["cash", "custody", "terminal"].includes(value) },
        companyId: Number,
        entry: { optional: true },
        currencyLabel: { type: String, optional: true },
        close: Function,
        onSave: Function,
        onRemove: { type: Function, optional: true },
    };

    setup() {
        this.orm = useService("orm");
        const entry = this.props.entry || {};
        this.state = useState({
            item: relation(entry.item_id),
            supplier: relation(entry.supplier_id),
            employee: relation(entry.employee_id),
            isAdvance: Boolean(entry.is_advance),
            amount: Number(entry.amount) ? Number(entry.amount).toFixed(2) : "",
            name: entry.name || "",
            invoiceReference: entry.invoice_reference || "",
            note: entry.note || "",
            creator: null,
            confirmRemove: false,
            pending: false,
            error: "",
        });
        const prefix = `baseer-end-day-entry-${this.env.dialogData.id}`;
        this.fieldIds = Object.fromEntries(
            ["item", "supplier", "employee", "name", "amount", "invoice", "note", "itemName", "itemEnglish", "advance"].map(
                (key) => [key, `${prefix}-${key}`]
            )
        );
        this.itemSources = [{ options: (query) => this.lookup("item", query), optionSlot: "itemRow" }];
        this.supplierSources = [{ options: (query) => this.lookup("supplier", query) }];
        this.employeeSources = [{ options: (query) => this.lookup("employee", query) }];
    }

    get isTerminal() {
        return this.props.kind === "terminal";
    }

    get isCash() {
        return this.props.kind === "cash";
    }

    get heading() {
        if (this.isTerminal) {
            return this.props.entry?.id ? _t("Edit terminal") : _t("Add terminal");
        }
        return this.props.entry?.id ? _t("Edit item") : _t("Add item");
    }

    get section() {
        if (this.isTerminal) {
            return _t("Card Terminal Reconciliation");
        }
        return this.isCash ? _t("Cash Expenses") : _t("Petty cash purchases");
    }

    get itemPlaceholder() {
        return _t("Search in Arabic or English");
    }

    async lookup(key, query) {
        const company = this.props.companyId;
        const choices = {
            item: {
                model: ITEM_MODEL,
                domain: [
                    ["company_id", "=", company],
                    ...(this.isCash ? [] : [["is_advance", "=", false]]),
                ],
                fields: ["name", "english_name", "is_advance"],
            },
            supplier: {
                model: "res.partner",
                domain: [["company_id", "in", [false, company]]],
                fields: ["name"],
            },
            employee: {
                model: "hr.employee.public",
                domain: [["company_id", "=", company], ["active", "=", true]],
                fields: ["name"],
            },
        };
        const { model, domain, fields } = choices[key];
        if (query) {
            domain.push(["display_name", "ilike", query]);
        }
        try {
            const records = await this.orm.searchRead(model, domain, fields, { limit: 12 });
            const options = records.map((record) => ({
                label: record.name,
                data: { english: record.english_name },
                onSelect: () => this.select(key, record),
            }));
            if (!options.length) {
                options.push({ label: _t("No matching records") });
            }
            if (key === "item") {
                options.push({
                    label: _t("Create a new item"),
                    data: { create: true },
                    cssClass: "o_end_day_create_option",
                    onSelect: () => this.openCreator(query),
                });
            }
            return options;
        } catch {
            return [{ label: _t("Could not load results") }];
        }
    }

    select(key, record) {
        this.state[key] = relation(record);
        if (key === "item") {
            this.state.isAdvance = Boolean(record?.is_advance);
            if (this.state.isAdvance) {
                this.state.supplier = null;
            } else {
                this.state.employee = null;
            }
        }
    }

    onLookupBlur(key, { inputValue }) {
        if (inputValue.trim() !== (this.state[key]?.name || "")) {
            this.select(key, null);
        }
    }

    openCreator(query) {
        const arabic = /[\u0600-\u06ff]/.test(query);
        this.state.creator = { name: arabic ? query : "", english: arabic ? "" : query, advance: false };
        this.state.error = "";
    }

    cancelCreator() {
        this.state.creator = null;
        this.state.error = "";
    }

    async createItem() {
        const { name, english, advance } = this.state.creator;
        if (!name.trim()) {
            this.state.error = _t("Enter the item name.");
            return;
        }
        await this.run(async () => {
            const [id] = await this.orm.create(ITEM_MODEL, [{
                name: name.trim(),
                english_name: english.trim(),
                is_advance: this.isCash && advance,
                company_id: this.props.companyId,
            }]);
            this.select("item", { id, name: name.trim(), is_advance: this.isCash && advance });
            this.state.creator = null;
        }, _t("Could not create the item."));
    }

    async save() {
        if (this.state.creator || this.state.confirmRemove || this.state.pending) {
            return;
        }
        const amount = this.isTerminal && !this.state.amount.trim() ? 0 : amountNumber(this.state.amount);
        if (!Number.isFinite(amount) || (!this.isTerminal && amount <= 0)) {
            this.state.error = _t("Enter a valid amount with no more than two decimal places.");
            return;
        }
        let values;
        if (this.isTerminal) {
            const name = this.state.name.trim();
            if (!name) {
                this.state.error = _t("Enter the terminal name.");
                return;
            }
            values = { name, amount };
        } else {
            if (!this.state.item) {
                this.state.error = _t("Select an item.");
                return;
            }
            if (this.state.isAdvance && !this.state.employee) {
                this.state.error = _t("Select an active employee for a cash advance.");
                return;
            }
            values = {
                item_id: this.state.item.id,
                supplier_id: this.state.supplier?.id || false,
                employee_id: this.state.employee?.id || false,
                amount,
                invoice_reference: this.state.invoiceReference.trim(),
                note: this.state.note.trim(),
            };
        }
        await this.run(async () => {
            await this.props.onSave(values);
            this.props.close();
        }, _t("Could not save the entry."));
    }

    showAmountPlaceholder() {
        if (amountNumber(this.state.amount) === 0) {
            this.state.amount = "";
        }
    }

    askRemove() {
        this.state.confirmRemove = true;
        this.state.error = "";
    }

    cancelRemove() {
        this.state.confirmRemove = false;
    }

    async remove() {
        await this.run(async () => {
            await this.props.onRemove();
            this.props.close();
        }, _t("Could not remove the entry."));
    }

    async run(operation, fallback) {
        if (this.state.pending) {
            return;
        }
        this.state.pending = true;
        this.state.error = "";
        try {
            await operation();
        } catch (error) {
            this.state.error = message(error, fallback);
        } finally {
            this.state.pending = false;
        }
    }
}
