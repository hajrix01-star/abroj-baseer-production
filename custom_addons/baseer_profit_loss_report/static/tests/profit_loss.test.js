/** @odoo-module **/

import { expect, globals, test, withFetch } from "@odoo/hoot";
import { click, waitUntil } from "@odoo/hoot-dom";
import { defineMailModels } from "@mail/../tests/mail_test_helpers";
import { registry } from "@web/core/registry";
import { user } from "@web/core/user";
import { download } from "@web/core/network/download";
import { mockService, mountWithCleanup, patchWithCleanup } from "@web/../tests/web_test_helpers";
import { BaseerProfitLossReport } from "@baseer_profit_loss_report/profit_loss";
import { PeriodBasisFilters } from "@baseer_profit_loss_report/period_filters";

const MODEL = "baseer.profit.loss.report";
defineMailModels();
const filters = {
    company_id: 1,
    tax_inclusive: true,
    recognition_basis: "payment",
    period: { kind: "month", anchor_date: "2026-10-15", direction: 0, date_from: "", date_to: "" },
    comparison: { kind: "previous_period", order: "descending", count: 1, date_from: "", date_to: "" },
    journal_ids: [],
};
const periods = [
    { key: "current", role: "primary", label: "2026-10-01 — 2026-10-31", display_label: "Oct 2026", date_from: "2026-10-01", date_to: "2026-10-31" },
    { key: "previous_1", role: "comparison", label: "2026-09-01 — 2026-09-30", display_label: "Sep 2026", date_from: "2026-09-01", date_to: "2026-09-30" },
];

