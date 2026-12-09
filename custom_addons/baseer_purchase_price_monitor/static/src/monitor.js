/** @odoo-module **/
import {
  Component,
  onWillStart,
  onMounted,
  onWillUnmount,
  useState,
} from "@odoo/owl";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";

const MODEL = "baseer.purchase.price.monitor";
const iso = (d) =>
  `${d.getFullYear()}-${`${d.getMonth() + 1}`.padStart(2, "0")}-${`${d.getDate()}`.padStart(2, "0")}`;
export class PriceMonitor extends Component {
  static template = "baseer_purchase_price_monitor.Monitor";
  static props = ["*"];
  setup() {
    this.orm = useService("orm");
    this.action = useService("action");
    this.notification = useService("notification");
    const today = new Date();
    const start = new Date(today);
    start.setDate(start.getDate() - 29);
    this.state = useState({
      params: {
        date_from: iso(start),
        date_to: iso(today),
        threshold_pct: 5,
        lookback_days: 90,
        search: "",
        category_id: false,
      },
      data: null,
      detail: null,
      loading: false,
      period: "30",
      alertsCollapsed: this.readPreference("collapsed", true),
      hiddenAlerts: this.readPreference("hidden", []),
    });
    this.sequence = 0;
    onWillStart(() => this.load());
    onMounted(() => {
      this.keyHandler = (event) => {
        if (event.key === "Escape") this.state.detail = null;
      };
      window.addEventListener("keydown", this.keyHandler);
      this.timer = setInterval(() => {
        if (!document.hidden) this.load();
      }, 60000);
    });
    onWillUnmount(() => {
      clearInterval(this.timer);
      clearTimeout(this.searchTimer);
      window.removeEventListener("keydown", this.keyHandler);
      this.sequence++;
    });
  }
  async load() {
    const seq = ++this.sequence;
    this.state.loading = true;
    try {
      const result = await this.orm.call(MODEL, "dashboard", [
        this.state.params,
      ]);
      if (seq === this.sequence) this.state.data = result;
    } catch (error) {
      this.notification.add("تعذر تحميل مراقبة الأسعار", { type: "danger" });
    } finally {
      if (seq === this.sequence) this.state.loading = false;
    }
  }
  preset(event) {
    const end = new Date();
    const start = new Date(end);
    const value = event.target.value;
    this.state.period = value;
    if (value === "month") start.setDate(1);
    else if (value !== "custom")
      start.setDate(start.getDate() - (parseInt(value, 10) - 1));
    else return;
    this.state.params.date_from = iso(start);
    this.state.params.date_to = iso(end);
    this.load();
  }
  threshold(event) {
    this.state.params.threshold_pct = parseInt(event.target.value, 10);
    this.load();
  }
  search(event) {
    const value = event.target.value.slice(0, 100);
    clearTimeout(this.searchTimer);
    this.searchTimer = setTimeout(() => { this.state.params.search = value.trim(); this.load(); }, 300);
  }
  category(event) {
    this.state.params.category_id = event.target.value ? parseInt(event.target.value, 10) : false;
    this.load();
  }
  clearFilters() {
    clearTimeout(this.searchTimer);
    this.state.params.search = "";
    this.state.params.category_id = false;
    this.load();
  }
  get categoryName() {
    return this.state.data?.categories.find((c) => c.id === this.state.params.category_id)?.name || "";
  }
  openBill(id) {
    this.state.detail = null;
    this.action.doAction({type: "ir.actions.act_window", res_model: "account.move", res_id: id, views: [[false, "form"]], target: "current"});
  }
  async detail(row) {
    this.state.detail = await this.orm.call(MODEL, "detail", [
      row.product_id,
      { ...this.state.params, search: "", category_id: false },
    ]);
    requestAnimationFrame(() => document.querySelector(".pm_modal")?.focus());
  }
  async notify() {
    const d = this.state.detail;
    const result = await this.orm.call(MODEL, "notify_manager", [
      d.product_id,
      this.state.params,
    ]);
    this.notification.add(
      result === "already" ? "التنبيه موجود مسبقاً" : "تم إنشاء التنبيه الداخلي",
      { type: "success" },
    );
  }
  export(item = false) {
    const q = new URLSearchParams({
      params: JSON.stringify(this.state.params),
    });
    if (item) {
      q.set("product_id", this.state.detail.product_id);
    }
    window.location.href = `/baseer_purchase_price_monitor/export?${q}`;
  }
  fmt(value) {
    return value === null || value === undefined
      ? "—"
      : value.toLocaleString("en-US", {
          minimumFractionDigits: 2,
          maximumFractionDigits: 2,
        });
  }
  pct(value) {
    return value === null || value === undefined
      ? "—"
      : `${value > 0 ? "▲ " : value < 0 ? "▼ " : ""}${this.fmt(value)}٪`;
  }
  points(values, width = 90, height = 26, reference = null) {
    const valid = values.filter((v) => v !== null);
    if (reference !== null) valid.push(reference);
    if (!valid.length) return "";
    const min = Math.min(...valid);
    const max = Math.max(...valid);
    return values
      .map((v, i) =>
        v === null
          ? null
          : `${(i * width) / 5},${height - 3 - ((v - min) / (max - min || 1)) * (height - 6)}`,
      )
      .filter((v) => v !== null)
      .join(" ");
  }
  get months() {
    const end = new Date(`${this.state.params.date_to}T12:00:00`);
    return Array.from({ length: 6 }, (_, i) => {
      const d = new Date(end.getFullYear(), end.getMonth() - 5 + i, 1);
      return d.toLocaleDateString("ar", { month: "short" });
    });
  }
  bar(value) {
    const max = Math.max(
      ...(this.state.data?.vendors || []).map((v) => Math.abs(v.change)),
      1,
    );
    return `width: ${(Math.abs(value) / max) * 100}%`;
  }
  lastPoint(values, reference) {
    const v = values[5];
    return v === null ? null : this.chartY(values, v, reference);
  }
  chartY(values, value, reference = null) {
    const valid = values.filter((v) => v !== null);
    if (reference !== null) valid.push(reference);
    if (value === null || !valid.length) return 13;
    const min = Math.min(...valid, value);
    const max = Math.max(...valid, value);
    return 23 - ((value - min) / (max - min || 1)) * 20;
  }
  get chart() {
    const detail = this.state.detail;
    if (!detail) return { points: [], grid: [], line: "", bestY: null };
    const values = detail.monthly.filter((value) => value !== null);
    if (detail.best_price !== null) values.push(detail.best_price);
    if (!values.length) return { points: [], grid: [], line: "", bestY: null };
    const min = Math.min(...values);
    const max = Math.max(...values);
    const span = max - min || 1;
    const y = (value) => 150 - ((value - min) / span) * 120;
    const points = detail.monthly
      .map((value, index) =>
        value === null
          ? null
          : {
              x: 50 + index * 82,
              y: y(value),
              value: this.fmt(value),
              index,
            },
      )
      .filter((point) => point !== null);
    const grid = [0, 1, 2, 3].map((index) => ({
      y: 150 - index * 40,
      label: this.fmt(min + (span * index) / 3),
    }));
    return {
      points,
      grid,
      line: points.map((point) => `${point.x},${point.y}`).join(" "),
      bestY: detail.best_price === null ? null : y(detail.best_price),
      lastIndex: points.length ? points[points.length - 1].index : -1,
    };
  }
  readPreference(name, fallback) {
    try {
      const value = JSON.parse(localStorage.getItem(`baseer_pm_${name}`));
      return name === "hidden" ? (Array.isArray(value) ? value : fallback) : (typeof value === "boolean" ? value : fallback);
    } catch { return fallback; }
  }
  savePreference(name, value) {
    try { localStorage.setItem(`baseer_pm_${name}`, JSON.stringify(value)); } catch { /* Storage may be unavailable. */ }
  }
  alertKey(alert) { return JSON.stringify([alert.type, alert.product_id, alert.company_id, alert.title]); }
  get alerts() { return (this.state.data?.alerts || []).filter((a) => !this.state.hiddenAlerts.includes(this.alertKey(a))); }
  get hiddenAlertCount() { return (this.state.data?.alerts || []).filter((a) => this.state.hiddenAlerts.includes(this.alertKey(a))).length; }
  toggleAlerts() {
    this.state.alertsCollapsed = !this.state.alertsCollapsed;
    this.savePreference("collapsed", this.state.alertsCollapsed);
  }
  hideAlert(alert) {
    this.state.hiddenAlerts = [...new Set([...this.state.hiddenAlerts, this.alertKey(alert)])];
    this.savePreference("hidden", this.state.hiddenAlerts);
  }
  hideAllAlerts() {
    this.state.hiddenAlerts = [...new Set([...this.state.hiddenAlerts, ...this.alerts.map((a) => this.alertKey(a))])];
    this.savePreference("hidden", this.state.hiddenAlerts);
  }
  restoreAlerts() {
    const current = new Set((this.state.data?.alerts || []).map((a) => this.alertKey(a)));
    this.state.hiddenAlerts = this.state.hiddenAlerts.filter((key) => !current.has(key));
    this.savePreference("hidden", this.state.hiddenAlerts);
  }
}
registry.category("actions").add("baseer_purchase_price_monitor", PriceMonitor);
