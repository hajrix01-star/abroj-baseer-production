/** @odoo-module **/
import { formatFloat } from "@web/views/fields/formatters";

export const AMOUNTS = ["rep_remaining", "till_remaining", "custody_difference", "cash_difference"];
export const GROUPS = [
    { key: "reconciliation", label: "المطابقة", colspan: 1 },
    { key: "custody", label: "العهدة", colspan: 4 },
    { key: "cash", label: "الكاش", colspan: 4 },
];
export const COLUMNS = [
    { key: "custody_amount", group: "custody", label: "عهدة الموظف", kind: "plain" },
    { key: "official_custody", group: "custody", label: "عهدة أودو", kind: "odoo_match" },
    { key: "purchases_amount", group: "custody", label: "الفواتير", kind: "plain" },
    { key: "official_remaining", group: "custody", label: "المتبقي", subtitle: "(عهدة أودو − الفواتير)", kind: "result" },
    { key: "cash_sales_amount", group: "cash", label: "النقد الداخل", kind: "plain" },
    { key: "cash_purchases_amount", group: "cash", label: "المدفوع من النقد", kind: "plain" },
    { key: "till_remaining", group: "cash", label: "الصافي المتبقي", subtitle: "(الداخل − المدفوع)", kind: "result" },
    { key: "official_cash", group: "cash", label: "النقد المطابق للسيستم", kind: "cash_match" },
];
export const ALL_AMOUNTS = [...new Set([...COLUMNS.map((col) => col.key), ...AMOUNTS])];
export function buildDomain(filters) {
    const domain = [];
    if (filters.from) domain.push(["date", ">=", filters.from]);
    if (filters.to) domain.push(["date", "<=", filters.to]);
    if (filters.representative) domain.push(["representative_partner_id", "=", parseInt(filters.representative, 10)]);
    return domain;
}
export function latestRecord(rows) {
    return rows.reduce((latest, row) => !latest || row.date > latest.date ||
        (row.date === latest.date && row.id > latest.id) ? row : latest, null);
}
export function formatRow(row) {
    const amounts = {};
    for (const field of ALL_AMOUNTS) {
        amounts[field] = { text: formatFloat(row[field], { digits: [16, 2] }), negative: row[field] < 0 };
    }
    const cents = (value) => Math.round((value || 0) * 100 + Number.EPSILON);
    const custodyDiff = cents(row.custody_amount) - cents(row.official_custody);
    const cashDiff = cents(row.cash_difference);
    const match = (diff) => ({ matched: diff === 0, diffText: formatFloat(diff / 100, { digits: [16, 2] }) });
    return { ...row, amounts, custodyMatch: match(custodyDiff), cashMatch: match(cashDiff) };
}

const { DateTime } = luxon;
const ARABIC_MONTHS = ["يناير", "فبراير", "مارس", "أبريل", "مايو", "يونيو", "يوليو", "أغسطس", "سبتمبر", "أكتوبر", "نوفمبر", "ديسمبر"];
export function monthBounds(year, month, timeZone) {
    if (typeof year === "string") {
        timeZone = month;
        const match = /^(\d{4})-(\d{2})$/.exec(year);
        [year, month] = match ? [Number(match[1]), Number(match[2])] : [NaN, NaN];
    }
    if (!Number.isFinite(year) || !Number.isFinite(month)) return { from: null, to: null };
    const date = DateTime.fromObject({ year, month, day: 1 }, { zone: timeZone || "local" });
    return { from: date.toISODate(), to: date.endOf("month").toISODate() };
}
export function arabicMonthLabel(year, month) {
    return `${ARABIC_MONTHS[month - 1]} ${year}`;
}
export function monthOptions({ now = new Date(), timeZone, earliestRecordDate, minMonths = 12 }) {
    const current = DateTime.fromJSDate(now, { zone: timeZone || "local" }).startOf("month");
    const earliest = earliestRecordDate && DateTime.fromISO(earliestRecordDate, { zone: timeZone || "local" }).startOf("month");
    const options = [];
    for (let date = current; options.length < minMonths || (earliest && earliest.isValid && date >= earliest); date = date.minus({ months: 1 })) {
        options.push({ value: `${date.year}-${String(date.month).padStart(2, "0")}`, label: arabicMonthLabel(date.year, date.month) });
    }
    options.push({ value: "", label: "كل الأشهر" });
    return options;
}