function mockReportRequests(calls, overrides = {}) {
    const handlers = {};
    const onRequest = (method, handler) => { handlers[method] = handler; };
    onRequest("get_context", () => ({
        companies: [{ id: 1, name: "Baseer" }], journals: [],
        default_filters: filters,
    }));
    onRequest("get_report", ({ args }) => {
        calls.push(["get_report", args]);
        const defaultDashboard = {
            cards: [
                { key: "income", value: { amount: "1,150.00", negative: false }, change: { available: true, display: "27.78%", direction: "up" } },
                { key: "cost_of_sales", value: { amount: "3,624.00", negative: false }, share: { available: true, display: "315.13%", ratio: "3.1513" }, change: { available: false, display: "", direction: "flat" } },
                { key: "gross_profit", value: { amount: "1,150.00", negative: false }, share: { available: true, display: "100.00%", ratio: "1.0000" }, change: { available: true, display: "27.78%", direction: "up" } },
                { key: "gross_margin", value: { available: true, display: "100.00%", negative: false }, change: { available: false, display: "", direction: "flat" } },
                { key: "expense", value: { amount: "1,200.00", negative: false }, share: { available: true, display: "104.35%", ratio: "1.0435" }, change: { available: true, display: "60.00%", direction: "down" } },
                { key: "net_income", value: { amount: "-50.00", negative: true }, share: { available: true, display: "-4.35%", ratio: "-0.0435" }, change: { available: true, display: "-133.33%", direction: "down" } },
            ],
            waterfall: [
                { key: "income", amount: { amount: "1,150.00", negative: false }, share: { available: true, display: "100.00%", ratio: "1.0000" }, visual_width: 96, tone: "positive" },
                { key: "cost_of_sales", amount: { amount: "3,624.00", negative: false }, share: { available: true, display: "315.13%", ratio: "3.1513" }, visual_width: 100, tone: "negative" },
                { key: "expense", amount: { amount: "-1,200.00", negative: true }, share: { available: true, display: "-104.35%", ratio: "-1.0435" }, visual_width: 100, tone: "negative" },
                { key: "net_other_income", amount: { amount: "0.00", negative: false }, share: { available: true, display: "0.00%", ratio: "0.0000" }, visual_width: 0, tone: "neutral" },
                { key: "net_income", amount: { amount: "-50.00", negative: true }, share: { available: true, display: "-4.35%", ratio: "-0.0435" }, visual_width: 4, tone: "negative" },
            ],
            expense_breakdown: [
                { key: "plan:1", name: "Rent", amount: { amount: "800.00", negative: false }, share: { available: true, display: "69.57%", ratio: "0.6957" }, visual_width: 100 },
                { key: "none", name: "No analytic account", amount: { amount: "400.00", negative: false }, share: { available: true, display: "34.78%", ratio: "0.3478" }, visual_width: 50 },
            ],
            cost_of_sales_breakdown: [
                { key: "plan:1", name: "الشيشة والتبغ", amount: { amount: "3,624.00", negative: false }, share: { available: true, display: "315.13%", ratio: "3.1513" }, visual_width: 100 },
            ],
            revenue_accounts: [{ id: 7, code: "400000", name: "Sales", amount: { amount: "1,150.00", negative: false }, share: { available: true, display: "100.00%", ratio: "1.0000" } }],
            notes: ["posted_only", "comparison_available"],
        };
        const defaultReconciliation = {
            ok: true,
            periods: [
                { key: "current", label: "Oct 2026", ledger_net: "-50.00", tax_adjustment_net: "0.00", report_net: "-50.00", difference: "0.00", ledger_line_count: 14, report_line_count: 14, expense_breakdown_ok: true, cost_of_sales_breakdown_ok: true, ok: true },
                { key: "previous_1", label: "Sep 2026", ledger_net: "150.00", tax_adjustment_net: "0.00", report_net: "150.00", difference: "0.00", ledger_line_count: 9, report_line_count: 9, expense_breakdown_ok: true, cost_of_sales_breakdown_ok: true, ok: true },
            ],
        };
        return {
            company: { name: "Baseer", currency_code: "SAR" }, periods,
            period_controls: { kind: "month", anchor_date: "2026-10-15", direction: 0, options: [
                { kind: "month", display_label: "Oct 2026" }, { kind: "quarter", display_label: "Q4 2026" },
                { kind: "fiscal_year", display_label: "2026" }, { kind: "custom", display_label: "Custom Dates" },
            ] },
            is_partial_journals: false,
            reconciliation: overrides.reconciliation !== undefined ? overrides.reconciliation : defaultReconciliation,
            dashboard: overrides.dashboard ? { ...defaultDashboard, ...overrides.dashboard } : defaultDashboard,
            rows: [
                { key: "income", kind: "section", section: "income", label: "Income", expandable: true,
                    amounts: { current: { amount: "1,150.00", negative: false }, previous_1: { amount: "900.00", negative: false } },
                    shares: { current: { available: true, display: "100.00%", ratio: "1.0000" }, previous_1: { available: true, display: "100.00%", ratio: "1.0000" } } },
                { key: "total_income", kind: "subtotal", label: "Total Income",
                    amounts: { current: { amount: "1,150.00", negative: false }, previous_1: { amount: "900.00", negative: false } },
                    shares: { current: { available: true, display: "100.00%", ratio: "1.0000" }, previous_1: { available: true, display: "100.00%", ratio: "1.0000" } } },
                { key: "cost_of_sales", kind: "section", section: "expense_direct_cost", label: "Cost of Sales", expandable: true,
                    amounts: { current: { amount: "3,624.00", negative: false }, previous_1: { amount: "0.00", negative: false } },
                    shares: { current: { available: true, display: "315.13%", ratio: "3.1513" }, previous_1: { available: true, display: "0.00%", ratio: "0.0000" } } },
                { key: "gross_profit", kind: "result", label: "Gross Profit",
                    amounts: { current: { amount: "1,150.00", negative: false }, previous_1: { amount: "900.00", negative: false } },
                    shares: { current: { available: true, display: "100.00%", ratio: "1.0000" }, previous_1: { available: true, display: "100.00%", ratio: "1.0000" } } },
                { key: "expense", kind: "section", section: "expense", label: "Expense", expandable: true,
                    amounts: { current: { amount: "-1,200.00", negative: true }, previous_1: { amount: "-750.00", negative: true } },
                    shares: { current: { available: true, display: "-104.35%", ratio: "-1.0435" }, previous_1: { available: true, display: "-83.33%", ratio: "-0.8333" } } },
                { key: "total_expense", kind: "subtotal", label: "Total Expense",
                    amounts: { current: { amount: "-1,200.00", negative: true }, previous_1: { amount: "-750.00", negative: true } },
                    shares: { current: { available: true, display: "-104.35%", ratio: "-1.0435" }, previous_1: { available: true, display: "-83.33%", ratio: "-0.8333" } } },
                { key: "net_profit", kind: "result", label: "Net Income",
                    amounts: { current: { amount: "-50.00", negative: true }, previous_1: { amount: "150.00", negative: false } },
                    shares: { current: { available: true, display: "-4.35%", ratio: "-0.0435" }, previous_1: { available: true, display: "16.67%", ratio: "0.1667" } } },
            ],
        };
    });
    onRequest("get_accounts", ({ args }) => {
        calls.push(["get_accounts", args]);
        const section = args[1];
        if (section === "expense") {
            return {
                accounts: [],
                total_shares: { current: { available: true, display: "-104.35%", ratio: "-1.0435" }, previous_1: { available: true, display: "-83.33%", ratio: "-0.8333" } },
                categories: [
                    {
                        key: "plan:1", name: "Rent", line_count: 1,
                        amounts: { current: { amount: "-800.00", negative: true }, previous_1: { amount: "-500.00", negative: true } },
                        shares: { current: { available: true, display: "-69.57%", ratio: "-0.6957" }, previous_1: { available: true, display: "-55.56%", ratio: "-0.5556" } },
                        lines: [
                            {
                                key: "analytic:10", code: "", name: "Main Branch Rent",
                                amounts: { current: { amount: "-800.00", negative: true }, previous_1: { amount: "-500.00", negative: true } },
                                shares: { current: { available: true, display: "-69.57%", ratio: "-0.6957" }, previous_1: { available: true, display: "-55.56%", ratio: "-0.5556" } },
                            },
                        ],
                    },
                    {
                        key: "none", name: "No analytic account", line_count: 1,
                        amounts: { current: { amount: "-400.00", negative: true }, previous_1: { amount: "-250.00", negative: true } },
                        shares: { current: { available: true, display: "-34.78%", ratio: "-0.3478" }, previous_1: { available: true, display: "-27.78%", ratio: "-0.2778" } },
                        lines: [
                            {
                                key: "account:55", code: "600100", name: "Office Supplies",
                                amounts: { current: { amount: "-400.00", negative: true }, previous_1: { amount: "-250.00", negative: true } },
                                shares: { current: { available: true, display: "-34.78%", ratio: "-0.3478" }, previous_1: { available: true, display: "-27.78%", ratio: "-0.2778" } },
                            },
                        ],
                    },
                ],
                page: 1, page_size: 100, total_count: 0,
            };
        }
        if (section === "expense_direct_cost") {
            return {
                accounts: [],
                total_shares: { current: { available: true, display: "315.13%", ratio: "3.1513" }, previous_1: { available: true, display: "0.00%", ratio: "0.0000" } },
                categories: [
                    {
                        key: "plan:1", name: "الشيشة والتبغ", line_count: 1,
                        amounts: { current: { amount: "3,624.00", negative: false }, previous_1: { amount: "0.00", negative: false } },
                        shares: { current: { available: true, display: "315.13%", ratio: "3.1513" }, previous_1: { available: true, display: "0.00%", ratio: "0.0000" } },
                        lines: [
                            {
                                key: "analytic:44", code: "", name: "فحم",
                                amounts: { current: { amount: "3,624.00", negative: false }, previous_1: { amount: "0.00", negative: false } },
                                shares: { current: { available: true, display: "315.13%", ratio: "3.1513" }, previous_1: { available: true, display: "0.00%", ratio: "0.0000" } },
                            },
                        ],
                    },
                ],
                page: 1, page_size: 100, total_count: 0,
            };
        }
        return {
            accounts: [{
                id: 7, code: "400000", name: "Sales", move_line_counts: { current: 1, previous_1: 0 },
                amounts: { current: { amount: "1,150.00", negative: false }, previous_1: { amount: "0.00", negative: false } },
                shares: { current: { available: true, display: "100.00%", ratio: "1.0000" }, previous_1: { available: true, display: "0.00%", ratio: "0.0000" } },
                channels: [{
                    key: "pos_cash", name: "Cash",
                    amounts: { current: { amount: "1,150.00", negative: false }, previous_1: { amount: "0.00", negative: false } },
                    shares: { current: { available: true, display: "100.00%", ratio: "1.0000" }, previous_1: { available: true, display: "0.00%", ratio: "0.0000" } },
                }],
            }],
            total_shares: { current: { available: true, display: "100.00%", ratio: "1.0000" }, previous_1: { available: true, display: "100.00%", ratio: "1.0000" } },
            page: 1, page_size: 100, total_count: 1,
        };
    });
    onRequest("get_account_action", ({ args }) => {
        calls.push(["get_account_action", args]);
        return { type: "ir.actions.act_window", name: "Journal Items", res_model: "account.move.line", target: "current", domain: [["account_id", "=", 7]] };
    });
    return { async call(model, method, args) {
        if (model !== MODEL || !handlers[method]) { throw new Error(`Unexpected report RPC: ${model}.${method}`); }
        return handlers[method]({ args });
    } };
}

async function fetchPeriodFiltersTemplate() {
    const response = await withFetch(globals.fetch, () => fetch("/baseer_profit_loss_report/static/src/period_filters.xml"));
    expect(response.ok).toBe(true);
    return await response.text();
}

