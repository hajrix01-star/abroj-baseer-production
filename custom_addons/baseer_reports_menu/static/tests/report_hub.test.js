/** @odoo-module **/

import { expect, test } from "@odoo/hoot";
import { allowedReports, initialReportKey, legacyReceivableActionOptions, reportsWithoutAccountingDuplicates } from "@baseer_reports_menu/report_hub";
import { ReportSelector } from "@baseer_reports_menu/report_selector";

class ReportComponent {}

test("retired receivables and visible accounting duplicates disappear from the hub", () => {
    const profit = { key: "profit_loss", label: { en: "Profit and Loss" } };
    const activity = { key: "account_activity" };
    const receivable = { key: "aged_receivable" };
    const vat = { key: "vat" };
    const reports = [profit, activity, receivable, vat];
    const menus = [
        { xmlid: "baseer_report_engine.menu_aged_receivable", actionID: 10 },
        { xmlid: "baseer_report_engine.menu_profit_and_loss", actionID: 11 },
        { xmlid: "baseer_report_engine_vat.menu_vat", actionID: false },
    ];

    expect(reportsWithoutAccountingDuplicates(reports, [], 1)).toEqual([profit, activity, vat]);
    const visible = reportsWithoutAccountingDuplicates(reports, menus, 1);
    expect(visible.map((report) => report.key)).toEqual(["profit_loss", "account_activity", "vat"]);
    expect(visible[0].label.ar).toBe("الربح والخسارة شامل الضريبة");
    expect(visible[0].label.en).toBe("Profit and Loss (VAT Inclusive)");
    expect(profit.label.en).toBe("Profit and Loss");
});

test("VAT stays available from the hub when the accounting report cannot use the active companies", () => {
    const reports = [{ key: "vat" }];
    const menus = [{ xmlid: "baseer_report_engine_vat.menu_vat", actionID: 12 }];

    expect(reportsWithoutAccountingDuplicates(reports, menus, 1)).toEqual([]);
    expect(reportsWithoutAccountingDuplicates(reports, menus, 2)).toEqual(reports);
});

test("profit and loss opens first when permitted, otherwise the first permitted report opens", async () => {
    const reports = [
        { key: "vat", sequence: 10, kind: "component", component: ReportComponent, groups: ["invoice"] },
        { key: "profit_loss", sequence: 40, kind: "component", component: ReportComponent, groups: ["accounting"] },
    ];
    expect(initialReportKey(await allowedReports(reports, async () => true))).toBe("profit_loss");
    expect(initialReportKey(await allowedReports(reports, async (group) => group === "invoice"))).toBe("vat");
    expect(initialReportKey([])).toBe("");
});

test("the shared selector uses the permitted report title in the current language", () => {
    const context = {
        props: { options: [{ key: "vat", label: { ar: "ضريبة القيمة المضافة", en: "VAT" } }],
            selectedKey: "vat", label: "اختر تقريرًا", lang: "ar" },
        reportName: ReportSelector.prototype.reportName,
    };
    expect(ReportSelector.prototype.selectedName.call(context)).toBe("ضريبة القيمة المضافة");
    context.props.selectedKey = "missing";
    expect(ReportSelector.prototype.selectedName.call(context)).toBe("اختر تقريرًا");
});

test("the shared selector forwards the selected report key to the hub", () => {
    const selected = [];
    ReportSelector.prototype.selectReport.call({ props: { onSelect: (key) => selected.push(key) } }, "tobacco");
    expect(selected).toEqual(["tobacco"]);
});

test("the report selector shows only allowed real registrations in a stable order", async () => {
    const reports = [
        { key: "tobacco", sequence: 20, kind: "component", component: ReportComponent,
            groups: ["invoice"], requiredGroups: ["pos"] },
        { key: "activity", sequence: 30, kind: "component", component: ReportComponent,
            groups: ["accounting"] },
        { key: "vat", sequence: 10, kind: "component", component: ReportComponent,
            groups: ["accounting"] },
    ];
    const result = await allowedReports(reports, async (group) => group === "accounting");
    expect(result.map((report) => report.key)).toEqual(["vat", "activity"]);
});

test("POS reporting requires both an accounting and a POS group", async () => {
    const report = [{ key: "tobacco", sequence: 20, kind: "component",
        component: ReportComponent, groups: ["accounting", "invoice"],
        requiredGroups: ["pos_user", "pos_manager"] }];
    const invoiceOnly = await allowedReports(report, async (group) => group === "invoice");
    expect(invoiceOnly).toEqual([]);
    const invoiceAndPos = await allowedReports(report,
        async (group) => ["invoice", "pos_user"].includes(group));
    expect(invoiceAndPos.map((item) => item.key)).toEqual(["tobacco"]);
});

test("legacy wizard forms are never mounted as report pages", async () => {
    const reports = [{ key: "vat", sequence: 10, kind: "form", actionXmlId: "legacy",
        groups: ["accounting"] }];
    expect(await allowedReports(reports, async () => true)).toEqual([]);
});

test("a legacy receivables link preserves a cutoff through the native report and requires menu access", () => {
    const menu = { xmlid: "baseer_report_engine.menu_aged_receivable", actionID: 10 };
    expect(legacyReceivableActionOptions([])).toBe(null);
    expect(legacyReceivableActionOptions([{ ...menu, actionID: false }])).toBe(null);
    expect(legacyReceivableActionOptions([menu], { cutoff_date: "wrong" })).toEqual({
        stackPosition: "replaceCurrentAction",
    });
    expect(legacyReceivableActionOptions([menu], { cutoff_date: "2026-11-30" })).toEqual({
        stackPosition: "replaceCurrentAction",
        additionalContext: { baseer_options: {
            preset: "custom", as_of: "2026-11-30", posted_only: true, aging_basis: "due_date",
            account_types: ["receivable", "non_trade_receivable"],
        } },
    });
});
