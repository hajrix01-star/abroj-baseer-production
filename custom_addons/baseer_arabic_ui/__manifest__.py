{
    "name": "Baseer Arabic UI Terminology",
    "summary": "Arabic terminology and presentation overrides for Heritage reports",
    "author": "Baseer",
    "version": "19.0.1.1.0",
    "category": "Hidden",
    "license": "LGPL-3",
    "depends": ["account", "baseer_report_layout", "eh_account_base", "eh_account_dynamic_reports"],
    "data": ["report/heritage_arabic_pdf.xml"],
    "pre_init_hook": "pre_init_hook",
    "assets": {
        "web.assets_backend": [
            "baseer_arabic_ui/static/src/report_layout.xml",
            "baseer_arabic_ui/static/src/report_layout.scss",
        ],
    },
    "installable": True,
    "application": False,
}
