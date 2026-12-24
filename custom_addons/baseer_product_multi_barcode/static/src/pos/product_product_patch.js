import { patch } from "@web/core/utils/patch";
import { normalize } from "@web/core/l10n/utils";
import { ProductProduct } from "@point_of_sale/app/models/product_product";
import { ProductTemplate } from "@point_of_sale/app/models/product_template";

patch(ProductProduct.prototype, {
    get searchString() {
        const barcodes = this.models["product.uom"].getAll().filter(
            (packaging) => packaging.product_id?.id === this.id
        ).map((packaging) => packaging.barcode || "");
        return [super.searchString, normalize(barcodes.join(" "))].join(" ");
    },
});

patch(ProductTemplate.prototype, {
    get searchString() {
        // The core template getter is cached; recompute variant content as units arrive.
        return [super.searchString, ...this.product_variant_ids.map((variant) => variant.searchString)].join(" ");
    },
});
