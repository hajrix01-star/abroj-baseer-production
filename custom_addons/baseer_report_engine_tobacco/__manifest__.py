{
    'name': 'Baseer Tobacco Service Fee Report',
    'version': '19.0.1.0.6',
    'author': 'Baseer',
    'license': 'LGPL-3',
    'depends': ['baseer_report_engine', 'point_of_sale', 'baseer_pos_tobacco_report'],
    'data': ['data/report.xml', 'views/menu.xml', 'report/tobacco_pdf.xml'],
    'assets': {'web.assets_backend': [
        'baseer_report_engine_tobacco/static/src/tobacco.js',
        'baseer_report_engine_tobacco/static/src/accounting_tobacco_register.js',
        'baseer_report_engine_tobacco/static/src/tobacco.xml',
        'baseer_report_engine_tobacco/static/src/tobacco.scss',
    ], 'web.assets_unit_tests': [
        'baseer_report_engine_tobacco/static/tests/accounting_tobacco_register.test.js',
    ]},
    'auto_install': False,
    'installable': True,
}
