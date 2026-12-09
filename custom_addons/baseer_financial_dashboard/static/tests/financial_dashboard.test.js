/** @odoo-module **/

import { expect, globals, test, withFetch } from "@odoo/hoot";
import { IsolatedFinancialProfitLoss } from "@baseer_financial_dashboard/isolated_profit_loss";
function isolatedReport(language = "ar") {
    const instance = Object.create(IsolatedFinancialProfitLoss.prototype);
    instance.lang = language;
    instance.state = { filters: { tax_inclusive: true, period: { kind: "month" }, comparison: { kind: "none" }, journal_ids: [] }, report: null };
    return instance;
}

test("financial filters keep the displayed report and expansion until the replacement arrives", async () => {
    const component = isolatedReport();
    Object.defineProperty(component, "activeCompanyId", { value: 1 });
    component.requestToken = 0;
    component.companyGeneration = 1;
    const previous = { rows: [{ key: "previous" }] };
    const next = { rows: [{ key: "next" }] };
    component.state.report = previous;
    component.state.expanded = { income: true };
    component.appliedFilters = component.cloneFilters();
    let finish;
    component.orm = { call: () => new Promise((resolve) => { finish = resolve; }) };

    const request = component.apply();
    expect(component.state.report).toBe(previous);
    expect(component.state.expanded.income).toBe(true);
    expect(component.appliedFilters).toBe(null);
    expect(component.state.loading).toBe(true);
    finish(next);
    await request;
    expect(component.state.report).toBe(next);
    expect(component.state.expanded).toEqual({});
    expect(component.state.loading).toBe(false);
    component.invalidate();
    expect(component.state.report).toBe(null);
});

async function isolatedTemplate() {
    const response = await withFetch(globals.fetch, () => fetch("/baseer_financial_dashboard/static/src/isolated_profit_loss.xml"));
    expect(response.ok).toBe(true);
    return await response.text();
}

test("isolated financial P&L is always VAT inclusive, has no toggle and says so", async () => {
    const source = await isolatedTemplate();
    expect(source.includes('data-testid="tax-inclusive-note"')).toBe(true);
    expect(source.includes("toggleTaxBasis")).toBe(false);
    expect(source.includes("o_baseer_pl_tax_toggle")).toBe(false);
    expect(source.includes('data-testid="reconciliation-warning"')).toBe(true);
    expect(source.includes('data-testid="reconciliation-ok"')).toBe(false);
    expect(source.includes('data-testid="financial-notes"')).toBe(false);
    expect(source.includes("o_baseer_report_notice")).toBe(false);
    expect(/\bString\(|\bNumber\(/.test(source)).toBe(false);
    const report = isolatedReport("ar");
    expect(report.labels.taxInclusiveNote).toBe("الأرقام شاملة الضريبة");
    expect(isolatedReport("en").labels.taxInclusiveNote).toBe("Figures include VAT");
    expect("toggleTaxBasis" in report).toBe(false);
});

test("isolated financial P&L names materials cost and shows revenue shares", async () => {
    const report = isolatedReport("ar");
    expect(report.labels.cost_of_sales).toBe("تكلفة المواد");
    expect(report.labels.expense_direct_cost).toBe("تكلفة المواد");
    expect(isolatedReport("en").labels.cost_of_sales).toBe("Cost of sales");
    const source = await isolatedTemplate();
    expect(source.includes("card.share")).toBe(true);
    expect(source.includes("o_baseer_pl_category")).toBe(true);
    expect(source.includes("expense_breakdown")).toBe(false);
    expect(source.includes("cost_of_sales_breakdown")).toBe(false);
    expect(source.includes("financial-cost-breakdown")).toBe(false);
    expect(source.includes("financial-delivery-apps")).toBe(true);
    expect(source.includes("financial-waterfall")).toBe(false);
    expect(source.includes("is-share")).toBe(true);
    expect(source.includes("categoryDrillKind(row.section || row.key)")).toBe(true);
    expect(source.includes("categoryLineDrillKind(row.section || row.key)")).toBe(true);
    expect(source.includes("kind: 'delivery_app_sales', app_key: app.key, period_key: primaryPeriod.key")).toBe(true);
    expect(source.includes("kind: 'delivery_apps_sales', period_key: primaryPeriod.key")).toBe(true);
    expect(source.includes("toggleCategory(row.section || row.key, category.key)")).toBe(true);
    expect(source.includes("kind: 'row', row_key: card.key, period_key: primaryPeriod.key")).toBe(true);
    expect(source.includes("kind: 'row', row_key: step.key, period_key: primaryPeriod.key")).toBe(false);
    report.state.report = { periods: [{ key: "current", role: "primary" }, { key: "comparison", role: "comparison" }] };
    expect(report.rowColspan()).toBe(5);
});

test("isolated financial P&L warning is empty when reconciled and names the difference on mismatch", () => {
    const report = isolatedReport("ar");
    report.state.report = { periods: [{ key: "current", role: "primary" }], reconciliation: { ok: true, periods: [] } };
    expect(report.reconciliationWarningLines.length).toBe(0);
    report.state.report.reconciliation = { ok: false, periods: [{ key: "current", label: "Oct 2026", difference: "5.00", ledger_line_count: 12, ok: false }] };
    expect(report.reconciliationWarningLines[0].includes("5.00")).toBe(true);
    expect(report.reconciliationWarningLines[0].startsWith("تنبيه: مجموع التقرير لا يطابق مجموع قيود الفترة")).toBe(true);
});

test("isolated financial P&L exposes recognition basis filter and reference row drill routing", async () => {
    const source = await isolatedTemplate();
    expect(source.includes("<PeriodBasisFilters")).toBe(true);
    const periodFiltersResponse = await withFetch(globals.fetch, () => fetch("/baseer_profit_loss_report/static/src/period_filters.xml"));
    expect(periodFiltersResponse.ok).toBe(true);
    const periodFiltersSource = await periodFiltersResponse.text();
    expect(periodFiltersSource.includes('data-testid="recognition-basis-filter"')).toBe(true);
    expect(source.includes("openRowDrill(row,")).toBe(true);
    const arReport = isolatedReport("ar");
    expect(arReport.labels.basisPayment).toBe("تاريخ الدفع الفعلي");
    expect(arReport.labels.basisAccrual).toBe("الأساس المحاسبي");
    const enReport = isolatedReport("en");
    expect(enReport.labels.basisPayment).toBe("Payment date");
    expect(enReport.labels.basisAccrual).toBe("Accrual");
});
