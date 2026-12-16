/** @odoo-module **/

import { Component, onMounted, onWillDestroy, useRef, useState } from "@odoo/owl";
import { AutoComplete } from "@web/core/autocomplete/autocomplete";
import { Dialog } from "@web/core/dialog/dialog";
import { _t } from "@web/core/l10n/translation";
import { useService } from "@web/core/utils/hooks";

const ITEM_MODEL = "baseer.end.day.item";
const REPORT_MODEL = "baseer.end.day.report";
const RECEIPT_MODEL = "baseer.end.day.receipt.photo";
const SUPPLIER_PAGE = 80;
const MAX_RECEIPT_PHOTOS = 3;
const MAX_PHOTO_BYTES = 8 * 1024 * 1024;
const MAX_PREPARED_BYTES = 2 * 1024 * 1024;
const PHOTO_FORMATS = /^image\/(jpeg|png|webp)$/i;
const PHOTO_EXTENSIONS = /\.(jpe?g|png|webp)$/i;
const HEIC_FORMATS = /(?:^image\/hei[cf](?:-sequence)?$|\.hei[cf]$)/i;
const MAX_GAS_CYLINDER_COUNT = 2147483647;

function relation(value) {
    if (Array.isArray(value)) {
        return { id: value[0], name: value[1] };
    }
    return value?.id ? { id: value.id, name: value.display_name || value.name } : null;
}

export function normalizeEndDayAmount(value) {
    return value.trim()
        .replace(/[٠-٩]/g, (digit) => String(digit.charCodeAt(0) - 0x660))
        .replace(/[۰-۹]/g, (digit) => String(digit.charCodeAt(0) - 0x6f0))
        .replace(/[٫,]/g, ".");
}

function amountNumber(value) {
    const normalized = normalizeEndDayAmount(value);
    if (!/^(?:\d+(?:\.\d{1,2})?|\.\d{1,2})$/.test(normalized)) {
        return NaN;
    }
    return Number(normalized);
}

function message(error, fallback) {
    return error?.data?.message || fallback;
}

function readPhoto(file) {
    return new Promise((resolve, reject) => {
        const reader = new FileReader();
        reader.onload = () => resolve(String(reader.result).split(",", 2)[1]);
        reader.onerror = () => reject(reader.error);
        reader.onabort = reject;
        reader.readAsDataURL(file);
    });
}

async function prepareJpeg(url) {
    const image = new Image();
    image.src = url;
    await image.decode();
    const scale = Math.min(1, 2200 / Math.max(image.naturalWidth, image.naturalHeight));
    const canvas = document.createElement("canvas");
    canvas.width = Math.max(1, Math.round(image.naturalWidth * scale));
    canvas.height = Math.max(1, Math.round(image.naturalHeight * scale));
    const context = canvas.getContext("2d", { alpha: false });
    context.fillStyle = "#fff";
    context.fillRect(0, 0, canvas.width, canvas.height);
    context.drawImage(image, 0, 0, canvas.width, canvas.height);
    for (const quality of [0.9, 0.78, 0.64]) {
        const photo = await new Promise((resolve) => canvas.toBlob(resolve, "image/jpeg", quality));
        if (photo && photo.size <= MAX_PREPARED_BYTES) {
            return photo;
        }
    }
    return null;
}

export class EndDayReceiptViewer extends Component {
    static template = "baseer_end_of_day.EndDayReceiptViewer";
    static components = { Dialog };
    static props = {
        photos: Array,
        initialIndex: { type: Number, optional: true },
        close: Function,
    };

    setup() {
        this.orm = useService("orm");
        this.state = useState({ index: 0, url: "", loading: false, error: "" });
        this.request = 0;
        this.objectUrl = "";
        onMounted(() => this.open(this.props.initialIndex ?? 0));
        onWillDestroy(() => {
            this.request++;
            this.releaseImage();
        });
    }

    get title() {
        return _t("Invoice photos");
    }

    get photoLabel() {
        return _t("Photo %s", this.state.index + 1);
    }

    releaseImage() {
        if (this.objectUrl) {
            URL.revokeObjectURL(this.objectUrl);
            this.objectUrl = "";
        }
    }

