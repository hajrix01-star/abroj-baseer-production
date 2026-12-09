{
    "name": "Baseer Profit and Loss Report",
    "summary": "Posted profit and loss inside Baseer Reports",
    "version": "19.0.1.4.7",
    "author": "Baseer",
    "license": "LGPL-3",
    "category": "Accounting/Reporting",
    "depends": ["account", "baseer_reports_menu"],
    "data": ["security/noorix_mapping_security.xml", "security/ir.model.access.csv",
             "views/noorix_mapping_views.xml", "views/report_menu.xml", "report/profit_loss_report.xml"],
    "assets": {
        "web.assets_backend": [
            "baseer_profit_loss_report/static/src/profit_loss.js",
            "baseer_profit_loss_report/static/src/profit_loss.xml",
            "baseer_profit_loss_report/static/src/profit_loss.scss",
            "baseer_profit_loss_report/static/src/period_filters.js",
            "baseer_profit_loss_report/static/src/period_filters.xml",
            "baseer_profit_loss_report/static/src/period_filters.scss",
        ],
        "web.assets_unit_tests": [
            "baseer_profit_loss_report/static/tests/profit_loss.test.js",
        ],
    },
    "application": False,
    "installable": True,
}
