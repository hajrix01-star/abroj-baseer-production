import { patch } from "@web/core/utils/patch";
import { ProductScreen } from "@point_of_sale/app/screens/product_screen/product_screen";

patch(ProductScreen.prototype, {
    async _getProductByBarcode(code) {
        const product = await super._getProductByBarcode(code);
        if (product) {
            return product;
        }
        const stripped = /^0\d+$/.test(code.base_code) ? String(parseInt(code.base_code, 10)) : null;
        const units = this.pos.models["product.uom"];
        return (units.getBy("barcode", code.base_code) ||
            (stripped && units.getBy("barcode", stripped)))?.product_id;
    },
});