async function mountReport(calls, overrides = {}, props = {}) {
    patchWithCleanup(user, { activeCompany: { id: 1 } });
    const response = await withFetch(globals.fetch, () => fetch("/baseer_profit_loss_report/static/src/profit_loss.xml"));
    expect(response.ok).toBe(true);
    const periodFiltersXml = await fetchPeriodFiltersTemplate();
    const shared = await withFetch(globals.fetch, () => fetch("/baseer_reports_menu/static/src/report_export.xml"));
    expect(shared.ok).toBe(true);
    const templates = "<templates>" + [await response.text(), periodFiltersXml, await shared.text()].map((text) =>
        text.replace(/<\?xml[^>]*>/, "").replace(/<templates[^>]*>/, "").replace("</templates>", "")).join("") + "</templates>";
    mockService("orm", mockReportRequests(calls, overrides));
    mockService("notification", { add() {} });
    const dialogs = [];
    mockService("dialog", { add: (_component, props) => dialogs.push(props) });
    await mountWithCleanup(BaseerProfitLossReport, { templates, props });
    await waitUntil(() => document.querySelector(".o_baseer_report_title"));
    return dialogs;
}

test("the accounting menu shows the VAT-inclusive statement without dashboard cards", async () => {
    const dialogs = await mountReport([], {}, { embedded: true });
    expect(document.querySelector("[data-testid='financial-kpis']")).toBe(null);
    expect(document.querySelector("[data-testid='financial-waterfall']")).toBe(null);
    expect(document.querySelector("[data-testid='financial-revenue-accounts']")).toBe(null);
    expect(document.querySelector("[data-testid='tax-inclusive-note']")).not.toBe(null);
    await click("[data-testid='financial-statement'] .o_baseer_pl_income td .o_baseer_amount_link");
    expect(dialogs[0].selector).toEqual({ kind: "row", row_key: "income", period_key: "current" });
    expect(dialogs[0].filters.tax_inclusive).toBe(true);
});

test("profit and loss summary, account name, nonzero and zero amounts open the same applied-scope details", async () => {
    const calls = [];
    const dialogs = await mountReport(calls);
    await click(".o_baseer_pl_income td .o_baseer_amount_link");
    expect(dialogs[0].selector).toEqual({ kind: "row", row_key: "income", period_key: "current" });
    expect(dialogs[0].filters.company_id).toBe(1);
    await click(".o_baseer_pl_income .o_baseer_pl_toggle");
    await waitUntil(() => document.querySelectorAll(".o_baseer_pl_account_amount").length === 2);
    const buttons = document.querySelectorAll(".o_baseer_pl_account_amount");
    expect(buttons[1].disabled).toBe(false);
    buttons[1].click();
    await waitUntil(() => dialogs.length === 2);
    expect(dialogs[1].selector).toEqual({ kind: "account", account_id: 7, period_key: "previous_1" });
    buttons[0].click();
    await waitUntil(() => dialogs.length === 3);
    expect(dialogs[2].selector).toEqual({ kind: "account", account_id: 7, period_key: "current" });
    await click(".o_baseer_pl_account th .o_baseer_amount_link");
    await waitUntil(() => dialogs.length === 4);
    expect(dialogs[3].selector).toEqual(dialogs[2].selector);
    for (const dialog of dialogs) {
        expect(dialog.reportKey).toBe("profit_loss");
        expect(dialog.filters).toEqual(filters);
    }
    expect(calls.filter(([method]) => method === "get_account_action")).toEqual([]);
});

test("profit and loss remains a real accounting-only report component", () => {
    const descriptor = registry.category("baseer_reports").get("profit_loss");
    expect(descriptor.kind).toBe("component");
    expect(descriptor.component).toBe(BaseerProfitLossReport);
    expect(descriptor.groups).toEqual(["account.group_account_readonly", "account.group_account_user", "account.group_account_manager"]);
});

test("report is always tax-inclusive with no toggle button and shows VAT note in English", async () => {
    patchWithCleanup(user, { lang: "en_US" });
    const calls = [];
    await mountReport(calls);
    expect(document.querySelector(".o_baseer_pl_tax_toggle")).toBe(null);
    expect(document.querySelector("[data-testid='tax-management-note']")).toBe(null);
    expect(document.querySelector("[data-testid='tax-inclusive-note']").textContent.trim()).toBe("Figures include VAT");
    expect(calls[0][0]).toBe("get_report");
    expect(calls[0][1][0].tax_inclusive).toBe(true);
    expect(BaseerProfitLossReport.prototype.toggleTaxBasis).toBe(undefined);
});

test("report shows Arabic VAT note and renamed cost of materials label", async () => {
    patchWithCleanup(user, { lang: "ar_001" });
    await mountReport([]);
    expect(document.querySelector(".o_baseer_pl_tax_toggle")).toBe(null);
    expect(document.querySelector("[data-testid='tax-inclusive-note']").textContent.trim()).toBe("الأرقام شاملة الضريبة");
    expect(document.querySelector("[data-testid='financial-kpi-cost_of_sales'] .o_baseer_financial_kpi_top").textContent.trim()).toBe("تكلفة المواد");
    expect(document.body.textContent.includes("تكلفة المبيعات")).toBe(false);
});

test("KPI cards display percentage of revenue inside each applicable card and hide unavailable shares", async () => {
    patchWithCleanup(user, { lang: "ar_001" });
    await mountReport([]);
    expect(document.querySelector("[data-testid='financial-kpi-income'] [data-testid='kpi-share']")).toBe(null);
    expect(document.querySelector("[data-testid='financial-kpi-gross_margin'] [data-testid='kpi-share']")).toBe(null);
    expect(document.querySelector("[data-testid='financial-kpi-cost_of_sales'] [data-testid='kpi-share']").textContent.trim()).toBe("315.13% من الإيرادات");
    expect(document.querySelector("[data-testid='financial-kpi-gross_profit'] [data-testid='kpi-share']").textContent.trim()).toBe("100.00% من الإيرادات");
    expect(document.querySelector("[data-testid='financial-kpi-expense'] [data-testid='kpi-share']").textContent.trim()).toBe("104.35% من الإيرادات");
    expect(document.querySelector("[data-testid='financial-kpi-net_income'] [data-testid='kpi-share']").textContent.trim()).toBe("-4.35% من الإيرادات");
});

test("KPI cards hide share when share.available is false", async () => {
    patchWithCleanup(user, { lang: "en_US" });
    await mountReport([], {
        dashboard: {
            cards: [
                { key: "income", value: { amount: "0.00", negative: false }, change: { available: false, display: "", direction: "flat" } },
                { key: "cost_of_sales", value: { amount: "0.00", negative: false }, share: { available: false, display: "", ratio: "" }, change: { available: false, display: "", direction: "flat" } },
                { key: "gross_profit", value: { amount: "0.00", negative: false }, share: { available: false, display: "", ratio: "" }, change: { available: false, display: "", direction: "flat" } },
                { key: "gross_margin", value: { available: false, display: "", negative: false }, change: { available: false, display: "", direction: "flat" } },
                { key: "expense", value: { amount: "100.00", negative: false }, share: { available: false, display: "", ratio: "" }, change: { available: false, display: "", direction: "flat" } },
                { key: "net_income", value: { amount: "-100.00", negative: true }, share: { available: false, display: "", ratio: "" }, change: { available: false, display: "", direction: "flat" } },
            ],
        },
    });
    expect(document.querySelectorAll("[data-testid='kpi-share']").length).toBe(0);
});

