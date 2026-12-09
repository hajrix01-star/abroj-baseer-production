/** @odoo-module **/

import { Component, onMounted, onWillDestroy, onWillUpdateProps, useState } from "@odoo/owl";
import { _t } from "@web/core/l10n/translation";
import { useService } from "@web/core/utils/hooks";

const REPORT_MODEL = "baseer.end.day.report";
const REPORT_FIELDS = ["business_date", "session_labels", "sales_total", "state"];
const PAGE_SIZE = 8;
const AMOUNT_FORMAT = new Intl.NumberFormat("en-US", {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
});

export class EndDayArchive extends Component {
    static template = "baseer_end_of_day.EndDayArchive";
    static props = {
        companyId: Number,
        companyName: String,
        onOpen: Function,
        onNew: Function,
    };

    setup() {
        this.orm = useService("orm");
        this.action = useService("action");
        this.notification = useService("notification");
        this.companyId = this.props.companyId;
        this.reportRequest = 0;
        this.previewRequest = 0;
        this.images = new Map();
        this.state = useState({
            from: "",
            to: "",
            rows: [],
            page: 0,
            hasNext: false,
            loading: true,
            listError: "",
            selectedId: null,
            format: "a4",
            previewLoading: false,
            previewError: "",
            previewUrl: "",
            shareUrl: "",
            shareFilename: "",
            nativeShare: false,
            printing: false,
        });

        onMounted(() => this.loadReports());
        onWillUpdateProps((props) => {
            if (props.companyId !== this.companyId) {
                this.companyId = props.companyId;
                this.state.rows = [];
                this.state.selectedId = null;
                this.clearImages();
                this.loadReports();
            }
        });
        onWillDestroy(() => {
            this.reportRequest++;
            this.previewRequest++;
            this.revokeImages();
        });
    }

    get selected() {
        return this.state.rows.find((row) => row.id === this.state.selectedId);
    }

    get canPrint() {
        return !this.state.loading && !this.state.printing && this.selected?.state === "confirmed";
    }

    get rangeError() {
        return this.state.from && this.state.to && this.state.from > this.state.to;
    }

    amount(value) {
        return AMOUNT_FORMAT.format(value ?? 0);
    }

    dateLabel(date) {
        return date ? date.split("-").reverse().join("/") : "—";
    }

    setDate(field, event) {
        this.state[field] = event.target.value;
        this.loadReports();
    }

    async loadReports(page = 0) {
        const request = ++this.reportRequest;
        this.state.listError = "";
        if (this.rangeError) {
            this.state.rows = [];
            this.state.hasNext = false;
            this.state.loading = false;
            this.state.selectedId = null;
            this.clearImages();
            return;
        }
        this.state.loading = true;
        const domain = [["company_id", "=", this.companyId]];
        if (this.state.from) {
            domain.push(["business_date", ">=", this.state.from]);
        }
        if (this.state.to) {
            domain.push(["business_date", "<=", this.state.to]);
        }
        try {
            const rows = await this.orm.searchRead(REPORT_MODEL, domain, REPORT_FIELDS, {
                offset: page * PAGE_SIZE,
                limit: PAGE_SIZE + 1,
                order: "business_date desc, id desc",
            });
            if (request !== this.reportRequest) {
                return;
            }
            this.state.rows = rows.slice(0, PAGE_SIZE);
            this.state.page = page;
            this.state.hasNext = rows.length > PAGE_SIZE;
            this.selectReport(this.selected?.id ?? rows[0]?.id ?? null);
        } catch {
            if (request === this.reportRequest) {
                this.state.listError = _t("The saved reports could not be loaded.");
                this.state.rows = [];
                this.state.hasNext = false;
                this.selectReport(null);
            }
        } finally {
            if (request === this.reportRequest) {
                this.state.loading = false;
            }
        }
    }

    selectReport(id) {
        if (id === this.state.selectedId) {
            return;
        }
        this.state.selectedId = id;
        this.state.format = "a4";
        this.clearImages();
        this.loadPreview();
    }

    selectFormat(format) {
        if (this.state.format !== format) {
            this.state.format = format;
            this.loadPreview();
        }
    }

    revokeImages() {
        for (const { url } of this.images.values()) {
            URL.revokeObjectURL(url);
        }
        this.images.clear();
    }

    clearImages() {
        this.previewRequest++;
        this.revokeImages();
        this.state.previewLoading = false;
        this.state.previewError = "";
        this.state.previewUrl = "";
        this.state.shareUrl = "";
        this.state.shareFilename = "";
        this.state.nativeShare = false;
    }

    async loadPreview() {
        const request = ++this.previewRequest;
        this.state.previewLoading = false;
        this.state.previewError = "";
        this.state.previewUrl = "";
        const report = this.selected;
        if (report?.state !== "confirmed") {
            return;
        }
        const format = this.state.format;
        const cached = this.images.get(format);
        if (cached) {
            this.state.previewUrl = cached.url;
            return;
        }
        this.state.previewLoading = true;
        const method = format === "a4" ? "get_a4_share_image" : "get_thermal_preview_image";
        try {
            const payload = await this.orm.call(REPORT_MODEL, method, [[report.id]]);
            if (request !== this.previewRequest) {
                return;
            }
            const bytes = Uint8Array.from(atob(payload.image), (character) => character.charCodeAt(0));
            const file = new File([bytes], payload.filename, { type: "image/jpeg" });
            const url = URL.createObjectURL(file);
            this.images.set(format, { file, url });
            this.state.previewUrl = url;
            if (format === "a4") {
                this.state.shareUrl = url;
                this.state.shareFilename = file.name;
                this.state.nativeShare = Boolean(navigator.canShare?.({ files: [file] }));
            }
        } catch {
            if (request === this.previewRequest) {
                this.state.previewError = _t("The print preview could not be prepared.");
            }
        } finally {
            if (request === this.previewRequest) {
                this.state.previewLoading = false;
            }
        }
    }

    openSelected() {
        if (this.selected && !this.state.loading) {
            this.props.onOpen(this.selected.id);
        }
    }

    async print() {
        if (!this.canPrint) {
            return;
        }
        const reportId = this.selected.id;
        const method = this.state.format === "a4" ? "action_print_a4" : "action_print_thermal";
        this.state.printing = true;
        try {
            const result = await this.orm.call(REPORT_MODEL, method, [[reportId]]);
            await this.action.doAction(result);
        } finally {
            this.state.printing = false;
        }
    }

    async share() {
        const a4 = this.images.get("a4");
        if (!a4 || !this.state.nativeShare || this.state.loading) {
            return;
        }
        try {
            await navigator.share({ files: [a4.file], title: _t("End-of-day report") });
        } catch (error) {
            if (error.name !== "AbortError" && this.images.get("a4") === a4) {
                this.state.nativeShare = false;
                this.notification.add(_t("Could not open sharing. Download the image instead."), {
                    type: "warning",
                });
            }
        }
    }
}
