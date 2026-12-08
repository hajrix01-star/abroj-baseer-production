/** @odoo-module **/

import { Component, onWillStart, useState } from "@odoo/owl";
import { BaseerTobaccoReport } from "@baseer_pos_tobacco_report/js/tobacco_report";
import { BaseerReportEngine } from "@baseer_report_engine/report_engine";
import { registry } from "@web/core/registry";
import { user } from "@web/core/user";

const ACCOUNT_GROUPS = [
    "account.group_account_readonly",
    "account.group_account_invoice",
    "account.group_account_user",
    "account.group_account_manager",
];
const POS_GROUPS = ["point_of_sale.group_pos_user", "point_of_sale.group_pos_manager"];

export async function canOpenDetailedTobaccoRegister(hasGroup) {
    const [accounting, pos] = await Promise.all([
        Promise.all(ACCOUNT_GROUPS.map(hasGroup)),
        Promise.all(POS_GROUPS.map(hasGroup)),
    ]);
    return accounting.some(Boolean) && pos.some(Boolean);
}

export class AccountingTobaccoRegister extends Component {
    static template = "baseer_report_engine_tobacco.AccountingTobaccoRegister";
    static components = { BaseerReportEngine, BaseerTobaccoReport };
    static props = ["*"];

    setup() {
        this.state = useState({ canOpenDetails: false, detailed: false });
        onWillStart(async () => {
            const allowed = await canOpenDetailedTobaccoRegister((group) => user.hasGroup(group));
            this.state.canOpenDetails = allowed;
            this.state.detailed = allowed;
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
