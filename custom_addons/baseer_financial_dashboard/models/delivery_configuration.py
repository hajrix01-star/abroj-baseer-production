from odoo import fields, models


class ResCompany(models.Model):
    _inherit = 'res.company'

    baseer_delivery_pos_cutover_date = fields.Date(
        string='Delivery Sales POS Start Date',
        groups='account.group_account_manager',
    )
    baseer_delivery_commission_account_ids = fields.Many2many(
        'account.account', 'baseer_delivery_commission_company_rel', 'company_id', 'account_id',
        string='Delivery Commission Accounts', check_company=True,
        groups='account.group_account_manager',
    )


class FinancialDeliveryMapping(models.Model):
    _name = 'baseer.financial.delivery.mapping'
    _description = 'Financial Dashboard Delivery Channel Mapping'
    _check_company_auto = True

    company_id = fields.Many2one('res.company', required=True, ondelete='cascade', index=True)
    source = fields.Selection(
        [('pos_method', 'POS Payment Method'), ('account', 'Account'), ('journal', 'Journal')],
        required=True,
    )
    pos_payment_method_id = fields.Many2one('pos.payment.method', check_company=True, ondelete='cascade')
    account_id = fields.Many2one('account.account', check_company=True, ondelete='cascade')
    journal_id = fields.Many2one('account.journal', check_company=True, ondelete='cascade')
    app_key = fields.Char(required=True)
    legacy_map_id = fields.Integer(copy=False, readonly=True)

    _legacy_map_unique = models.UniqueIndex('(legacy_map_id) WHERE legacy_map_id > 0')
    _one_source = models.Constraint(
        """CHECK (
            source = 'pos_method' AND pos_payment_method_id IS NOT NULL AND account_id IS NULL AND journal_id IS NULL
            OR source = 'account' AND pos_payment_method_id IS NULL AND account_id IS NOT NULL AND journal_id IS NULL
            OR source = 'journal' AND pos_payment_method_id IS NULL AND account_id IS NULL AND journal_id IS NOT NULL
        )""",
        'Choose the source that matches the mapping type.',
    )
