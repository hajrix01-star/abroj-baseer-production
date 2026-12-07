{
    "name": "Baseer Report Layout",
    "summary": "Shared Arabic PDF fonts and Latin-digit date fields",
    "version": "19.0.1.2.0",
    "author": "Baseer",
    "license": "LGPL-3",
    "depends": ["web"],
    "data": ["report/arabic_pdf_font.xml"],
    "assets": {
        "web.assets_backend": [
            "baseer_report_layout/static/src/js/latin_date_field.js",
        ],
    },
    "installable": True,
    "application": False,
}