test("expense section expands into collapsible analytic categories and waterfall renders expense breakdown with drilldown buttons", async () => {
    patchWithCleanup(user, { lang: "en_US" });
    const calls = [];
    const dialogs = await mountReport(calls);
    const breakdownRows = document.querySelectorAll("[data-testid='financial-expense-breakdown'] .o_baseer_financial_expense_breakdown_row");
    expect(breakdownRows.length).toBe(2);
    expect(breakdownRows[0].textContent.includes("Rent")).toBe(true);
    expect(breakdownRows[0].textContent.includes("69.57%")).toBe(true);
    // Expense breakdown amount drills expense_category for primary period.
    const breakdownBtn = breakdownRows[0].querySelector(".o_baseer_financial_expense_breakdown_value button.o_baseer_amount_link");
    expect(breakdownBtn).not.toBe(null);
    await click(breakdownBtn);
    await waitUntil(() => dialogs.length === 1);
    expect(dialogs[0].selector).toEqual({ kind: "expense_category", category_key: "plan:1", period_key: "current" });

    // KPI cards drill row keys; gross_margin does not drill.
    const incomeKpiBtn = document.querySelector("[data-testid='financial-kpi-income'] .o_baseer_financial_kpi_value button.o_baseer_amount_link");
    expect(incomeKpiBtn).not.toBe(null);
    expect(document.querySelector("[data-testid='financial-kpi-gross_margin'] button")).toBe(null);
    await click(incomeKpiBtn);
    await waitUntil(() => dialogs.length === 2);
    expect(dialogs[1].selector).toEqual({ kind: "row", row_key: "income", period_key: "current" });

    // Waterfall step amount drills row key for primary period.
    const waterfallBtn = document.querySelector(".o_baseer_financial_waterfall_row .o_baseer_financial_waterfall_value button.o_baseer_amount_link");
    expect(waterfallBtn).not.toBe(null);
    await click(waterfallBtn);
    await waitUntil(() => dialogs.length === 3);
    expect(dialogs[2].selector).toEqual({ kind: "row", row_key: "income", period_key: "current" });

    await click('.o_baseer_pl_expense .o_baseer_pl_toggle');
    await waitUntil(() => document.querySelectorAll(".o_baseer_pl_category").length === 2);
    expect(document.querySelectorAll(".o_baseer_pl_category_line").length).toBe(0);
    // Category amounts are drill-down buttons (2 periods x 2 categories = 4).
    const catButtons = document.querySelectorAll(".o_baseer_pl_category td button.o_baseer_amount_link");
    expect(catButtons.length).toBe(4);
    expect(document.querySelector(".o_baseer_pl_category td.is-share").textContent.trim()).toBe("-69.57%");
    await click(catButtons[0]);
    await waitUntil(() => dialogs.length === 4);
    expect(dialogs[3].selector).toEqual({ kind: "expense_category", category_key: "plan:1", period_key: "current" });
    await click(catButtons[1]);
    await waitUntil(() => dialogs.length === 5);
    expect(dialogs[4].selector).toEqual({ kind: "expense_category", category_key: "plan:1", period_key: "previous_1" });

    // Caret toggle expands category without opening a drill dialog.
    await click('.o_baseer_pl_category[data-category-key="plan:1"] .o_baseer_pl_category_toggle');
    await waitUntil(() => document.querySelectorAll(".o_baseer_pl_category_line").length === 1);
    expect(dialogs.length).toBe(5);
    expect(document.querySelector('.o_baseer_pl_category_line[data-line-key="analytic:10"] th').textContent.trim()).toBe("Main Branch Rent");
    const lineButtons = document.querySelectorAll('.o_baseer_pl_category_line[data-line-key="analytic:10"] td button.o_baseer_amount_link');
    expect(lineButtons.length).toBe(2);
    await click(lineButtons[0]);
    await waitUntil(() => dialogs.length === 6);
    expect(dialogs[5].selector).toEqual({ kind: "expense_line", category_key: "plan:1", line_key: "analytic:10", period_key: "current" });
    await click(lineButtons[1]);
    await waitUntil(() => dialogs.length === 7);
    expect(dialogs[6].selector).toEqual({ kind: "expense_line", category_key: "plan:1", line_key: "analytic:10", period_key: "previous_1" });

    await click('.o_baseer_pl_category[data-category-key="none"] .o_baseer_pl_category_toggle');
    await waitUntil(() => document.querySelectorAll(".o_baseer_pl_category_line").length === 2);
    const noneLineHeader = document.querySelector('.o_baseer_pl_category_line[data-line-key="account:55"] th').textContent.trim();
    expect(noneLineHeader.includes("600100")).toBe(true);
    expect(noneLineHeader.includes("Office Supplies")).toBe(true);
    // Detail-line name/code is clickable for the primary period.
    await click('.o_baseer_pl_category_line[data-line-key="account:55"] th button.o_baseer_amount_link');
    await waitUntil(() => dialogs.length === 8);
    expect(dialogs[7].selector).toEqual({ kind: "expense_line", category_key: "none", line_key: "account:55", period_key: "current" });
});

test("cost of sales is a section header with analytic children and a waterfall breakdown", async () => {
    patchWithCleanup(user, { lang: "en_US" });
    const calls = [];
    const dialogs = await mountReport(calls);
    const costRow = document.querySelector("tr.o_baseer_pl_cost_of_sales");
    const incomeRow = document.querySelector("tr.o_baseer_pl_income");
    const expenseRow = document.querySelector("tr.o_baseer_pl_expense");
    const grossRow = document.querySelector("tr.o_baseer_pl_gross_profit");
    expect(costRow.classList.contains("o_baseer_pl_section")).toBe(true);
    expect(incomeRow.classList.contains("o_baseer_pl_section")).toBe(true);
    expect(expenseRow.classList.contains("o_baseer_pl_section")).toBe(true);
    expect(grossRow.classList.contains("o_baseer_pl_result")).toBe(true);
    expect(grossRow.classList.contains("o_baseer_pl_section")).toBe(false);
    expect(costRow.classList.contains("o_baseer_pl_detail")).toBe(false);
    expect(costRow.classList.contains("o_baseer_pl_subtotal")).toBe(false);

    const costBreakdown = document.querySelectorAll("[data-testid='financial-cost-breakdown'] .o_baseer_financial_expense_breakdown_row");
    expect(costBreakdown.length).toBe(1);
    expect(costBreakdown[0].textContent.includes("الشيشة والتبغ")).toBe(true);
    const costBreakdownBtn = costBreakdown[0].querySelector(".o_baseer_financial_expense_breakdown_value button.o_baseer_amount_link");
    await click(costBreakdownBtn);
    await waitUntil(() => dialogs.length === 1);
    expect(dialogs[0].selector).toEqual({ kind: "cost_of_sales_category", category_key: "plan:1", period_key: "current" });

    await click(".o_baseer_pl_cost_of_sales .o_baseer_pl_toggle");
    await waitUntil(() => document.querySelectorAll(".o_baseer_pl_cost_of_sales ~ .o_baseer_pl_category, tr.o_baseer_pl_category").length >= 1);
    const costCategory = document.querySelector(".o_baseer_pl_category[data-category-key='plan:1']");
    expect(costCategory).not.toBe(null);
    expect(costCategory.textContent.includes("الشيشة والتبغ")).toBe(true);
    const catButtons = costCategory.querySelectorAll("td button.o_baseer_amount_link");
    await click(catButtons[0]);
    await waitUntil(() => dialogs.length === 2);
    expect(dialogs[1].selector).toEqual({ kind: "cost_of_sales_category", category_key: "plan:1", period_key: "current" });

    await click(".o_baseer_pl_category[data-category-key='plan:1'] .o_baseer_pl_category_toggle");
    await waitUntil(() => document.querySelectorAll(".o_baseer_pl_category_line").length === 1);
    expect(document.querySelector('.o_baseer_pl_category_line[data-line-key="analytic:44"] th').textContent.trim()).toBe("فحم");
    const lineButtons = document.querySelectorAll('.o_baseer_pl_category_line[data-line-key="analytic:44"] td button.o_baseer_amount_link');
    await click(lineButtons[0]);
    await waitUntil(() => dialogs.length === 3);
    expect(dialogs[2].selector).toEqual({ kind: "cost_of_sales_line", category_key: "plan:1", line_key: "analytic:44", period_key: "current" });
});

