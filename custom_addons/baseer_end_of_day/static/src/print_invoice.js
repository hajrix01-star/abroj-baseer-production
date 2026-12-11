/** @odoo-module **/

import { encodeReceiptJpeg } from "@baseer_pos_print_bridge/app/receipt_image";
import { toCanvas } from "@point_of_sale/app/utils/html-to-image";
import { _t } from "@web/core/l10n/translation";
import { registry } from "@web/core/registry";

export async function renderPurchaseInvoice(html) {
    const host = document.createElement("div");
    Object.assign(host.style, { position: "fixed", left: "-2000px", top: "0", pointerEvents: "none" });
    host.setAttribute("aria-hidden", "true");
    const shadow = host.attachShadow({ mode: "open" });
    // The server renders this fragment with the QWeb template's escaped data.
    shadow.innerHTML = html.replace(/[\x00-\x08\x0B\x0C\x0E-\x1F]/g, "");
    const invoice = shadow.querySelector(".end-day-browser-invoice");
    if (!invoice) {
        throw new Error(_t("The purchase invoice preview is unavailable."));
    }
    document.body.append(host);
    try {
        // Trigger font selection on the mounted invoice before waiting for it.
        invoice.getBoundingClientRect();
        await document.fonts.ready;
        const width = Math.ceil(invoice.clientWidth);
        const height = Math.ceil(invoice.clientHeight);
        if (!width || !height) {
            throw new Error(_t("The purchase invoice could not be rendered."));
        }
        const canvas = await toCanvas(invoice, {
            backgroundColor: "#ffffff", width, height,
            pixelRatio: 576 / width, includeQueryParams: true,
        });
        return encodeReceiptJpeg(canvas);
    } finally {
        host.remove();
    }
}

registry.category("actions").add("baseer_end_of_day.print_invoice", async (env, action) => {
    const model = "baseer.end.day.line";
    const args = [[action.params.line_id]];
    const html = await env.services.orm.call(model, "get_invoice_print_html", args);
    const image = await renderPurchaseInvoice(html);
    const result = await env.services.orm.call(model, "enqueue_invoice_image", [...args, image]);
    await env.services.action.doAction(result);
});
