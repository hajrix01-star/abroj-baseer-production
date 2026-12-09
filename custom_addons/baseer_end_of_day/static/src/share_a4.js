/** @odoo-module **/

import { Component, onWillStart, onWillUnmount } from "@odoo/owl";
import { _t } from "@web/core/l10n/translation";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";

export class EndDayShareA4 extends Component {
    static template = "baseer_end_of_day.ShareA4";
    static props = ["action", "*"];

    setup() {
        this.orm = useService("orm");
        this.notification = useService("notification");
        onWillStart(async () => {
            const payload = await this.orm.call("baseer.end.day.report", "get_a4_share_image", [
                [this.props.action.params.report_id],
            ]);
            const bytes = Uint8Array.from(atob(payload.image), (character) => character.charCodeAt(0));
            this.file = new File([bytes], payload.filename, { type: "image/jpeg" });
            this.imageUrl = URL.createObjectURL(this.file);
            this.canShare = Boolean(navigator.canShare?.({ files: [this.file] }));
        });
        onWillUnmount(() => {
            if (this.imageUrl) {
                URL.revokeObjectURL(this.imageUrl);
            }
        });
    }

    async share() {
        try {
            await navigator.share({ files: [this.file], title: _t("End-of-day report") });
        } catch (error) {
            if (error.name !== "AbortError") {
                this.notification.add(_t("Could not open sharing. Download the image instead."), { type: "warning" });
            }
        }
    }
}

registry.category("actions").add("baseer_end_of_day.share_a4", EndDayShareA4);