    async open(index) {
        const photo = this.props.photos[index];
        const request = ++this.request;
        this.releaseImage();
        Object.assign(this.state, { index, url: photo.url || "", error: "", loading: !photo.url });
        if (photo.url) {
            return;
        }
        try {
            const encoded = await this.orm.call(RECEIPT_MODEL, "get_image", [[photo.id]]);
            if (request === this.request) {
                const bytes = Uint8Array.from(atob(encoded), (byte) => byte.charCodeAt(0));
                this.objectUrl = URL.createObjectURL(new Blob([bytes], { type: "image/jpeg" }));
                this.state.url = this.objectUrl;
            }
        } catch (error) {
            if (request === this.request) {
                this.state.error = message(error, _t("Could not open the photo."));
            }
        } finally {
            if (request === this.request) {
                this.state.loading = false;
            }
        }
    }
}

export class EndDayEntryDialog extends Component {
    static template = "baseer_end_of_day.EndDayEntryDialog";
    static components = { AutoComplete, Dialog };
    static props = {
        kind: { type: String, validate: (value) => ["cash", "custody", "terminal"].includes(value) },
        companyId: Number,
        entry: { optional: true },
        currencyLabel: { type: String, optional: true },
        close: Function,
        onSave: Function,
        onRemove: { type: Function, optional: true },
        onPrint: { type: Function, optional: true },
    };

    setup() {
        this.orm = useService("orm");
        this.dialog = useService("dialog");
        const entry = this.props.entry || {};
        this.supplierOverridden = Boolean(entry.id);
        this.savedPhotoIds = entry.receipt_photo_ids || [];
        this.photoCounter = 0;
        this.photoUrls = new Set();
        this.cameraInput = useRef("receiptCameraInput");
        this.fileInput = useRef("receiptFileInput");
        this.supplierPicker = useRef("supplierPicker");
        this.supplierCache = { query: null, records: [], total: 0, loading: false };
        this.supplierGeneration = 0;
        this.destroyed = false;
        onWillDestroy(() => {
            this.destroyed = true;
            for (const url of this.photoUrls) {
                URL.revokeObjectURL(url);
            }
        });
        this.state = useState({
            item: relation(entry.item_id),
            supplier: relation(entry.supplier_id),
            employee: relation(entry.employee_id),
            isAdvance: Boolean(entry.is_advance),
            amount: Number(entry.amount) ? Number(entry.amount).toFixed(2) : "",
            trackWeightKg: Boolean(entry.track_weight_kg),
            weightKg: Number(entry.weight_kg) > 0 ? Number(entry.weight_kg).toFixed(2) : "",
            trackGasCylinders: Boolean(entry.track_gas_cylinders),
            gasCylinderCount: entry.gas_cylinder_count ? String(entry.gas_cylinder_count) : "",
            name: entry.name || "",
            invoiceReference: entry.invoice_reference || "",
            note: entry.note || "",
            creator: null,
            confirmRemove: false,
            pending: false,
            printing: false,
            retryRequired: false,
            photos: this.savedPhotoIds.map((id) => ({ id, key: `saved-${id}` })),
            preparingPhotos: false,
            error: "",
        });
        const prefix = `baseer-end-day-entry-${this.env.dialogData.id}`;
        this.fieldIds = Object.fromEntries(
            ["item", "supplier", "employee", "name", "amount", "weight", "gasCylinders", "invoice", "note", "itemName", "itemEnglish", "advance"].map(
                (key) => [key, `${prefix}-${key}`]
            )
        );
        this.itemSources = [{ options: (query) => this.lookup("item", query), optionSlot: "itemRow" }];
        this.supplierSources = [{ options: (query) => this.lookup("supplier", query) }];
        this.employeeSources = [{ options: (query) => this.lookup("employee", query) }];
    }

    get isTerminal() {
        return this.props.kind === "terminal";
    }

    get isCash() {
        return this.props.kind === "cash";
    }

    get showWeight() {
        return this.state.trackWeightKg || Boolean(this.state.weightKg);
    }

    get showGasCylinders() {
        return !this.state.isAdvance && (this.state.trackGasCylinders || Boolean(this.state.gasCylinderCount));
    }

    get requiresInvoicePhoto() {
        return !this.isTerminal && !this.state.isAdvance;
    }

    get hasLinkedVendorBill() {
        return ["draft", "posted", "cancel"].includes(this.props.entry?.vendor_bill_status);
    }

    get receiptOnly() {
        return this.props.entry?.vendor_bill_status === "draft";
    }

    get entryReadOnly() {
        return this.hasLinkedVendorBill && !this.receiptOnly;
    }

