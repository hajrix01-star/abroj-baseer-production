/** @odoo-module **/

import { Component, onWillStart, useState } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { user } from "@web/core/user";
import { useSetupAction } from "@web/search/action_hook";
import { ReportSelector } from "@baseer_reports_menu/report_selector";

const copy = {
    ar: {
        title: "تقارير بصير",
        choose: "اختر تقريرًا",
        loading: "جارٍ تحميل التقارير…",
        empty: "لا توجد تقارير بصير متاحة لصلاحياتك.",
        error: "تعذر فتح التقرير. تحقق من صلاحياتك ثم أعد المحاولة.",
    },
    en: {
        title: "Baseer Reports",
        choose: "Choose a report",
        loading: "Loading reports…",
        empty: "No Baseer reports are available for your access rights.",
        error: "Could not open the report. Check your access rights and try again.",
    },
};

export async function allowedReports(definitions, hasGroup) {
    const allowed = await Promise.all(definitions.map(async (definition) => {
        if (!definition.groups?.length || definition.kind !== "component" || !definition.component) {
            return null;
        }
        const matches = await Promise.all(definition.groups.map((group) => hasGroup(group)));
        if (!matches.some(Boolean)) { return null; }
        if (definition.requiredGroups?.length) {
            const required = await Promise.all(definition.requiredGroups.map((group) => hasGroup(group)));
            if (!required.some(Boolean)) { return null; }
        }
        return definition;
    }));
    return allowed.filter(Boolean).sort((left, right) => left.sequence - right.sequence);
}

export function initialReportKey(options) {
    return options.find((option) => option.key === "profit_loss")?.key || options[0]?.key || "";
}

export class BaseerReportsHub extends Component {
    static template = "baseer_reports_menu.Hub";
    static components = { ReportSelector };
    static props = ["*"];

    setup() {
        this.lang = user.lang?.startsWith("ar") ? "ar" : "en";
        this.options = [];
        this.state = useState({ ready: false, selectedKey: "", error: "" });
        useSetupAction({ getLocalState: () => ({ baseerReportsHubKey: this.state.selectedKey }) });
        onWillStart(async () => {
            try {
                const definitions = registry.category("baseer_reports").getAll();
                this.options = await allowedReports(definitions, (group) => user.hasGroup(group));
                if (this.options.length) {
                    const previousKey = this.props.state?.baseerReportsHubKey;
                    const previouslySelected = this.options.some((option) => option.key === previousKey);
                    this.selectReport(previouslySelected ? previousKey : initialReportKey(this.options));
                }
            } catch (error) {
                this.state.error = this.labels.error;
            } finally {
                this.state.ready = true;
            }
        });
    }

    get labels() { return copy[this.lang]; }
    get selectedReport() { return this.options.find((option) => option.key === this.state.selectedKey); }
    get selectedComponent() { return this.selectedReport?.component; }
    get reportProps() {
        const props = {
            embedded: true,
            reportOptions: this.options,
            selectedReportKey: this.state.selectedKey,
            reportSelectorLabel: this.labels.choose,
            onReportSelect: (key) => this.selectReport(key),
        };
        if (this.selectedReport?.useActionState) {
            props.reportState = this.props.state;
        }
        return props;
    }
    selectReport(key) {
        const option = this.options.find((item) => item.key === key);
        if (!option) { return; }
        this.state.selectedKey = key;
        this.state.error = "";
    }
}

registry.category("actions").add("baseer_reports_hub", BaseerReportsHub);
