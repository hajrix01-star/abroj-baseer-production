import { patch } from "@web/core/utils/patch";
import { ProductScreen } from "@point_of_sale/app/screens/product_screen/product_screen";
import { useEffect, onWillUnmount } from "@odoo/owl";

patch(ProductScreen.prototype, {
    setup() {
        super.setup();
        this.autoSearchedWords = new Set();
        this.autoSearchPending = null;
        this.autoSearchDestroyed = false;
        this.autoSearchRevision = 0;
        this.autoSearchWord = undefined;
        useEffect(
            (word, count) => {
                if (word !== this.autoSearchWord) {
                    this.autoSearchWord = word;
                    this.autoSearchRevision++;
                }
                const revision = this.autoSearchRevision;
                if (word.trim().length < 2 || count || this.autoSearchedWords.has(word)) {
                    return;
                }
                const timer = setTimeout(() => this.autoSearchProducts(word, revision), 500);
                return () => clearTimeout(timer);
            },
            () => [this.pos.searchProductWord, this.pos.productsToDisplay.length]
        );
        onWillUnmount(() => { this.autoSearchDestroyed = true; });
    },

    async autoSearchProducts(word, revision) {
        if (this.autoSearchDestroyed || this.pos.searchProductWord !== word ||
            this.pos.productsToDisplay.length || this.autoSearchedWords.has(word)) {
            return;
        }
        this.autoSearchedWords.add(word);
        this.state.currentOffset = 0;
        const pending = this.loadProductFromDB();
        this.autoSearchPending = { word, pending };
        try {
            const result = await pending;
            if (!this.autoSearchDestroyed && this.pos.searchProductWord === word &&
                this.autoSearchRevision === revision) {
                this.state.previousSearchWord = word;
                this.state.currentOffset = result.length;
            }
        } catch (error) {
            // A failed automatic lookup must not interrupt offline product search.
            this.autoSearchedWords.delete(word);
        } finally {
            if (this.autoSearchPending?.pending === pending) {
                this.autoSearchPending = null;
            }
        }
    },

    async onPressEnterKey() {
        const word = this.pos.searchProductWord;
        this.autoSearchedWords.add(word);
        if (this.autoSearchPending?.word === word) {
            try {
                await this.autoSearchPending.pending;
            } catch (error) {
                return;
            }
            if (this.pos.searchProductWord !== word || this.autoSearchDestroyed) {
                return;
            }
        }
        return super.onPressEnterKey(...arguments);
    },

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