    get heading() {
        if (this.isTerminal) {
            return this.props.entry?.id ? _t("Edit terminal") : _t("Add terminal");
        }
        return this.props.entry?.id ? _t("Edit item") : _t("Add item");
    }

    get section() {
        if (this.isTerminal) {
            return _t("Card Terminal Reconciliation");
        }
        return this.isCash ? _t("Cash Expenses") : _t("Petty cash purchases");
    }

    get itemPlaceholder() {
        return _t("Search in Arabic or English");
    }

    get canAddPhoto() {
        return !this.entryReadOnly && !this.photoLimitReached && !this.state.preparingPhotos;
    }

    get photoLimitReached() {
        return this.state.photos.length >= MAX_RECEIPT_PHOTOS;
    }

    get hasNewPhotos() {
        return this.state.photos.some((photo) => photo.image);
    }

    photoLabel(index) {
        return _t("Photo %s", index + 1);
    }

    selectPhoto(source) {
        const input = source === "camera" ? this.cameraInput : this.fileInput;
        input.el.click();
    }

    async addPhoto(event) {
        const [file] = event.target.files;
        event.target.value = "";
        if (!file || !this.canAddPhoto) {
            return;
        }
        this.state.error = "";
        if (file.size > MAX_PHOTO_BYTES) {
            this.state.error = _t("Each photo must be 8 MB or smaller.");
            return;
        }
        const standard = PHOTO_FORMATS.test(file.type) || (!file.type && PHOTO_EXTENSIONS.test(file.name));
        const heic = HEIC_FORMATS.test(file.type) || HEIC_FORMATS.test(file.name);
        if (!standard && !heic) {
            this.state.error = _t("Choose a JPEG, PNG or WebP photo.");
            return;
        }
        const originalUrl = URL.createObjectURL(file);
        this.state.preparingPhotos = true;
        try {
            const image = await prepareJpeg(originalUrl);
            if (!image) {
                throw new Error("Cannot prepare the image");
            }
            if (!this.destroyed) {
                const url = URL.createObjectURL(image);
                this.photoUrls.add(url);
                this.state.photos.push({ key: `new-${++this.photoCounter}`, url, image });
            }
        } catch {
            if (!this.destroyed) {
                this.state.error = _t("Could not open this photo. Try a JPEG, PNG or WebP file.");
            }
        } finally {
            URL.revokeObjectURL(originalUrl);
            if (!this.destroyed) {
                this.state.preparingPhotos = false;
            }
        }
    }

    showPhoto(index) {
        const photos = this.state.photos.map(({ id, url }) => ({ id, url }));
        this.dialog.add(EndDayReceiptViewer, { photos, initialIndex: index });
    }

    removePhoto(index) {
        const [photo] = this.state.photos.splice(index, 1);
        if (photo.url) {
            URL.revokeObjectURL(photo.url);
            this.photoUrls.delete(photo.url);
        }
    }

    async lookup(key, query) {
        try {
            if (key === "supplier") {
                return await this.lookupSuppliers(query);
            }
            return await this.lookupCatalog(key, query);
        } catch {
            return [{ label: _t("Could not load results") }];
        }
    }

    async lookupCatalog(key, query) {
        const company = this.props.companyId;
        const choices = {
            item: {
                model: ITEM_MODEL,
                domain: [
                    ["company_id", "=", company],
                    ...(this.isCash ? [] : [["is_advance", "=", false]]),
                ],
                fields: ["name", "english_name", "is_advance", "default_supplier_id", "track_weight_kg", "track_gas_cylinders"],
            },
            employee: {
                model: "hr.employee.public",
                domain: [["company_id", "=", company], ["active", "=", true]],
                fields: ["name"],
            },
        };
        const { model, domain, fields } = choices[key];
        if (query) {
            domain.push(["display_name", "ilike", query]);
        }
        try {
            const records = await this.orm.searchRead(model, domain, fields, { limit: 12 });
            const options = records.map((record) => ({
                label: record.name,
                data: { english: record.english_name },
                onSelect: () => this.select(key, record),
            }));
            if (!options.length) {
                options.push({ label: _t("No matching records") });
            }
            if (key === "item") {
                options.push({
                    label: _t("Create a new item"),
                    data: { create: true },
                    cssClass: "o_end_day_create_option",
                    onSelect: () => this.openCreator(query),
                });
            }
            return options;
        } catch {
            return [{ label: _t("Could not load results") }];
        }
    }

