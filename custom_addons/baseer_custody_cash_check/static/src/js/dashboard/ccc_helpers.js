/** @odoo-module **/
import { formatFloat } from "@web/views/fields/formatters";

export const AMOUNTS = ["rep_remaining", "till_remaining", "custody_difference", "cash_difference"];
export const COLUMNS = [
    { key: "custody_amount", label: "قيمة العهدة", badge: false },
    { key: "official_custody", label: "عهدة النظام", badge: false },
    { key: "purchases_amount", label: "قيمة المشتريات / فواتير العهدة", badge: false },
    { key: "rep_remaining", label: "الباقي مع المندوب", badge: true },
    { key: "cash_sales_amount", label: "قيمة البيع النقدي", badge: false },
    { key: "cash_purchases_amount", label: "قيمة الشراء النقدي", badge: false },
    { key: "till_remaining", label: "الكاش في الصندوق", badge: true },
    { key: "official_cash", label: "كاش النظام", badge: false },
    { key: "custody_difference", label: "فرق العهدة", badge: true },
    { key: "cash_difference", label: "فرق الصندوق", badge: true },
];
export const ALL_AMOUNTS = COLUMNS.map((col) => col.key);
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
    return { ...row, amounts };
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
