{
    'name': 'Baseer Sales and Payments Summary',
    'summary': 'Recorded sales and proven cash payments with explicit source coverage',
    'version': '19.0.1.1.6',
    'author': 'Baseer',
    'license': 'LGPL-3',
    'category': 'Accounting/Reporting',
    'depends': ['baseer_reports_menu', 'baseer_profit_loss_report', 'baseer_pos_summary',
                'baseer_purchase_batch'],
    'data': ['views/report_menu.xml', 'report/operations_report.xml', 'report/owner_report.xml'],
    'assets': {
        'web.assets_backend': [
            'baseer_operations_report/static/src/operations.js',
            'baseer_operations_report/static/src/operations.xml',
            'baseer_operations_report/static/src/operations.scss',
        ],
        'web.assets_unit_tests': [
            'baseer_operations_report/static/tests/operations.test.js',
        ],
    },
    'application': False,
    'installable': True,
}
