{
    "name": "Baseer End-of-Day Report",
    "summary": "Save, reconcile, and print the daily restaurant report",
    "version": "19.0.1.0.0",
    "category": "Point of Sale",
    "license": "LGPL-3",
    "author": "Baseer",
    "depends": ["baseer_pos_print_bridge", "hr", "web"],
    "data": [
        "security/security.xml",
        "security/ir.model.access.csv",
        "report/end_of_day_templates.xml",
        "report/end_of_day_actions.xml",
        "views/end_of_day_views.xml",
    ],
    "assets": {
        "web.assets_backend": [
            "baseer_end_of_day/static/src/share_a4.js",
            "baseer_end_of_day/static/src/share_a4.xml",
        ],
    },
    "installable": True,
    "application": True,
}
