# POS invoiced-order query budget

A paid `to_invoice` POS save creates and posts an invoice, creates and reconciles payment moves, and renders and sends the invoice PDF. The QA profile measured 618 queries for one line, including approximately 125 for native PDF rendering and sending. Counts depend on installed modules, cache state, and the values written.

The payroll account-move write guard now performs its legacy-loan lookup only when `ref` or a protected financial field is present. A write with neither previously performed one existence query if it had lines; it now performs zero. A write containing both `ref` and a protected field previously performed two such queries when the first found no protected loan; it now performs one. Other guarded writes still perform the same lookup. The exact number saved per paid invoice is not established by the supplied profile, which does not identify the values of each write. Measure it with the same production-like module set before claiming an order-level saving. No other candidate hook was changed: purchase ownership is already batched per invocation, and the remaining guards and locking paths could not be safely eliminated based on this profile.

The payroll regression test checks the lookup budget and protected legacy entries. The POS test sets provisional ceilings of 900 queries for either paid invoice save and 40 queries per extra line between the one- and five-line cases. These are integration ceilings, not a measured production baseline; validate them in CI and tighten them using observed results.

Native invoice creation and posting, `_generate_and_send()` PDF generation, and ZATCA signing remain unchanged. Deferring PDF generation is a possible follow-up that requires a product decision.

