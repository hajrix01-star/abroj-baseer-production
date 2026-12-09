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
      },
      data: null,
      detail: null,
      loading: false,
      period: "30",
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
  company(id) {
    if (id) this.state.params.company_ids = [id];
    else delete this.state.params.company_ids;
    this.load();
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
  async detail(row) {
    this.state.detail = await this.orm.call(MODEL, "detail", [
      row.company_id,
      row.product_id,
      this.state.params,
    ]);
    requestAnimationFrame(() => document.querySelector(".pm_modal")?.focus());
  }
  async notify() {
    const d = this.state.detail;
    const result = await this.orm.call(MODEL, "notify_manager", [
      d.company_id,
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
      q.set("company_id", this.state.detail.company_id);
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
  get alerts() {
    return this.state.data?.alerts || [];
  }
}
registry.category("actions").add("baseer_purchase_price_monitor", PriceMonitor);
