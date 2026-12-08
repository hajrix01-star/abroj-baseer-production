/** @odoo-module **/

import { Component, onWillStart, useState } from "@odoo/owl";
import "@baseer_pos_tobacco_report/js/report_registration";
import { BaseerTobaccoReport } from "@baseer_pos_tobacco_report/js/tobacco_report";
import { BaseerReportEngine } from "@baseer_report_engine/report_engine";
import { registry } from "@web/core/registry";
import { user } from "@web/core/user";

const ACCOUNT_GROUPS = [
    "account.group_account_readonly",
    "account.group_account_user",
    "account.group_account_manager",
];
const POS_GROUPS = ["point_of_sale.group_pos_user", "point_of_sale.group_pos_manager"];

export async function availableTobaccoViews(hasGroup) {
    const [accounting, pos, invoicing] = await Promise.all([
        Promise.all(ACCOUNT_GROUPS.map(hasGroup)),
        Promise.all(POS_GROUPS.map(hasGroup)),
        hasGroup("account.group_account_invoice"),
    ]);
    const canOpenAccounting = accounting.some(Boolean);
    return {
        accounting: canOpenAccounting,
        detailed: (canOpenAccounting || invoicing) && pos.some(Boolean),
    };
}

export class AccountingTobaccoRegister extends Component {
    static template = "baseer_report_engine_tobacco.AccountingTobaccoRegister";
    static components = { BaseerReportEngine, BaseerTobaccoReport };
    static props = ["*"];

    setup() {
        this.state = useState({ views: {}, detailed: false });
        onWillStart(async () => {
            const views = await availableTobaccoViews((group) => user.hasGroup(group));
            this.state.views = views;
            this.state.detailed = views.detailed;
        });
    }

    showDetailed() {
        this.state.detailed = true;
    }

    showAccounting() {
        this.state.detailed = false;
    }
}

registry.category("actions").add("baseer_accounting_tobacco_register", AccountingTobaccoRegister);
// Keep the standalone report available in the hub when this bridge is not installed.
registry.category("baseer_reports").remove("tobacco");
