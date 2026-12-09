{
    'name': 'Baseer Accounting Dashboard Compatibility',
    'version': '19.0.1.0.3',
    'author': 'Baseer',
    'license': 'LGPL-3',
    'depends': ['baseer_account_dashboard_plus'],
    'data': ['views/dashboard.xml'],
    'assets': {'web.assets_backend': [
        'baseer_report_engine_dashboard/static/src/dashboard_redirect.js',
    ]},
    'installable': True,
}
