/** @odoo-module **/

import { after, expect, getFixture, globals, test, withFetch } from "@odoo/hoot";
import { click, queryOne, waitUntil } from "@odoo/hoot-dom";
import { App } from "@odoo/owl";
import { CashMovementPreview, displayCashValue } from "@baseer_cash_report/cash_report";
import { download } from "@web/core/network/download";
import { registry } from "@web/core/registry";
import { user } from "@web/core/user";
import { patchWithCleanup } from "@web/../tests/web_test_helpers";

const OPEN_ACTION = { type: "ir.actions.act_window", res_model: "account.move.line" };

function makePayload(options) {
    const amounts = { amount: "-1234.50", receipt_share: null };
    const columns = [{ name: "Description", expression_label: "name", figure_type: "string" }];
    for (const month of options.months) {
        const key = `month_${month.replace("-", "_")}`;
        columns.push({ name: month, expression_label: key, baseer_month: month, figure_type: "monetary" });
        amounts[key] = "0.00";
    }
    columns.push({ name: "Total", expression_label: "amount", figure_type: "monetary" });
    columns.push({ name: "% of collected sales", expression_label: "receipt_share", figure_type: "baseer_percentage" });
    const drill = { baseer_source_drilldown: true };
    return {
        columns,
        lines: [
            { id: "receipts", name: "Actual receipts", level: 0, unfoldable: true, unfolded: true, meta: drill },
            { id: "receipts/2", name: "Cash journal", level: 1, parent_id: "receipts", meta: drill },
            { id: "note", name: "Balances are monthly snapshots", level: 1, meta: { baseer_role: "note" } },
        ],
        currency: { name: "SAR" },
        meta: { exact_rows: { receipts: amounts, "receipts/2": amounts } },
    };
}

async function mountPreview(lang = "en_US", props = {}) {
    const calls = [];
    const actions = [];
    const downloads = [];
    patchWithCleanup(user, { lang, activeCompany: { id: 3 } });
    patchWithCleanup(download, { _download: async (request) => downloads.push(request) });
    const response = await withFetch(globals.fetch, () => fetch("/baseer_cash_report/static/src/cash_report.xml"));
    expect(response.ok).toBe(true);
    const app = new App(CashMovementPreview, {
        env: { services: {
            orm: {
                async call(model, method, args) {
                    calls.push({ model, method, args });
                    if (method === "bootstrap") {
                        return {
                            companies: [{ id: 3, name: "First company" }, { id: 8, name: "Assigned company" }],
                            options: { company_id: 3, months: ["2026-11"], include_tax: true },
                        };
                    }
                    if (method === "load_report") { return makePayload(args[0]); }
                    if (method === "drill_report") { return OPEN_ACTION; }
                    throw new Error(`Unexpected RPC: ${model}.${method}`);
                },
            },
            notification: { add: () => {} },
            action: { doAction: async (action) => actions.push(action) },
        } },
        templates: await response.text(), props, test: true,
    });
    after(() => app.destroy());
    await app.mount(getFixture());
    await waitUntil(() => Boolean(queryOne(".o_cash_report_table")));
    return { calls, actions, downloads };
}

test("Cash preview restores the preceding company and months from its action state", async () => {
    const options = { company_id: 8, months: ["2026-10", "2026-11"], include_tax: false };
    const { calls } = await mountPreview("en_US", { reportState: { nativeCashPreview: { options, folded: {} } } });
    expect(calls[1]).toEqual({ model: "baseer.cash.report.viewer", method: "load_report", args: [options] });
});

test("Cash preview uses its dedicated hub entitlement and formats exact values without rounding", () => {
    const descriptor = registry.category("baseer_reports").get("cash_category_preview");
    expect(descriptor.groups).toEqual(["baseer_cash_report.group_cash_report_reader"]);
    expect(displayCashValue("-1234567890123456.09", "monetary")).toBe("-1,234,567,890,123,456.09");
    expect(displayCashValue("0.00", "monetary")).toBe("0.00");
    expect(displayCashValue(null, "monetary")).toBe("—");
    expect(displayCashValue("15.25", "baseer_percentage")).toBe("15.25%");
});

test("Cash preview uses one applied snapshot for rendering, opening sources and exporting", async () => {
    const { calls, actions, downloads } = await mountPreview();
    expect(calls.map(({ method }) => method)).toEqual(["bootstrap", "load_report"]);

    const company = queryOne(".o_cash_report_company_select");
    company.value = "8";
    company.dispatchEvent(new Event("change", { bubbles: true }));
    const month = queryOne(".o_cash_report_month_input");
    month.value = "2026-12";
    month.dispatchEvent(new Event("input", { bubbles: true }));
    await click(".o_cash_report_add_month");
    await click(".o_cash_report_vat");
    await waitUntil(() => queryOne(".o_cash_report_xlsx").disabled);
    expect(calls.length).toBe(2);

    await click(".o_cash_report_apply");
    await waitUntil(() => !queryOne(".o_cash_report_xlsx").disabled);
    const filters = { company_id: 8, months: ["2026-11", "2026-12"], include_tax: false };
    expect(calls[2]).toEqual({ model: "baseer.cash.report.viewer", method: "load_report", args: [filters] });
    expect(user.activeCompany.id).toBe(3);

    await click('.o_cash_report_value[data-column="month_2026_12"] .o_cash_report_drill');
    await waitUntil(() => actions.length === 1);
    expect(calls[3].args).toEqual([filters, "receipts", "month_2026_12"]);
    expect(actions).toEqual([OPEN_ACTION]);

    await click(".o_cash_report_xlsx");
    await waitUntil(() => downloads.length === 1);
    expect(downloads[0].url).toBe("/baseer/cash_report/export");
    expect(JSON.parse(downloads[0].data.filters)).toEqual(filters);
    expect(downloads[0].data.file_format).toBe("xlsx");
});

test("Arabic cash preview shows Latin digits, blank cells, month labels and expandable rows", async () => {
    await mountPreview("ar_001");
    const firstRow = ".o_cash_report_table tbody tr:first-child";
    expect(queryOne(".o_cash_report").dir).toBe("rtl");
    expect(queryOne('.o_cash_report_month_chip').textContent).toInclude("2026");
    expect(queryOne(`${firstRow} [data-column="month_2026_11"] bdi`).textContent).toBe("0.00");
    expect(queryOne(`${firstRow} [data-column="receipt_share"] bdi`).textContent).toBe("—");
    expect(queryOne(`${firstRow} [data-column="month_2026_11"] .o_cash_report_mobile_label`).textContent).toInclude("2026");
    expect(queryOne(".o_cash_report_table").textContent).toInclude("Cash journal");
    await click(".o_cash_report_toggle");
    expect(queryOne(".o_cash_report_table").textContent.includes("Cash journal")).toBe(false);
    expect(queryOne(".o_cash_report_toggle").getAttribute("aria-expanded")).toBe("false");
});
