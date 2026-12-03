import { registry } from "@web/core/registry";
import { MonetaryField, monetaryField } from "@web/views/fields/monetary/monetary_field";

export class CustodyCashAmountField extends MonetaryField {
    static template = "baseer_custody_cash_check.AmountField";
}

registry.category("fields").add("baseer_ccc_amount", {
    ...monetaryField,
    component: CustodyCashAmountField,
});
