# Baseer report layout

Shared Arabic PDF fonts and Western-digit date fields for Odoo 19. The add-on
depends on `web`. Payroll, purchase batches, and other Baseer documents keep using
`baseer_report_layout.arabic_pdf_font_styles` and the original local font URLs.
The bundled IBM Plex Sans Arabic fonts are under SIL OFL 1.1. See
`static/fonts/SOURCE.md` and `static/fonts/LICENSE.txt`.

## Heritage compatibility

`baseer_arabic_ui` owns the Heritage screen and PDF overrides as of version
19.0.1.1.0. The overrides and their scope stay the same. The compatibility add-on
depends on this layout and Heritage. Cash Movement by Category declares both
dependencies and still uses the existing Heritage report handler.

Upgrade `baseer_report_layout,baseer_arabic_ui,baseer_cash_categories` in one
Odoo update. On install or upgrade of `baseer_arabic_ui`, its hook transfers the
two inherited view external IDs and keeps their database IDs. The shared font
template keeps its external ID and owner. If an older installation uses the
Heritage overrides without the Arabic UI add-on or Cash Movement by Category,
include `-i baseer_arabic_ui` in the same update to keep those overrides.

For rollback after the ownership transfer, restore the pre-upgrade code and
database together.
