{
    'name': 'Baseer Product Multi Barcode',
    'summary': 'Multiple barcodes per product across Odoo and POS using native product.uom',
    'version': '19.0.1.0.4',
    'category': 'Baseer/Inventory',
    'author': 'Baseer',
    'license': 'LGPL-3',
    'depends': ['product', 'point_of_sale', 'sale'],
    'data': ['views/product_views.xml'],
    'assets': {'point_of_sale._assets_pos': [
        'baseer_product_multi_barcode/static/src/pos/product_product_patch.js',
        'baseer_product_multi_barcode/static/src/pos/product_screen_patch.js',
        'baseer_product_multi_barcode/static/src/pos/pos_order_line_patch.js',
    ]},
    'installable': True,
    'application': False,
}
