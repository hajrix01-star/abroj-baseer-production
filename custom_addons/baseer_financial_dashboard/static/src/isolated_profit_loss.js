/** @odoo-module **/

import { BaseerProfitLossReport } from "@baseer_profit_loss_report/profit_loss";

const ZERO = Object.freeze({ amount: "0.00", negative: false });
const copy = {
    ar: {
        title: "الأداء المالي — الربح والخسارة", financialPerformance: "المالية", keyIndicators: "المؤشرات المالية الرئيسية", company: "الشركة", journals: "الدفاتر", allJournals: "جميع الدفاتر", selectedJournals: "الدفاتر المختارة",
        loading: "جارٍ تحميل التقرير…", accountsLoading: "جارٍ تحميل الحسابات…",
        error: "تعذر عرض التقرير. تحقق من الفترة والصلاحيات ثم أعد المحاولة.", account: "الحساب", balance: "الرصيد",
        income: "الإيرادات", income_other: "إيرادات أخرى", expense_direct_cost: "تكلفة المواد", expense: "المصروفات", expense_other: "مصروفات أخرى", expense_depreciation: "الاستهلاك",
        gross: "إجمالي الربح", totalIncome: "إجمالي الإيرادات", totalExpense: "إجمالي المصروفات", operating: "صافي الربح التشغيلي", otherNet: "صافي الإيرادات الأخرى", net: "صافي الربح",
        source: "عرض قيود اليومية", previous: "السابق", next: "التالي", page: "صفحة", noAccounts: "لا توجد حسابات في هذا القسم.", debit: "مدين", credit: "دائن",
        taxInclusiveNote: "الأرقام شاملة الضريبة", shareOfRevenue: "% من الإيرادات", ofRevenue: "من الإيرادات",
        recognitionBasis: "الأساس", basisPayment: "تاريخ الدفع الفعلي", basisAccrual: "الأساس المحاسبي",
        reconciliationWarningPrefix: "تنبيه: مجموع التقرير لا يطابق مجموع قيود الفترة — الفرق", reconciliationWarningFallback: "تنبيه: مجموع التقرير لا يطابق مجموع قيود الفترة",

        period: "الفترة", comparison: "المقارنة", month: "شهر", quarter: "ربع سنة", fiscalYear: "سنة مالية", customDates: "تواريخ مخصصة", noComparison: "دون مقارنة", previousPeriods: "الفترة السابقة", samePeriodLastYear: "الفترة نفسها العام الماضي", periods: "فترات", periodOrder: "ترتيب الفترات", descending: "تنازلي", ascending: "تصاعدي", from: "من", to: "إلى", current: "الحالية",
        waterfallTitle: "جسر الربحية", waterfallCaption: "من الإيرادات إلى صافي الربح", waterfallAccessible: "تسلسل صافي الربح: الإيرادات، تكلفة المواد، المصروفات التشغيلية، صافي الإيرادات الأخرى، ثم صافي الربح.", deliveryAppsTitle: "تحليل تطبيقات التوصيل", deliveryAppsCaption: "المبيعات والمحصل والرسوم والرصيد لكل تطبيق خلال الفترة", deliveryApp: "التطبيق", deliverySales: "المبيعات", deliveryShare: "الحصة من المبيعات", deliveryReceived: "المحصل", deliveryFees: "الرسوم", deliveryOutstanding: "المتبقي", deliveryAppsEmpty: "لا توجد تطبيقات توصيل يمكن ربطها في هذه الشركة.", statementTitle: "قائمة الربح والخسارة", statementCaption: "تفصيل موثّق قابل للوصول إلى القيود", revenueAccountsTitle: "أعلى حسابات الإيراد", revenueAccountsCaption: "أكبر خمسة حسابات ضمن الفترة", financialNotesTitle: "ملاحظات مالية", financialNotesCaption: "نطاق البيانات والتحقق", postedShort: "قيود مُرحّلة", vsComparison: "مقارنة", noComparisonData: "لا توجد مقارنة", noRevenueAccounts: "لا توجد حسابات إيراد ضمن الفترة", unavailable: "غير متاح",
        cost_of_sales: "تكلفة المواد", gross_profit: "إجمالي الربح", gross_margin: "هامش الربح الإجمالي", net_other_income: "صافي الإيرادات الأخرى", net_income: "صافي الربح", posted_only: "الأرقام من القيود المُرحّلة فقط.", partial_journals: "النتائج مقصورة على الدفاتر المختارة.", comparison_available: "المقارنة مبنية على فترة واحدة محددة.", comparison_unavailable: "اختر مقارنة لإظهار اتجاه الفترة.", gross_margin_unavailable: "هامش الربح غير متاح عندما لا يكون صافي الإيراد موجبًا.", revenue_share_unavailable: "حصة حسابات الإيراد غير متاحة عندما لا يكون إجمالي الإيراد موجبًا.",
    },
    en: {
        title: "Financial Performance — Profit and Loss", financialPerformance: "Finance", keyIndicators: "Key financial indicators", company: "Company", journals: "Journals", allJournals: "All journals", selectedJournals: "Selected journals only",
        loading: "Loading report…", accountsLoading: "Loading accounts…",
        error: "Could not load the report. Check the period and your access rights, then retry.", account: "Account", balance: "Balance",
        income: "Income", income_other: "Other income", expense_direct_cost: "Cost of sales", expense: "Expenses", expense_other: "Other expenses", expense_depreciation: "Depreciation",
        gross: "Gross profit", totalIncome: "Total income", totalExpense: "Total expense", operating: "Net operating income", otherNet: "Net other income", net: "Net income",
        source: "View journal items", previous: "Previous", next: "Next", page: "Page", noAccounts: "No accounts in this section.", debit: "Debit", credit: "Credit",
        taxInclusiveNote: "Figures include VAT", shareOfRevenue: "% of revenue", ofRevenue: "of revenue",
        recognitionBasis: "Basis", basisPayment: "Payment date", basisAccrual: "Accrual",
        reconciliationWarningPrefix: "Warning: report total does not match period ledger entries — difference", reconciliationWarningFallback: "Warning: report total does not match period ledger entries",

        period: "Period", comparison: "Comparison", month: "Month", quarter: "Quarter", fiscalYear: "Fiscal year", customDates: "Custom dates", noComparison: "No comparison", previousPeriods: "Previous period", samePeriodLastYear: "Same period last year", periods: "Periods", periodOrder: "Period order", descending: "Descending", ascending: "Ascending", from: "From", to: "To", current: "Current",
        waterfallTitle: "Profit bridge", waterfallCaption: "From revenue to net income", waterfallAccessible: "Net income sequence: revenue, cost of sales, operating expenses, net other income, then net income.", deliveryAppsTitle: "Delivery apps", deliveryAppsCaption: "Sales, receipts, fees and outstanding for each app in the period", deliveryApp: "App", deliverySales: "Sales", deliveryShare: "Share of sales", deliveryReceived: "Received", deliveryFees: "Fees", deliveryOutstanding: "Outstanding", deliveryAppsEmpty: "No delivery apps could be mapped for this company.", statementTitle: "Profit and loss statement", statementCaption: "Auditable detail with journal access", revenueAccountsTitle: "Top revenue accounts", revenueAccountsCaption: "Five largest accounts in the period", financialNotesTitle: "Financial notes", financialNotesCaption: "Data scope and verification", postedShort: "Posted entries", vsComparison: "vs comparison", noComparisonData: "No comparison", noRevenueAccounts: "No revenue accounts in this period", unavailable: "Unavailable",
        cost_of_sales: "Cost of sales", gross_profit: "Gross profit", gross_margin: "Gross margin", net_other_income: "Net other income", net_income: "Net income", posted_only: "Amounts come from posted entries only.", partial_journals: "Results are limited to the selected journals.", comparison_available: "Comparison is based on one selected period.", comparison_unavailable: "Choose a comparison to show the period trend.", gross_margin_unavailable: "Gross margin is unavailable when net revenue is not positive.", revenue_share_unavailable: "Revenue-account share is unavailable when total revenue is not positive.",
    },
};

