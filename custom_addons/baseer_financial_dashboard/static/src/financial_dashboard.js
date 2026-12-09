/** @odoo-module **/

import { Component } from "@odoo/owl";
import { user } from "@web/core/user";
import { IsolatedFinancialProfitLoss } from "./isolated_profit_loss";

export class BaseerFinancialDashboard extends Component {
    static template = "baseer_financial_dashboard.Dashboard";
    static components = { IsolatedFinancialProfitLoss };
    static props = { dashboardId: Number };

    setup() {
        this.lang = user.lang?.startsWith("ar") ? "ar" : "en";
    }
}