    async lookupSuppliers(query) {
        const cache = this.supplierCache;
        if (cache.query === query) {
            return this.supplierOptions(cache);
        }
        const generation = ++this.supplierGeneration;
        const result = await this.fetchSuppliers(query, 0);
        if (this.destroyed || generation !== this.supplierGeneration) {
            return this.supplierOptions({ records: result.records, total: result.total });
        }
        this.supplierCache = {
            query,
            records: result.records,
            total: result.total,
            loading: false,
        };
        return this.supplierOptions(this.supplierCache);
    }

    async fetchSuppliers(query, offset) {
        const result = await this.orm.call(REPORT_MODEL, "search_suppliers", [], {
            company_id: this.props.companyId,
            query: query || "",
            limit: SUPPLIER_PAGE,
            offset,
        });
        const records = Array.isArray(result?.records) ? result.records : [];
        const total = Number.isInteger(result?.total) ? result.total : records.length;
        return { records, total };
    }

    supplierOptions(cache) {
        const options = cache.records.map((record) => ({
            label: record.name,
            onSelect: () => this.select("supplier", record),
        }));
        if (!options.length) {
            options.push({ label: _t("No matching records") });
        }
        if (cache.records.length < cache.total) {
            options.push({
                label: _t("Show more suppliers"),
                cssClass: "o_end_day_show_more",
                onSelect: () => this.showMoreSuppliers(),
            });
        }
        return options;
    }

    showMoreSuppliers() {
        const cache = this.supplierCache;
        const generation = this.supplierGeneration;
        if (!cache || cache.loading || cache.records.length >= cache.total) {
            return;
        }
        cache.loading = true;
        this.fetchSuppliers(cache.query, cache.records.length).then((result) => {
            if (this.destroyed || this.supplierCache !== cache || generation !== this.supplierGeneration) {
                if (this.supplierCache === cache) {
                    cache.loading = false;
                }
                return;
            }
            const seen = new Set(cache.records.map((record) => record.id));
            const added = result.records.filter((record) => !seen.has(record.id));
            cache.records.push(...added);
            cache.total = added.length ? result.total : cache.records.length;
            cache.loading = false;
            this.reopenSupplierPicker();
        }).catch(() => {
            if (this.supplierCache === cache) {
                cache.loading = false;
            }
        });
    }

    reopenSupplierPicker() {
        const input = this.supplierPicker.el?.querySelector("input");
        if (!this.destroyed && input) {
            input.click();
        }
    }

    select(key, record) {
        const previousItemId = this.state.item?.id;
        this.state[key] = relation(record);
        if (key === "supplier") {
            this.supplierOverridden = true;
        }
        if (key === "item") {
            this.state.isAdvance = Boolean(record?.is_advance);
            this.state.trackWeightKg = Boolean(record?.track_weight_kg);
            this.state.trackGasCylinders = Boolean(record?.track_gas_cylinders);
            if (previousItemId !== record?.id) {
                this.state.weightKg = "";
                this.state.gasCylinderCount = "";
            }
            if (!this.state.isAdvance) {
                this.state.employee = null;
                if (!this.supplierOverridden) {
                    this.state.supplier = relation(record?.default_supplier_id);
                }
            }
        }
    }

    onLookupBlur(key, { inputValue }) {
        if (inputValue.trim() !== (this.state[key]?.name || "")) {
            this.select(key, null);
        }
    }

    clearSupplier() {
        this.select("supplier", null);
        this.supplierPicker.el?.querySelector("input")?.focus();
    }

    openCreator(query) {
        const arabic = /[\u0600-\u06ff]/.test(query);
        this.state.creator = { name: arabic ? query : "", english: arabic ? "" : query, advance: false };
        this.state.error = "";
    }

    cancelCreator() {
        this.state.creator = null;
        this.state.error = "";
    }

    async createItem() {
        const { name, english, advance } = this.state.creator;
        if (!name.trim()) {
            this.state.error = _t("Enter the item name.");
            return;
        }
        await this.run(async () => {
            const [id] = await this.orm.create(ITEM_MODEL, [{
                name: name.trim(),
                english_name: english.trim(),
                is_advance: this.isCash && advance,
                company_id: this.props.companyId,
            }]);
            this.select("item", { id, name: name.trim(), is_advance: this.isCash && advance });
            this.state.creator = null;
        }, _t("Could not create the item."));
    }