const COMPARISON_KINDS = ["none", "previous_period", "same_period_last_year", "custom"];

export class IsolatedFinancialProfitLoss extends BaseerProfitLossReport {
    static template = "baseer_financial_dashboard.ProfitLoss";

    get labels() { return copy[this.lang]; }
    get dashboard() { return this.state.report?.dashboard || { cards: [], waterfall: [], expense_breakdown: [], cost_of_sales_breakdown: [], delivery_apps: { apps: [], totals: null, flags: [] }, revenue_accounts: [], notes: [] }; }
    get deliveryApps() { return this.dashboard.delivery_apps || { apps: [], totals: null, flags: [] }; }
    dashboardLabel(key) { return this.labels[key] || key; }
    dashboardValue(card) { return card?.value?.available === false ? this.labels.unavailable : (card?.value?.display || card?.value?.amount || ZERO.amount); }
    dashboardIcon(key) { return ({ income: "fa-line-chart", cost_of_sales: "fa-cubes", gross_profit: "fa-pie-chart", gross_margin: "fa-percent", expense: "fa-credit-card", net_income: "fa-trophy" })[key] || "fa-bar-chart"; }
    async setComparisonKind(kind) {
        if (!COMPARISON_KINDS.includes(kind) || this.state.filters.comparison.kind === kind) { return; }
        this.state.filters.comparison.kind = kind;
        this.state.filters.comparison.count = 1;
        if (kind === "custom") {
            this.state.filters.comparison.date_from = this.primaryPeriod?.date_from || this.state.filters.comparison.date_from;
            this.state.filters.comparison.date_to = this.primaryPeriod?.date_to || this.state.filters.comparison.date_to;
            return;
        }
        await this.apply();
    }
    async apply(direction = 0) {
        const filters = this.cloneFilters(direction);
        this.invalidate({ keepReport: true });
        const token = this.requestToken;
        const generation = this.companyGeneration;
        const companyId = this.activeCompanyId;
        this.state.loading = true;
        try {
            const response = await this.orm.call("baseer.financial.dashboard.report", "get_dashboard_report", [filters]);
            if (token === this.requestToken && generation === this.companyGeneration && companyId === this.activeCompanyId) {
                const report = this.legacyReport(response);
                this.resetReportExpansion();
                this.state.report = report;
                if (report.period_controls?.anchor_date) { this.state.filters.period.anchor_date = report.period_controls.anchor_date; }
                this.state.filters.period.direction = 0;
                this.appliedFilters = {
                    ...filters,
                    period: { ...filters.period, direction: 0,
                        anchor_date: report.period_controls?.anchor_date || filters.period.anchor_date },
                    comparison: { ...filters.comparison }, journal_ids: [...filters.journal_ids],
                };
            }
        } catch (error) {
            if (token === this.requestToken && generation === this.companyGeneration) {
                this.state.report = null;
                this.state.error = error?.data?.message || this.labels.error;
            }
        } finally {
            if (token === this.requestToken && generation === this.companyGeneration) { this.state.loading = false; }
        }
    }
}
