import { patch } from "@web/core/utils/patch";
import { PosOrderline } from "@point_of_sale/app/models/pos_order_line";

patch(PosOrderline.prototype, {
    setOptions(options) {
        super.setOptions(options);
        const code = options.code;
        if (!code) {
            return;
        }
        const units = this.models["product.uom"].getAllBy("barcode");
        // Core already handles the exact scanned code.
        if (units[code.code]) {
            return;
        }
        const base = code.base_code;
        const stripped = base && /^0\d+$/.test(base) ? String(parseInt(base, 10)) : null;
        const packaging = units[base] || (stripped && units[stripped]);
        if (packaging && packaging.product_id?.id === this.product_id.id) {
            this.setQuantity(packaging.uom_id.factor / this.product_id.product_tmpl_id.uom_id.factor);
        }
    },
});
