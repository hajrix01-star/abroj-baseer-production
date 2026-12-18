import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { listView } from "@web/views/list/list_view";
import { ListController } from "@web/views/list/list_controller";
import { useEffect, useState } from "@odoo/owl";

export const KPI_CONFIG = {
    "account.move.line": [["count", "عدد الحركات"], ["debit", "إجمالي التغذية"], ["credit", "إجمالي الصرف"], ["balance", "الصافي"]],
    "abroj.project.budget.line": [["count", "عدد البنود"], ["budget", "الميزانية"], ["total_spent", "المصروف"], ["remaining_budget", "المتبقي"]],
    "abroj.contracting.voucher": [["count", "عدد السندات"], ["amount", "إجمالي المبلغ"]],
    "abroj.contracting.invoice": [["count", "عدد الفواتير"], ["amount", "إجمالي المبلغ"]],
    "abroj.contracting.cost": [["count", "عدد المصروفات"], ["amount", "إجمالي المبلغ"]],
    "abroj.contracting.subcontractor": [["count", "عدد المقاولين"], ["agreed_amount", "المتفق عليه"], ["paid", "المدفوع"], ["remaining", "المتبقي"]],
};
export const formatKpi = (value, isCount = false) => new Intl.NumberFormat("en-US", { minimumFractionDigits: isCount ? 0 : 2, maximumFractionDigits: isCount ? 0 : 2 }).format(value || 0);
export const makeKpiCards = (config, values, isBudget) => config.map(([field, label]) => {
    const key = isBudget ? field : field === "count" ? "__count" : `${field}:sum`;
    return { label, value: formatKpi(values[key], field === "count") };
});

const voucherView = registry.category("views").get("abroj_voucher_list");
class KpiListController extends voucherView.Controller {
    static template = "abroj_project_dashboard.KpiList";
    setup() {
        this.isVoucher = this.props.resModel === "abroj.contracting.voucher";
        if (this.isVoucher) {
            super.setup();
        } else {
            ListController.prototype.setup.call(this);
        }
        this.kpiOrm = useService("orm");
        this.kpi = useState({ cards: [] });
        this.kpiRequest = 0;
        useEffect(() => {
            const request = ++this.kpiRequest;
            const model = this.props.resModel;
            const config = KPI_CONFIG[model];
            const domain = this.model.root.domain || [];
            const context = this.model.root.context || {};
            this.kpi.cards = [];
            if (!config) return;
            const promise = model === "abroj.project.budget.line"
                ? this.kpiOrm.call(model, "abroj_kpi_summary", [domain], { context })
                : this.kpiOrm.formattedReadGroup(model, domain, [], ["__count", ...config.filter(([field]) => field !== "count").map(([field]) => `${field}:sum`)], { context });
            Promise.resolve(promise).then(result => {
                if (request !== this.kpiRequest) return;
                const values = Array.isArray(result) ? (result[0] || {}) : result;
                this.kpi.cards = makeKpiCards(config, values, model === "abroj.project.budget.line");
            }).catch(() => { if (request === this.kpiRequest) this.kpi.cards = []; });
        }, () => [JSON.stringify(this.model.root.domain), JSON.stringify(this.model.root.context)]);
    }
}
registry.category("views").add("abroj_kpi_list", { ...listView, Controller: KpiListController });
