import logging

from odoo import SUPERUSER_ID, api

_logger = logging.getLogger(__name__)


def migrate(cr, version):
    env = api.Environment(cr, SUPERUSER_ID, {'active_test': False})
    records = env['product.uom'].search([])
    records._link_packaging_uoms()
    _logger.info('Backfilled native packaging units from %s additional barcode rows', len(records))