    entryValues() {
        const amount = this.isTerminal && !this.state.amount.trim() ? 0 : amountNumber(this.state.amount);
        if (!Number.isFinite(amount) || (!this.isTerminal && amount <= 0)) {
            this.state.error = _t("Enter a valid amount with no more than two decimal places.");
            return;
        }
        if (this.isTerminal) {
            const name = this.state.name.trim();
            if (!name) {
                this.state.error = _t("Enter the terminal name.");
                return;
            }
            return { name, amount };
        }
        if (!this.state.item) {
            this.state.error = _t("Select an item.");
            return;
        }
        if (this.state.isAdvance && !this.state.employee) {
            this.state.error = _t("Select an active employee for a cash advance.");
            return;
        }
        const rawWeight = this.showWeight ? this.state.weightKg.trim() : "";
        const weight = rawWeight ? amountNumber(rawWeight) : 0;
        if (!Number.isFinite(weight)) {
            this.state.error = _t("Enter a valid weight with no more than two decimal places.");
            return;
        }
        return {
            item_id: this.state.item.id,
            supplier_id: !this.state.isAdvance && (this.state.supplier?.id || false),
            employee_id: this.state.employee?.id || false,
            amount,
            weight_kg: weight,
            invoice_reference: this.state.invoiceReference.trim(),
            note: this.state.note.trim(),
        };
    }

    async printItem() {
        if (!this.props.onPrint || this.state.pending || this.state.retryRequired || this.state.preparingPhotos) {
            return;
        }
        const values = this.entryValues();
        if (values) {
            await this.run(async () => {
                this.state.printing = true;
                try {
                    this.state.error = (await this.props.onPrint(values)) || "";
                } finally {
                    this.state.printing = false;
                }
            }, _t("Could not print the item."));
        }
    }

    async save() {
        if (this.entryReadOnly || this.state.creator || this.state.confirmRemove || this.state.pending || this.state.preparingPhotos) {
            return;
        }
        const fallback = _t("Could not save the entry.");
        if (this.state.retryRequired) {
            return this.run(() => this.submit(this.retryValues), fallback);
        }
        const values = this.receiptOnly ? {} : this.entryValues();
        if (!values) {
            return;
        }
        if (this.requiresInvoicePhoto && !this.state.photos.length) {
            this.state.error = _t("Attach at least one invoice photo to save this purchase.");
            return;
        }
        if (!this.isTerminal && !this.receiptOnly) {
            const rawCount = this.showGasCylinders ? normalizeEndDayAmount(this.state.gasCylinderCount) : "";
            const count = rawCount ? Number(rawCount) : 0;
            if (rawCount && (!/^\d+$/.test(rawCount) || count < 1 || count > MAX_GAS_CYLINDER_COUNT)) {
                this.state.error = _t("Enter a valid whole number of gas cylinders.");
                return;
            }
            values.gas_cylinder_count = count;
        }
        await this.run(async () => {
            if (!this.isTerminal) {
                const uploads = this.state.photos.filter((photo) => photo.image);
                if (uploads.length) {
                    values.receipt_uploads = await Promise.all(uploads.map(async (photo) => ({
                        image: await readPhoto(photo.image),
                    })));
                }
                const current = new Set(this.state.photos.map((photo) => photo.id));
                const removed = this.savedPhotoIds.filter((id) => !current.has(id));
                if (removed.length) {
                    values.receipt_remove_ids = removed;
                }
            }
            await this.submit(values);
        }, fallback);
    }

    async submit(values) {
        try {
            await this.props.onSave(values);
        } catch (error) {
            if (!this.isTerminal && !error?.data) {
                this.retryValues = values;
                this.state.retryRequired = true;
                return;
            }
            throw error;
        }
        this.props.close();
    }

    showAmountPlaceholder() {
        if (amountNumber(this.state.amount) === 0) {
            this.state.amount = "";
        }
    }

    askRemove() {
        this.state.confirmRemove = true;
        this.state.error = "";
    }

    cancelRemove() {
        this.state.confirmRemove = false;
    }

    async remove() {
        await this.run(async () => {
            await this.props.onRemove();
            this.props.close();
        }, _t("Could not remove the entry."));
    }

    async run(operation, fallback) {
        if (this.state.pending) {
            return;
        }
        this.state.pending = true;
        this.state.error = "";
        try {
            await operation();
        } catch (error) {
            this.state.error = message(error, fallback);
        } finally {
            this.state.pending = false;
        }
    }
}