test("reconciliation banner is hidden when reconciled and no scope info bar or notes panel exists", async () => {
    patchWithCleanup(user, { lang: "ar_001" });
    await mountReport([]);
    expect(document.querySelector("[data-testid='reconciliation-warning']")).toBe(null);
    expect(document.querySelector("[data-testid='reconciliation-ok']")).toBe(null);
    expect(document.querySelector(".o_baseer_report_notice")).toBe(null);
    expect(document.querySelector("[data-testid='financial-notes']")).toBe(null);
});

test("reconciliation warning alert is shown when reconciliation.ok is false", async () => {
    patchWithCleanup(user, { lang: "ar_001" });
    await mountReport([], {
        reconciliation: {
            ok: false,
            periods: [
                { key: "current", label: "أكتوبر 2026", ledger_net: "-50.00", tax_adjustment_net: "0.00", report_net: "-45.00", difference: "5.00", ledger_line_count: 14, report_line_count: 13, expense_breakdown_ok: true, ok: false },
                { key: "previous_1", label: "سبتمبر 2026", ledger_net: "150.00", tax_adjustment_net: "0.00", report_net: "150.00", difference: "0.00", ledger_line_count: 9, report_line_count: 9, expense_breakdown_ok: true, cost_of_sales_breakdown_ok: true, ok: true },
            ],
        },
    });
    expect(document.querySelector("[data-testid='reconciliation-ok']")).toBe(null);
    const warning = document.querySelector("[data-testid='reconciliation-warning']");
    expect(warning).not.toBe(null);
    expect(warning.getAttribute("role")).toBe("alert");
    expect(warning.classList.contains("alert-danger")).toBe(true);
    expect(warning.textContent.includes("تنبيه: مجموع التقرير لا يطابق مجموع قيود الفترة — الفرق 5.00")).toBe(true);
});

test("profit and loss shared exports send only the applied report filters", async () => {
    const requests = [];
    patchWithCleanup(download, { _download: async (request) => requests.push(request) });
    await mountReport([]);
    await click(".o_baseer_report_exports .o_baseer_report_xlsx");
    await waitUntil(() => requests.length === 1);
    expect(requests[0].data.report_key).toBe("profit_loss");
    expect(requests[0].data.file_format).toBe("xlsx");
    const selected = JSON.parse(requests[0].data.filters);
    expect(selected.company_id).toBe(1);
    expect(selected.period.anchor_date).toBe("2026-10-15");
    expect(Object.keys(requests[0].data).sort()).toEqual(["file_format", "filters", "report_key"]);
});

test("amount styling receives only server-formatted values", () => {
    const classify = BaseerProfitLossReport.prototype.amountClass;
    expect(classify({ amount: "0.00", negative: false })).toBe("is-zero");
    expect(classify({ amount: "0.000", negative: true })).toBe("is-zero");
    expect(classify({ amount: "-1,200.00", negative: true })).toBe("is-negative");
    expect(classify({ amount: "1,200.00", negative: false })).toBe("");
});

test("financial dashboard retains the approved information order and server display values", async () => {
    await mountReport([]);
    expect([...document.querySelectorAll("[data-testid]")].map((node) => node.dataset.testid).filter((value) => value === "financial-filters" || value === "financial-kpis" || value === "financial-waterfall" || value === "financial-statement" || value === "financial-revenue-accounts" || value === "financial-notes")).toEqual([
        "financial-filters", "financial-kpis", "financial-waterfall", "financial-statement", "financial-revenue-accounts",
    ]);
    expect([...document.querySelectorAll("[data-testid^='financial-kpi-']")].map((node) => node.dataset.testid)).toEqual([
        "financial-kpi-income", "financial-kpi-cost_of_sales", "financial-kpi-gross_profit",
        "financial-kpi-gross_margin", "financial-kpi-expense", "financial-kpi-net_income",
    ]);
    expect(document.querySelector("[data-testid='financial-kpi-income'] .o_baseer_financial_kpi_value").textContent).toBe("1,150.00");
    expect([...document.querySelectorAll("[data-testid='financial-waterfall'] .o_baseer_financial_waterfall_label")].map((node) => node.textContent)).toEqual([
        "Income", "Cost of sales", "Expenses", "Net other income", "Net income",
    ]);
    expect(document.querySelector("[data-testid='financial-statement']")).not.toBe(null);
    expect(document.querySelector("[data-testid='financial-revenue-accounts']")).not.toBe(null);
    expect(document.querySelector("[data-testid='financial-notes']")).toBe(null);
});

test("an unavailable server margin is never relabelled as a zero value", () => {
    const value = BaseerProfitLossReport.prototype.dashboardValue.call(
        { labels: { unavailable: "Unavailable" } }, { value: { available: false, display: "" } },
    );
    expect(value).toBe("Unavailable");
});

test("period navigation delegates calendar movement to the server", async () => {
    const calls = [];
    const instance = Object.create(BaseerProfitLossReport.prototype);
    Object.assign(instance, {
        state: { filters: structuredClone(filters), loading: false, error: "", report: null, expanded: {}, expandedCategories: {}, pages: {}, accountLoading: {} },
        requestToken: 0, appliedFilters: null, lang: "en", orm: { call: async (_model, method, args) => {
            calls.push([method, args]);
            return { company: { name: "Baseer", currency_code: "SAR" }, periods, rows: [], period_controls: { anchor_date: "2026-09-15" } };
        } },
    });
    await instance.navigatePeriod(-1);
    expect(calls[0][0]).toBe("get_report");
    expect(calls[0][1][0].period.direction).toBe(-1);
    expect(calls[0][1][0].period.anchor_date).toBe("2026-10-15");
    expect(instance.state.filters.period.anchor_date).toBe("2026-09-15");
});

