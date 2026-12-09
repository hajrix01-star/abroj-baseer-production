{
    'name': 'Baseer Purchase Price Monitor',
    'summary': 'Monitor vendor purchase prices and savings opportunities',
    'version': '19.0.1.2.0',
    'category': 'Inventory/Purchase',
    'author': 'Baseer',
    'license': 'LGPL-3',
    'depends': ['purchase', 'account', 'mail', 'baseer_access_roles'],
    'external_dependencies': {'python': ['xlsxwriter']},
    'data': ['views/action.xml'],
    'assets': {
        'web.assets_backend': [
            'baseer_purchase_price_monitor/static/src/monitor.js',
            'baseer_purchase_price_monitor/static/src/monitor.xml',
            'baseer_purchase_price_monitor/static/src/monitor.scss',
        ],
    },
    'installable': True,
}
