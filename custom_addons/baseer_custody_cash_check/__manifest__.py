{
    'name': 'Custody and cash reconciliation',
    'version': '19.0.2.1.0',
    'category': 'Baseer/Platform',
    'author': 'Baseer',
    'license': 'LGPL-3',
    'depends': [
        'point_of_sale',
        'baseer_access_roles',
        'baseer_procurement_requests',
        'baseer_basser_workspace',
        'baseer_report_layout',
    ],
    'external_dependencies': {'python': ['xlsxwriter']},
    'data': [
        'security/security.xml',
        'security/ir.model.access.csv',
        'data/sequence.xml',
        'views/check_views.xml',
        'data/workspace.xml',
        'report/report.xml',
    ],
    'assets': {
        'web.assets_backend': [
            'baseer_custody_cash_check/static/src/js/amount_field.js',
            'baseer_custody_cash_check/static/src/js/dashboard/ccc_helpers.js',
            'baseer_custody_cash_check/static/src/js/dashboard/ccc_dashboard.js',
            'baseer_custody_cash_check/static/src/js/dashboard/ccc_dashboard.xml',
            'baseer_custody_cash_check/static/src/js/dashboard/ccc_dashboard.scss',
            'baseer_custody_cash_check/static/src/xml/amount_field.xml',
            'baseer_custody_cash_check/static/src/scss/custody_cash_check.scss',
        ],
        'web.assets_unit_tests': [
            'baseer_custody_cash_check/static/tests/ccc_helpers.test.js',
        ],
    },
    'installable': True,
}
