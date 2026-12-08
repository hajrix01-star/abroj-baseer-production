{
    'name': 'Baseer Cash Report Preview',
    'summary': 'Native Odoo presentation of the existing cash movement report',
    'version': '19.0.1.0.2',
    'author': 'Baseer',
    'license': 'LGPL-3',
    'category': 'Accounting/Reporting',
    'depends': ['baseer_cash_engine', 'baseer_reports_menu'],
    'data': ['security/cash_report_groups.xml', 'views/cash_report_menu.xml'],
    'post_init_hook': 'post_init_hook',
    'assets': {
        'web.assets_backend': [
            'baseer_cash_report/static/src/cash_report.js',
            'baseer_cash_report/static/src/cash_report.xml',
            'baseer_cash_report/static/src/cash_report.scss',
        ],
        'web.assets_unit_tests': ['baseer_cash_report/static/tests/cash_report.test.js'],
    },
    'application': False,
    'installable': True,
}
