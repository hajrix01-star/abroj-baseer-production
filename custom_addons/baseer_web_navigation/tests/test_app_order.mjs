import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
const source = await readFile(new URL('../static/src/app_order.js', import.meta.url), 'utf8');
const { APP_ORDER, orderApps } = await import(`data:text/javascript;base64,${Buffer.from(source).toString('base64')}`);
const requested = APP_ORDER.map((xmlid, id) => Object.freeze({ xmlid, id }));
const other = [{ xmlid: 'mail.menu_root_discuss' }, { xmlid: 'other.app' }];
const input = Object.freeze([other[0], ...requested.toReversed(), other[1]]);
assert.deepEqual(orderApps(input), [...requested, ...other]);
assert.equal(input[0], other[0]);
assert.deepEqual(orderApps([]), []);
// Missing / forbidden apps must not be synthesized, and unlisted apps stay stable.
assert.deepEqual(orderApps([other[0], requested[7], other[1], requested[1]]), [requested[1], requested[7], ...other]);
assert.deepEqual(orderApps(other), other);
assert.deepEqual(orderApps(orderApps(input)), orderApps(input));
assert.equal(new Set(APP_ORDER).size, APP_ORDER.length);
const invoicingIndex = APP_ORDER.indexOf('account.menu_finance');
assert.notEqual(invoicingIndex, -1);
assert.deepEqual(APP_ORDER.slice(invoicingIndex + 1, invoicingIndex + 4), [
    'baseer_end_of_day.menu_end_day_root',
    'hr.menu_hr_root',
    'om_hr_payroll.menu_hr_payroll_root',
]);
const inventoryIndex = APP_ORDER.indexOf('stock.menu_stock_root');
assert.notEqual(inventoryIndex, -1);
assert.deepEqual(APP_ORDER.slice(inventoryIndex + 1, inventoryIndex + 5), [
    'contacts.menu_contacts',
    'dms.main_menu_dms',
    'baseer_core.menu_google',
    'project.menu_main_pm',
]);
console.log('PASS: exact order, visibility subset, stable remainder, immutable input, empty, idempotent');
