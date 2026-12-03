/** @odoo-module **/
import { expect, test } from "@odoo/hoot";
import { buildDomain, latestRecord, formatRow } from "@baseer_custody_cash_check/js/dashboard/ccc_helpers";

test("dashboard filters and latest record use date then ID", () => {
    expect(buildDomain({ from: "2026-01-01", to: "2026-01-31", representative: "4" })).toEqual([
        ["date", ">=", "2026-01-01"], ["date", "<=", "2026-01-31"], ["representative_partner_id", "=", 4],
    ]);
    expect(latestRecord([{ id: 9, date: "2026-01-01" }, { id: 2, date: "2026-01-02" }, { id: 3, date: "2026-01-02" }]).id).toBe(3);
    expect(latestRecord([])).toBe(null);
});
test("dashboard formats signs independently", () => {
    const row = formatRow({ rep_remaining: -25, till_remaining: 0, custody_difference: 1000, cash_difference: -1 });
    expect(row.amounts.rep_remaining.negative).toBe(true);
    expect(row.amounts.till_remaining.negative).toBe(false);
    expect(row.amounts.cash_difference.negative).toBe(true);
});