test("changing from three prior periods resets the server count for every single-period comparison", async () => {
    for (const kind of ["none", "same_period_last_year", "custom"]) {
        const context = {
            state: { filters: { comparison: { kind: "previous_period", count: 3 } } },
            apply: async () => {},
        };
        await BaseerProfitLossReport.prototype.setComparisonKind.call(context, kind);
        expect(context.state.filters.comparison.kind).toBe(kind);
        expect(context.state.filters.comparison.count).toBe(1);
    }
});

test("custom dates do not send an unsupported navigation direction", async () => {
    let applied = false;
    const context = {
        state: { filters: { period: { kind: "custom" } } },
        apply: async () => { applied = true; },
    };
    await BaseerProfitLossReport.prototype.navigatePeriod.call(context, -1);
    expect(applied).toBe(false);
});

test("custom period and comparison prepare real dates before their first RPC", async () => {
    let applied = 0;
    const periodContext = {
        primaryPeriod: { date_from: "2026-10-01", date_to: "2026-10-31" },
        state: { filters: { period: { kind: "month", direction: 0, date_from: "", date_to: "" } } },
        apply: async () => applied++,
    };
    await BaseerProfitLossReport.prototype.setPeriodKind.call(periodContext, "custom");
    expect(periodContext.state.filters.period.date_from).toBe("2026-10-01");
    expect(periodContext.state.filters.period.date_to).toBe("2026-10-31");
    const comparisonContext = {
        primaryPeriod: { date_from: "2026-10-01", date_to: "2026-10-31" },
        state: { filters: { comparison: { kind: "none", count: 1, date_from: "", date_to: "" } } },
        apply: async () => applied++,
    };
    await BaseerProfitLossReport.prototype.setComparisonKind.call(comparisonContext, "custom");
    expect(comparisonContext.state.filters.comparison.date_from).toBe("2026-10-01");
    expect(comparisonContext.state.filters.comparison.date_to).toBe("2026-10-31");
    expect(applied).toBe(0);
});

test("a period-menu arrow changes its own server period kind before navigating", async () => {
    const directions = [];
    const context = {
        state: { filters: { period: { kind: "month", direction: 0 } } },
        apply: async (direction) => directions.push(direction),
    };
    await BaseerProfitLossReport.prototype.navigatePeriodKind.call(context, "quarter", -1);
    expect(context.state.filters.period.kind).toBe("quarter");
    expect(context.state.filters.period.direction).toBe(0);
    expect(directions).toEqual([-1]);
});

test("account clicks route to details for the exact period without a direct source RPC", async () => {
    const calls = [];
    const actions = [];
    const dialogs = [];
    const context = { appliedFilters: structuredClone(filters),
        drill: { open: (selector) => dialogs.push(selector) },
        orm: { call: async (...args) => calls.push(args) },
        env: { services: { action: { doAction: async (action) => actions.push(action) } } } };
    for (const count of [0, 1]) {
        await BaseerProfitLossReport.prototype.openAccount.call(context,
            { id: 7, code: "400000", move_line_counts: { previous_1: count } }, "previous_1");
    }
    expect(dialogs).toEqual([
        { kind: "account", account_id: 7, period_key: "previous_1" },
        { kind: "account", account_id: 7, period_key: "previous_1" },
    ]);
    context.appliedFilters = null;
    await BaseerProfitLossReport.prototype.openAccount.call(context, { id: 7 }, "current");
    expect(dialogs.length).toBe(2);
    expect(calls).toEqual([]);
    expect(actions).toEqual([]);
});

test("mounted report displays comparison columns, share cells, and no inline journal entries", async () => {
    patchWithCleanup(user, { lang: "en_US" });
    const calls = [];
    await mountReport(calls);
    expect(document.querySelector(".o_baseer_pl_report").getAttribute("dir")).toBe("ltr");
    expect(document.querySelectorAll(".o_baseer_pl_table thead .is-number").length).toBe(6);
    expect(document.querySelectorAll(".o_baseer_pl_table thead th.is-share").length).toBe(2);
    expect(document.querySelector(".o_baseer_pl_table thead th.is-share").textContent.trim()).toBe("% of revenue");
    expect(document.querySelector(".o_baseer_pl_result .is-negative").textContent).toBe("-50.00");
    expect(document.querySelector("tr.o_baseer_pl_net_profit td.is-share").textContent.trim()).toBe("-4.35%");
    expect(document.querySelector(".o_baseer_pl_table td").getAttribute("data-label")).toBe("Oct 2026");
    expect(document.querySelector(".o_baseer_pl_table td.is-share").getAttribute("data-label")).toBe("Oct 2026 — % of revenue");
    expect(document.querySelector('select[aria-label="Company"]')).toBe(null);
    expect(document.querySelector(".o_baseer_report_period").textContent.includes("Baseer")).toBe(true);
    expect(document.querySelector(".o_baseer_report_period").textContent.includes("Oct 2026")).toBe(true);
    await click('.o_baseer_pl_section button[aria-label="Income"]');
    await waitUntil(() => document.querySelector(".o_baseer_pl_account"));
    expect(calls.map(([method]) => method)).toEqual(["get_report", "get_accounts"]);
    expect(document.querySelector(".o_baseer_pl_account td.is-share").textContent.trim()).toBe("100.00%");
    expect(document.querySelector(".o_baseer_pl_channel td.is-share").textContent.trim()).toBe("100.00%");
    expect(document.querySelector(".o_baseer_pl_lines_row")).toBe(null);
    expect(BaseerProfitLossReport.prototype.rowColspan.call({ reportPeriods: periods })).toBe(5);
});

test("PDF prints applied filters and rejects a late action after company change", async () => {
    let active = 1;
    const calls = [];
    const actions = [];
    let finish;
    const report = Object.create(BaseerProfitLossReport.prototype);
    Object.defineProperty(report, "activeCompanyId", { get: () => active });
    Object.assign(report, {
        appliedFilters: structuredClone(filters), requestToken: 4, companyGeneration: 2, lang: "en",
        state: { report: {}, loading: false, printing: false, error: "" },
        orm: { call: (...args) => { calls.push(args); return new Promise((resolve) => { finish = resolve; }); } },
        env: { services: { action: { doAction: async (action) => actions.push(action) } } },
    });
    const pending = report.printReport();
    expect(calls[0][1]).toBe("action_print");
    expect(calls[0][2][0].company_id).toBe(1);
    active = 2;
    report.requestToken += 1;
    report.companyGeneration += 1;
    active = 1;
    report.requestToken += 1;
    report.companyGeneration += 1;
    finish({ type: "ir.actions.report", report_name: "baseer_profit_loss_report.profit_loss_pdf_portrait" });
    await pending;
    expect(actions).toEqual([]);
});

