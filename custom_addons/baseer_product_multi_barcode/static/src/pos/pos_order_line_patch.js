import { patch } from "@web/core/utils/patch";
import { PosOrderline } from "@point_of_sale/app/models/pos_order_line";

patch(PosOrderline.prototype, {
    _getScannedPackaging(code) {
        const units = this.models["product.uom"].getAllBy("barcode");
        const base = code.base_code;
        const stripped = base && /^0\d+$/.test(base) ? base.replace(/^0+/, "") || "0" : null;
        const packaging = units[code.code] || units[base] || (stripped && units[stripped]);
        return packaging && packaging.product_id?.id === this.product_id.id ? packaging : null;
    },

    setOptions(options) {
        super.setOptions(options);
        if (!options.code) {
            return;
        }
        const packaging = this._getScannedPackaging(options.code);
        if (!packaging) {
            return;
        }
        const units = this.models["product.uom"].getAllBy("barcode");
        if (!units[options.code.code]) {
            this.setQuantity(packaging.uom_id.factor / this.product_id.product_tmpl_id.uom_id.factor);
        }
        if (packaging.sale_price > 0) {
            const qty = this.getQuantity();
            if (qty > 0) {
                const rawUnitPrice = packaging.sale_price / qty;
                const roundedUnitPrice = this.unitPricePrecision.round(rawUnitPrice);
                if (this.currency.isZero(
                    this.currency.round(roundedUnitPrice * qty) - this.currency.round(packaging.sale_price)
                )) {
                    this.setUnitPrice(roundedUnitPrice);
                    this.setDiscount(0);
                } else {
                    const step = this.unitPricePrecision.rounding || 0.01;
                    const baseUnitPrice = this.price_unit > 0 && this.price_unit * qty > packaging.sale_price
                        ? this.price_unit
                        : this.unitPricePrecision.round(Math.ceil((rawUnitPrice - 1e-12) / step) * step);
                    const discount = (1 - packaging.sale_price / (baseUnitPrice * qty)) * 100;
                    const displayDiscount = [2, 3, 4, 5, 6]
                        .map((dp) => Number(discount.toFixed(dp)))
                        .find((candidate) => this.currency.isZero(
                            this.currency.round(baseUnitPrice * qty * (1 - candidate / 100)) -
                            this.currency.round(packaging.sale_price)
                        )) ?? discount;
                    this.setUnitPrice(baseUnitPrice);
                    this.setDiscount(displayDiscount);
                }
                this.price_type = "manual";
                this.uiState.customBarcodeId = packaging.id;
            }
        }
    },

    canBeMergedWith(orderline) {
        const thisCustom = this.uiState?.customBarcodeId || null;
        const otherCustom = orderline.uiState?.customBarcodeId || null;
        if (thisCustom || otherCustom) {
            if (thisCustom !== otherCustom) {
                return false;
            }
            return (
                this.unitPricePrecision.round(Math.abs(this.price_unit - orderline.price_unit)) < (this.unitPricePrecision.rounding || 0.01) &&
                Math.abs(this.getDiscount() - orderline.getDiscount()) < 1e-9 &&
                this.price_type === orderline.price_type &&
                this.getNote() === orderline.getNote() &&
                (this.getCustomerNote() || "") === (orderline.getCustomerNote() || "") &&
                this.full_product_name === orderline.full_product_name &&
                this.getProduct().id === orderline.getProduct().id &&
                this.isPosGroupable() && !this.isLotTracked() &&
                !this.refunded_orderline_id && !orderline.isPartOfCombo()
            );
        }
        return super.canBeMergedWith(orderline);
    },
});
