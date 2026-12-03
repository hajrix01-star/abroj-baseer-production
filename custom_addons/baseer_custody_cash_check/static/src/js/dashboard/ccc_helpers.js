/** @odoo-module **/
import { formatFloat } from "@web/views/fields/formatters";

export const AMOUNTS = ["rep_remaining", "till_remaining", "custody_difference", "cash_difference"];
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
    for (const field of AMOUNTS) {
        amounts[field] = { text: formatFloat(row[field], { digits: [16, 2] }), negative: row[field] < 0 };
    }
    return { ...row, amounts };
}
