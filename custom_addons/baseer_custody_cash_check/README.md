# Custody and cash reconciliation

This module saves a reconciliation of purchase representative custody and till cash. It does not post accounting entries or change POS or procurement records. Entered amounts must be zero or greater; a negative calculated balance or difference is a shortage.

## Screens and workflow

The Baseer menu and workspace tile open the saved list. Use **New reconciliation** in the list or the separate Baseer menu entry to open the entry dialog; select a row to edit it in the same dialog. Save closes the dialog and refreshes the list. Refresh official figures replaces the saved snapshot. PDF and Excel are available for a saved record; the list action exports selected records to Excel. The dialog adapts to phones and uses a decimal keyboard for the four monetary inputs.

## Fields and calculations

The date defaults to today in the user's timezone. Company is fixed to the active company at creation; it is read-only in the dialog and enforced by the server. The purchase representative and notes are optional. The user and reference are assigned automatically. Enter custody, purchases, cash sales, and one manual total for cash purchases from the till; it creates no accounting or POS entries. Representative remaining is custody minus purchases; till remaining is cash sales minus cash purchases. Differences are the calculated remaining amounts minus their respective official figures. The dialog also shows source notes, fetch time, and the number of POS sessions. A new dialog previews official figures immediately, and changing the representative or date refreshes the preview. Saving recomputes the snapshot on the server. Official figures are server-controlled snapshots and cannot be supplied directly through create or write.

## Access

Owner, accountant, cashier, POS cashier, and system administrator groups have access. Cashiers and POS cashiers can create, read, and edit their own records. Accountants and owners can manage records in their authorized companies. A company rule restricts all records to the user's active allowed companies. The official fetch checks the role and authorized company before using elevated access for the source data.

## Official sources and date semantics

Official custody is `baseer.procurement.representative.advance._baseer_representative_available_amount(company, representative)`, evaluated **at fetch time**, not historically on the reconciliation date. With no representative selected, it sums active purchase representatives belonging to the company or shared, excluding companies and child contacts, matching the procurement dashboard domain.

The custody date is the latest posted funding movement date for the selected representative, or among those active representatives when none is selected. It is empty when there is no funding. It is independent of the reconciliation date and included in the snapshot and exports.

Official cash is the sum of `pos.session.cash_register_balance_end - cash_register_balance_start` for sessions in the selected company with a cash-count payment method. Sessions are selected by `start_at` falling on the reconciliation date in the current user's timezone, including session cash-in and cash-out movements. A session spanning midnight belongs to its start day. These are theoretical POS movements, not a physical cash count or a historical till balance; purchases paid outside POS cash-out lines are not included. Multiple sessions are summed. Changing date or representative refreshes the snapshot, as does the explicit refresh button. The timestamp records when it was fetched. Timezone changes can change which sessions fall on a date.

## Exports and testing

The A4 portrait PDF contains entered figures, results, official comparison and source notes, optional notes, and signature spaces; negative figures are marked as shortages. Excel uses an RTL sheet, numeric monetary cells, date cells, monetary-only totals, red negative number formatting, and a shortage marker. Exports reflect stored values and do not refresh them automatically.

For local verification, create a throwaway database from the prepared base and run:

```sh
PGHOST=/tmp PGPORT=55433 PGUSER=odoo createdb -T cc_base cc_test_example
/workspace/custody-cash-env/odoo.sh -d cc_test_example -i baseer_custody_cash_check --test-enable --test-tags /baseer_custody_cash_check --stop-after-init --http-port=0
PGHOST=/tmp PGPORT=55433 PGUSER=odoo dropdb cc_test_example
```

Never install or test against the base template. For upgrade verification, install the module in another throwaway clone and upgrade it together with `baseer_basser_workspace` using `-u baseer_basser_workspace,baseer_custody_cash_check` and the same test options. Copy the base filestore into the clone's filestore when needed for existing attachments.


Dashboard KPIs show the values of the latest record in the filtered set, ordered by date descending then ID descending. The caption identifies its date, representative (or all representatives), and reference. The dashboard displays at most 500 records; PDF and Excel use the same displayed IDs.

The dashboard defaults to the current month in the user timezone. The month dropdown includes at least 12 consecutive months and extends back to the earliest visible record; **كل الأشهر** removes the date filter. PDF and Excel export the displayed records.

A new reconciliation selects the purchase representative automatically when exactly one active, eligible representative is available for its company.

The dashboard shows one row per reconciliation, grouped into reconciliation, custody and cash columns. The dashboard المتبقي is employee custody minus bills; its cash labels are نقد الموظف، الفواتير النقد، الصافي المتبقي، and المطابق للسيستم, المطابق للسيستم = official cash − employee cash; the stored `official_remaining` field remains unused in the UI. KPI calculations and PDF and Excel exports are unchanged.

The cash table includes POS theoretical cash and actual till count; the count is empty while a session is open.
