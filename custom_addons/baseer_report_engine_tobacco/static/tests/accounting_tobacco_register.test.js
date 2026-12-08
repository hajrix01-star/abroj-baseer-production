/** @odoo-module **/

import { expect, test } from "@odoo/hoot";
import { registry } from "@web/core/registry";
import {
    AccountingTobaccoRegister,
    canOpenDetailedTobaccoRegister,
} from "@baseer_report_engine_tobacco/accounting_tobacco_register";

test("the accounting action opens POS details only with both existing permissions", async () => {
    const hasGroups = (...groups) => (group) => Promise.resolve(groups.includes(group));
    const accounting = "account.group_account_readonly";
    const pos = "point_of_sale.group_pos_user";
    expect(await canOpenDetailedTobaccoRegister(hasGroups(accounting))).toBe(false);
    expect(await canOpenDetailedTobaccoRegister(hasGroups(pos))).toBe(false);
    expect(await canOpenDetailedTobaccoRegister(hasGroups(accounting, pos))).toBe(true);
    expect(await canOpenDetailedTobaccoRegister(
        hasGroups("account.group_account_manager", "point_of_sale.group_pos_manager"),
    )).toBe(true);
    expect(registry.category("actions").get("baseer_accounting_tobacco_register")).toBe(AccountingTobaccoRegister);
    expect(registry.category("baseer_reports").contains("tobacco")).toBe(false);
});
