/** @odoo-module **/

import { expect, test } from "@odoo/hoot";
import { registry } from "@web/core/registry";
import {
    AccountingTobaccoRegister,
    availableTobaccoViews,
} from "@baseer_report_engine_tobacco/accounting_tobacco_register";

test("the accounting action opens POS details only with both existing permissions", async () => {
    const hasGroups = (...groups) => (group) => Promise.resolve(groups.includes(group));
    const accounting = "account.group_account_readonly";
    const billing = "account.group_account_invoice";
    const pos = "point_of_sale.group_pos_user";
    expect(await availableTobaccoViews(hasGroups(accounting))).toEqual({ accounting: true, detailed: false });
    expect(await availableTobaccoViews(hasGroups(pos))).toEqual({ accounting: false, detailed: false });
    expect(await availableTobaccoViews(hasGroups(accounting, pos))).toEqual({ accounting: true, detailed: true });
    expect(await availableTobaccoViews(hasGroups(billing, pos))).toEqual({ accounting: false, detailed: true });
    expect(await availableTobaccoViews(hasGroups(billing))).toEqual({ accounting: false, detailed: false });
    expect(await availableTobaccoViews(
        hasGroups("account.group_account_manager", "point_of_sale.group_pos_manager"),
    )).toEqual({ accounting: true, detailed: true });
    expect(registry.category("actions").get("baseer_accounting_tobacco_register")).toBe(AccountingTobaccoRegister);
    expect(registry.category("baseer_reports").contains("tobacco")).toBe(false);
});