test("PDF opens the server action only for the current report generation", async () => {
    const actions = [];
    const report = Object.create(BaseerProfitLossReport.prototype);
    Object.defineProperty(report, "activeCompanyId", { get: () => 1 });
    Object.assign(report, {
        appliedFilters: structuredClone(filters), requestToken: 7, companyGeneration: 3, lang: "en",
        state: { report: {}, loading: false, printing: false, error: "" },
        orm: { call: async (_model, method, args) => {
            expect(method).toBe("action_print");
            expect(args[0].company_id).toBe(1);
            return { type: "ir.actions.report", report_name: "baseer_profit_loss_report.profit_loss_pdf_portrait" };
        } },
        env: { services: { action: { doAction: async (action) => actions.push(action) } } },
    });
    await report.printReport();
    expect(actions.length).toBe(1);
    expect(report.state.printing).toBe(false);
});

test("monthly paper caption keeps explicit dates for a partial month", () => {
    const context = {
        primaryPeriod: { date_from: "2026-10-07", date_to: "2026-10-31", display_label: "Oct 2026", label: "2026-10-07 — 2026-10-31" },
        appliedFilters: { period: { kind: "month" } },
    };
    expect(Object.getOwnPropertyDescriptor(BaseerProfitLossReport.prototype, "reportPeriodCaption").get.call(context)).toBe("2026-10-07 — 2026-10-31");
});

test("profit and loss A-to-B-to-A ignores stale contexts", async () => {
    let active = 1;
    const pending = [];
    const report = Object.create(BaseerProfitLossReport.prototype);
    Object.defineProperty(report, "activeCompanyId", { get: () => active });
    Object.assign(report, {
        companyGeneration: 0, requestToken: 0, appliedFilters: null, lang: "en",
        state: { filters: structuredClone(filters), journals: [], report: null, error: "", loading: false,
            expanded: {}, expandedCategories: {}, pages: {}, accountLoading: {} },
        orm: { call: () => new Promise((resolve) => pending.push(resolve)) },
        apply: async () => { report.state.report = { company_id: report.state.filters.company_id }; },
    });
    const firstA = report.refreshActiveCompany();
    active = 2;
    const B = report.refreshActiveCompany();
    active = 1;
    const secondA = report.refreshActiveCompany();
    pending[2]({ default_company_id: 1, journals: [{ id: 30 }] });
    await secondA;
    pending[0]({ default_company_id: 1, journals: [{ id: 10 }] });
    pending[1]({ default_company_id: 2, journals: [{ id: 20 }] });
    await Promise.all([firstA, B]);
    expect(report.state.filters.company_id).toBe(1);
    expect(report.state.journals).toEqual([{ id: 30 }]);
    expect(report.state.report.company_id).toBe(1);
});

test("applied export scope never adopts an unfinished draft edited during report load", async () => {
    patchWithCleanup(user, { activeCompany: { id: 1 } });
    let resolve;
    const report = Object.create(BaseerProfitLossReport.prototype);
    Object.assign(report, {
        companyGeneration: 0, requestToken: 0, appliedFilters: null, lang: "en",
        state: { filters: structuredClone(filters), journals: [], report: null, error: "", loading: false,
            expanded: {}, expandedCategories: {}, pages: {}, accountLoading: {} },
        orm: { call: () => new Promise((done) => { resolve = done; }) },
    });
    const pending = report.apply();
    report.state.filters.period.kind = "custom";
    report.state.filters.period.date_from = "2026-12-01";
    report.state.filters.journal_ids.push(99);
    resolve({ rows: [], periods, period_controls: { anchor_date: "2026-10-15" } });
    await pending;
    expect(report.appliedFilters.period.kind).toBe("month");
    expect(report.appliedFilters.period.date_from).toBe("");
    expect(report.appliedFilters.journal_ids).toEqual([]);
    expect(report.state.filters.period.kind).toBe("custom");
});

test("segmented period controls render four dropdowns, month grid, and comparison popover", async () => {
    patchWithCleanup(user, { lang: "en_US" });
    const calls = [];
    await mountReport(calls);
    const segments = document.querySelectorAll(".o_baseer_plf_seg");
    expect(segments.length).toBe(4);
    expect(document.querySelectorAll(".o_baseer_plf_seg.is-active").length).toBe(1);
    expect(document.querySelector("[data-testid='period-kind-month']").classList.contains("is-active")).toBe(true);
    await click("[data-testid='period-kind-month']");
    await waitUntil(() => document.querySelector(".o_baseer_plf_month_menu"));
    expect(document.querySelectorAll(".o_baseer_plf_month_menu .dropdown-item").length).toBe(12);
    await click('.o_baseer_pl_filter_chip[aria-label="Comparison"]');
    await waitUntil(() => document.querySelector(".o_baseer_pl_native_dropdown.o_baseer_pl_comparison_menu"));
    expect(document.querySelectorAll(".o_baseer_pl_comparison_popover .dropdown-item").length).toBe(4);
});

test("PeriodBasisFilters disables future months and emits period and custom selections", async () => {
    const periodFiltersXml = await fetchPeriodFiltersTemplate();
    const templates = "<templates>" + periodFiltersXml.replace(/<\?xml[^>]*>/, "").replace(/<templates[^>]*>/, "").replace("</templates>", "") + "</templates>";
    const selectedPeriods = [];
    const customApplied = [];
    const props = {
        filters: structuredClone(filters),
        primaryPeriod: periods[0],
        lang: "en",
        loading: false,
        defaults: { recognition_basis: "payment", period: { kind: "month", anchor_date: "2026-10-15" } },
        today: "2026-10-20",
        onSelectPeriod: (kind, anchor) => selectedPeriods.push([kind, anchor]),
        onApplyCustom: (from, to) => customApplied.push([from, to]),
        onNavigate: () => {},
        onSetBasis: () => {},
        onReset: () => {},
    };
    await mountWithCleanup(PeriodBasisFilters, { templates, props });
    expect(document.querySelectorAll(".o_baseer_plf_seg").length).toBe(4);
    expect(document.querySelectorAll(".o_baseer_plf_seg.is-active").length).toBe(1);

    await click("[data-testid='period-kind-month']");
    await waitUntil(() => document.querySelector(".o_baseer_plf_month_menu"));
    const monthItems = document.querySelectorAll(".o_baseer_plf_month_menu .dropdown-item");
    expect(monthItems.length).toBe(12);
    expect(monthItems[9].disabled).toBe(false);
    expect(monthItems[10].disabled).toBe(true);
    expect(monthItems[10].getAttribute("aria-disabled")).toBe("true");
    expect(monthItems[10].classList.contains("is-disabled")).toBe(true);
    expect(monthItems[11].disabled).toBe(true);
    expect(monthItems[11].getAttribute("aria-disabled")).toBe("true");
    await click(monthItems[8]);
    expect(selectedPeriods[0]).toEqual(["month", "2026-09-01"]);

    await click("[data-testid='period-kind-quarter']");
    await waitUntil(() => document.querySelector(".o_baseer_plf_quarter_menu"));
    const quarterItems = document.querySelectorAll(".o_baseer_plf_quarter_menu .dropdown-item");
    expect(quarterItems.length).toBe(4);
    await click(quarterItems[2]);
    expect(selectedPeriods[1]).toEqual(["quarter", "2026-07-01"]);

    await click("[data-testid='period-kind-fiscal_year']");
    await waitUntil(() => document.querySelector(".o_baseer_plf_year_menu"));
    const year2025 = document.querySelector(".o_baseer_plf_year_menu [data-anchor='2025-12-31']");
    expect(year2025).not.toBe(null);
    await click(year2025);
    expect(selectedPeriods[2]).toEqual(["fiscal_year", "2025-12-31"]);

    await click("[data-testid='period-kind-custom']");
    await waitUntil(() => document.querySelector(".o_baseer_plf_custom_menu"));
    const fromInput = document.querySelector(".o_baseer_plf_custom_menu input[name='date_from']");
    const toInput = document.querySelector(".o_baseer_plf_custom_menu input[name='date_to']");
    fromInput.value = "2026-10-20";
    fromInput.dispatchEvent(new Event("input", { bubbles: true }));
    toInput.value = "2026-10-01";
    toInput.dispatchEvent(new Event("input", { bubbles: true }));
    await click(".o_baseer_plf_apply_btn");
    await waitUntil(() => document.querySelector(".o_baseer_plf_custom_error"));
    expect(document.querySelector(".o_baseer_plf_custom_error").getAttribute("role")).toBe("alert");
    expect(customApplied).toEqual([]);

    fromInput.value = "2026-09-01";
    fromInput.dispatchEvent(new Event("input", { bubbles: true }));
    toInput.value = "2026-09-30";
    toInput.dispatchEvent(new Event("input", { bubbles: true }));
    await click(".o_baseer_plf_apply_btn");
    expect(customApplied).toEqual([["2026-09-01", "2026-09-30"]]);
});

