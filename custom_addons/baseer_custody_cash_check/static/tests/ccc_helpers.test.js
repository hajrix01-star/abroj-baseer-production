/** @odoo-module **/
import { expect, test } from "@odoo/hoot";
import { formatFloat } from "@web/views/fields/formatters";
import { AMOUNTS, ALL_AMOUNTS, COLUMNS, GROUPS, buildDomain, latestRecord, formatRow, monthBounds, arabicMonthLabel, monthOptions } from "@baseer_custody_cash_check/js/dashboard/ccc_helpers";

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

test("month options and bounds use calendar months in the user zone", () => {
    expect(monthBounds("2024-02", "Asia/Riyadh")).toEqual({ from: "2024-02-01", to: "2024-02-29" });
    expect(monthBounds(2024, 2, "Asia/Riyadh")).toEqual({ from: "2024-02-01", to: "2024-02-29" });
    expect(monthBounds("٢٠٢٦-١٢", "Asia/Riyadh")).toEqual({ from: null, to: null });
    expect(monthBounds(NaN, 2, "Asia/Riyadh")).toEqual({ from: null, to: null });
    expect(arabicMonthLabel(2026, 12)).toBe("ديسمبر 2026");
    const options = monthOptions({ now: new Date("2026-12-01T00:30:00Z"), timeZone: "America/Los_Angeles", earliestRecordDate: "2025-01-20" });
    expect(options[0].value).toBe("2026-11");
    expect(options[options.length - 2].value).toBe("2025-01");
    expect(options[options.length - 1].value).toBe("");
    expect(options.slice(0, -1).every((option) => /^\d{4}-\d{2}$/.test(option.value))).toBe(true);
    expect(monthOptions({ now: new Date("2026-12-03T00:00:00Z"), timeZone: "Asia/Riyadh" }).length).toBe(13);
});

test("dashboard amount columns cover and format all figures", () => {
    expect(COLUMNS.map((col) => col.key)).toEqual([
        "custody_amount", "official_custody", "purchases_amount", "rep_remaining",
        "cash_sales_amount", "cash_purchases_amount", "till_remaining", "official_cash", "official_counted_cash", "system_cash_match",
    ]);
    expect(COLUMNS.map((col) => col.label)).toEqual([
        "عهدة الموظف", "عهدة أودو", "الفواتير", "المتبقي",
        "نقد الموظف", "الفواتير النقد", "الصافي المتبقي", "نقد نقاط البيع", "العدّ الفعلي للصندوق", "المطابق للسيستم",
    ]);
    expect(COLUMNS.find((col) => col.key === "till_remaining").subtitle).toBe(undefined);
    expect(GROUPS.map((group) => [group.key, group.colspan])).toEqual([["reconciliation", 1], ["custody", 4], ["cash", 6]]);
    expect(COLUMNS.map((col) => col.group)).toEqual(["custody", "custody", "custody", "custody", "cash", "cash", "cash", "cash", "cash", "cash"]);
    expect(AMOUNTS.every((key) => ALL_AMOUNTS.includes(key))).toBe(true);
    expect(ALL_AMOUNTS.includes("cash_difference")).toBe(true);
    expect(ALL_AMOUNTS.includes("system_cash_match")).toBe(true);
    expect(ALL_AMOUNTS.includes("official_cash")).toBe(true);
    expect(ALL_AMOUNTS.includes("official_counted_cash")).toBe(true);
    const incomplete = formatRow({ official_counted_cash: false, official_counted_incomplete: true, official_counted_cash_note: "pending" });
    expect(incomplete.amounts.official_counted_cash.text).toBe("—");
    expect(incomplete.amounts.official_counted_cash.note).toBe("pending");
    const values = Object.fromEntries(ALL_AMOUNTS.map((key) => [key, -1]));
    Object.assign(values, { custody_amount: 1500, official_custody: 1550, till_remaining: 250, official_cash: 270, cash_sales_amount: 250, system_cash_match: 20, cash_difference: -20 });
    const row = formatRow(values);
    for (const key of ALL_AMOUNTS) {
        expect(row.amounts[key].text).toBe(formatFloat(values[key], { digits: [16, 2] }));
        expect(row.amounts[key].negative).toBe(values[key] < 0);
    }
    expect(row.custodyMatch).toEqual({ matched: false, diffText: formatFloat(-50, { digits: [16, 2] }) });
    expect(row.cashMatch).toEqual({ matched: false, diffText: formatFloat(20, { digits: [16, 2] }) });
    const matched = formatRow({ ...values, custody_amount: 0.1 + 0.2, official_custody: 0.3, official_cash: 500, cash_sales_amount: 500, system_cash_match: 0 });
    expect(matched.custodyMatch.matched).toBe(true);
    expect(matched.cashMatch.matched).toBe(true);
});