test("selectPeriod, applyCustomPeriod, and resetPeriodFilters validate inputs and update filter state", async () => {
    let applyCount = 0;
    const context = {
        defaultFilters: { recognition_basis: "payment", period: { kind: "month", anchor_date: "2026-10-15" } },
        state: {
            filters: {
                recognition_basis: "payment",
                period: { kind: "month", anchor_date: "2026-10-15", direction: 1, date_from: "", date_to: "" },
                comparison: { kind: "previous_period", order: "descending", count: 1, date_from: "", date_to: "" },
                journal_ids: [3],
            },
        },
        apply: async () => { applyCount += 1; },
    };

    await BaseerProfitLossReport.prototype.selectPeriod.call(context, "custom", "2026-07-01");
    await BaseerProfitLossReport.prototype.selectPeriod.call(context, "invalid", "2026-07-01");
    await BaseerProfitLossReport.prototype.selectPeriod.call(context, "month", "not-a-date");
    await BaseerProfitLossReport.prototype.selectPeriod.call(context, "month", "2026-10-15");
    expect(applyCount).toBe(0);

    await BaseerProfitLossReport.prototype.selectPeriod.call(context, "quarter", "2026-07-01");
    expect(context.state.filters.period.kind).toBe("quarter");
    expect(context.state.filters.period.anchor_date).toBe("2026-07-01");
    expect(context.state.filters.period.direction).toBe(0);
    expect(applyCount).toBe(1);

    await BaseerProfitLossReport.prototype.applyCustomPeriod.call(context, "", "2026-09-30");
    await BaseerProfitLossReport.prototype.applyCustomPeriod.call(context, "2026-10-01", "2026-09-30");
    expect(applyCount).toBe(1);

    await BaseerProfitLossReport.prototype.applyCustomPeriod.call(context, "2026-09-01", "2026-09-30");
    expect(context.state.filters.period.kind).toBe("custom");
    expect(context.state.filters.period.direction).toBe(0);
    expect(context.state.filters.period.date_from).toBe("2026-09-01");
    expect(context.state.filters.period.date_to).toBe("2026-09-30");
    expect(applyCount).toBe(2);

    context.state.filters.recognition_basis = "accrual";
    await BaseerProfitLossReport.prototype.resetPeriodFilters.call(context);
    expect(context.state.filters.period).toEqual({
        kind: "month", anchor_date: "2026-10-15", direction: 0, date_from: "", date_to: "",
    });
    expect(context.state.filters.recognition_basis).toBe("payment");
    expect(context.state.filters.comparison.kind).toBe("previous_period");
    expect(context.state.filters.journal_ids).toEqual([3]);
    expect(applyCount).toBe(3);
});

test("mounted Arabic report keeps backend values and exposes Arabic period filters", async () => {
    patchWithCleanup(user, { lang: "ar_001" });
    await mountReport([]);
    expect(document.querySelector(".o_baseer_pl_report").getAttribute("dir")).toBe("rtl");
    expect(document.querySelector(".o_baseer_report_title").textContent.trim()).toBe("الأداء المالي — الربح والخسارة");
    expect(document.querySelector("[data-testid='tax-inclusive-note']").textContent.trim()).toBe("الأرقام شاملة الضريبة");
    expect(document.querySelector(".o_baseer_pl_table thead th.is-share").textContent.trim()).toBe("% من الإيرادات");
    expect(document.querySelector('.o_baseer_pl_filter_chip[aria-label="المقارنة"]').textContent.includes("دون مقارنة") || document.querySelector('.o_baseer_pl_filter_chip[aria-label="المقارنة"]').textContent.includes("الفترة السابقة")).toBe(true);
    expect(document.querySelector(".o_baseer_pl_result .is-negative").textContent).toBe("-50.00");
    expect(document.querySelector("[data-testid='recognition-basis-filter']").textContent.includes("الأساس: الدفع الفعلي")).toBe(true);
});

test("recognition basis filter switches between payment and accrual and reference rows open dedicated drill kinds", async () => {
    patchWithCleanup(user, { lang: "en_US" });
    const calls = [];
    const dialogs = await mountReport(calls);
    expect(document.querySelector("[data-testid='recognition-basis-filter']").textContent.includes("Basis: Payment date")).toBe(true);
    await click("[data-testid='recognition-basis-filter']");
    await waitUntil(() => document.querySelector(".o_baseer_pl_basis_popover"));
    const items = document.querySelectorAll(".o_baseer_pl_basis_popover .dropdown-item");
    expect(items.length).toBe(2);
    await click(items[1]);
    await waitUntil(() => calls.filter(([method]) => method === "get_report").length === 2);
    expect(calls.filter(([method]) => method === "get_report")[1][1][0].recognition_basis).toBe("accrual");
    const drillCalls = [];
    BaseerProfitLossReport.prototype.openRowDrill.call(
        { drill: { open: (sel) => drillCalls.push(sel) } },
        { key: "unpaid_vendor_bills", kind: "reference", drill_kind: "unpaid_vendor_bills" },
        "current",
    );
    expect(drillCalls).toEqual([{ kind: "unpaid_vendor_bills", period_key: "current" }]);
    expect(dialogs.length).toBe(0);
});
