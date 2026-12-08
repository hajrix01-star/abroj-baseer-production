"""Retire only the three reviewed optional spreadsheet dashboards."""
import base64
from datetime import datetime, time, timedelta
import hashlib
import json
import os
import re
from zoneinfo import ZoneInfo

from psycopg2 import sql

from odoo import SUPERUSER_ID
from odoo.tools import config, file_open


ADDON = "baseer_spreadsheet_dashboards_plus"
DASHBOARD = "spreadsheet.dashboard"
SHARE = "spreadsheet.dashboard.share"
FINANCIAL = "baseer_financial_dashboard.dashboard_financial_performance"
ORIGINALS = {
    "accounting_overview": "accounting.json",
    "purchase_vendor_analysis": "purchase.json",
    "warehouse_daily_operations": "warehouse.json",
}
ACCOUNT_GROUPS = (
    "account.group_account_readonly", "account.group_account_user", "account.group_account_manager",
)
INVENTORY_COUNTS = ("count_picking_draft", "count_picking_waiting", "count_picking_ready", "count_picking_late")
RIYADH = ZoneInfo("Asia/Riyadh")
UTC = ZoneInfo("UTC")


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def begin_read_only(env):
    env.cr.rollback()
    env.invalidate_all(flush=False)
    env.cr.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")


def module_states(env):
    return {module.name: (module.state, module.latest_version) for module in env["ir.module.module"].search([])}


def verified_dashboards(env):
    metadata = env["ir.model.data"]
    entries = metadata.search([("module", "=", ADDON)])
    require(len(entries) == len(ORIGINALS) and set(entries.mapped("name")) == set(ORIGINALS)
            and all(entry.model == DASHBOARD for entry in entries),
            "Spreadsheet dashboard ownership differs from the reviewed XML")
    dashboards = env[DASHBOARD].browse(entries.mapped("res_id")).exists()
    require(len(dashboards) == len(ORIGINALS)
            and all(dashboard.is_published and not dashboard.favorite_user_ids for dashboard in dashboards),
            "A spreadsheet dashboard is missing, unpublished or favorited")
    require(not metadata.search_count([
        ("module", "!=", ADDON), ("model", "=", DASHBOARD), ("res_id", "in", dashboards.ids),
    ]), "A spreadsheet dashboard has an additional external identifier")
    require(not env[SHARE].search_count([("dashboard_id", "in", dashboards.ids)]),
            "A spreadsheet dashboard has shared links")
    for entry in entries:
        dashboard = env[DASHBOARD].with_context(bin_size=False).browse(entry.res_id)
        with file_open(f"{ADDON}/data/files/{ORIGINALS[entry.name]}", "rb") as source:
            require(base64.b64decode(dashboard.spreadsheet_binary_data or b"") == source.read(),
                    "A spreadsheet dashboard workbook has been edited")
    return dashboards.ids


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()


def surviving_dashboard_fingerprint(env, remove_ids):
    dashboard = env[DASHBOARD].with_context(active_test=False)
    rows = []
    env.cr.execute("SELECT to_jsonb(d) FROM spreadsheet_dashboard d WHERE NOT (id = ANY(%s)) ORDER BY id", (remove_ids,))
    rows.append(env.cr.fetchall())
    for table in ("spreadsheet_dashboard_group", "spreadsheet_dashboard_share"):
        env.cr.execute(sql.SQL("SELECT to_jsonb(r) FROM {} r ORDER BY id").format(sql.Identifier(table)))
        rows.append(env.cr.fetchall())
    for name in ("company_ids", "group_ids", "favorite_user_ids", "main_data_model_ids"):
        field = dashboard._fields[name]
        env.cr.execute(sql.SQL(
            "SELECT * FROM {} WHERE NOT ({} = ANY(%s)) ORDER BY {}, {}"
        ).format(*(sql.Identifier(value) for value in (field.relation, field.column1, field.column1, field.column2))),
            (remove_ids,))
        rows.append(env.cr.fetchall())
    env.cr.execute("""
        SELECT id, res_id, res_field, checksum, store_fname, company_id
        FROM ir_attachment WHERE res_model = %s AND NOT (res_id = ANY(%s))
        ORDER BY id
    """, (DASHBOARD, remove_ids))
    rows.append(env.cr.fetchall())
    return digest(rows)


def eligible_scope(users, allowed_companies=None):
    users = users.filtered(
        lambda user: user.active and not user.share and user.id != SUPERUSER_ID
    )
    for user in users.sorted("id"):
        companies = user.company_ids.with_context(active_test=False).filtered("active")
        if allowed_companies:
            companies &= allowed_companies
        company = user.company_id if user.company_id in companies else companies[:1]
        if company:
            return user.id, company.id
    raise RuntimeError("An eligible reader of a replacement is missing")


def replacement_scopes(env):
    financial = env.ref(FINANCIAL)
    require(financial.is_published and financial.baseer_dashboard_kind == "financial_dashboard",
            "Financial Performance is unavailable")
    accounting_groups = env["res.groups"]
    for xmlid in ACCOUNT_GROUPS:
        accounting_groups |= env.ref(xmlid)
    finance_users = accounting_groups.all_user_ids
    if financial.group_ids:
        # A user can satisfy the dashboard audience and accounting ACLs through
        # distinct groups, so intersect eligible users rather than group IDs.
        finance_users &= financial.group_ids.all_user_ids
    return (
        eligible_scope(finance_users, financial.company_ids),
        eligible_scope(env.ref("purchase.group_purchase_user").all_user_ids),
        eligible_scope(env.ref("stock.group_stock_user").all_user_ids),
    )


def reader(env, model, scope):
    user_id, company_id = scope
    return env[model].with_user(user_id).with_context(
        allowed_company_ids=[company_id], lang="en_US", tz="Asia/Riyadh",
    )


def replacement_fingerprint(env, scopes, first, next_month):
    finance, purchase, stock = scopes
    financial_report = reader(env, "baseer.financial.dashboard.report", finance).get_dashboard_report({
        "company_id": finance[1],
        "date_from": first.isoformat(),
        "date_to": (next_month - timedelta(days=1)).isoformat(),
        "journal_ids": [],
        "recognition_basis": "accrual",
    })
    require(financial_report["company"]["id"] == finance[1] and financial_report["sections"],
            "Financial Performance did not return its scoped sections")
    date_from = datetime.combine(first, time.min, RIYADH).astimezone(UTC).replace(tzinfo=None)
    date_end = datetime.combine(next_month, time.min, RIYADH).astimezone(UTC).replace(tzinfo=None)
    purchases = reader(env, "purchase.report", purchase)
    purchases.check_access("read")
    purchase_rows = purchases._read_group([
        ("company_id", "=", purchase[1]), ("state", "=", "purchase"),
        ("date_order", ">=", date_from), ("date_order", "<", date_end),
    ], ["partner_id"], ["__count", "untaxed_total:sum", "qty_ordered:sum", "qty_received:sum"])
    purchase_metrics = sorted((vendor.id or 0, count, untaxed, ordered, received)
                              for vendor, count, untaxed, ordered, received in purchase_rows)
    picking_types = reader(env, "stock.picking.type", stock).search([("company_id", "=", stock[1])], order="id")
    require(bool(picking_types), "No native Inventory Overview operation types were visible")
    overview_metrics = picking_types.read(INVENTORY_COUNTS)
    pickings = reader(env, "stock.picking", stock)
    stock_rows = pickings._read_group([
        ("company_id", "=", stock[1]), ("picking_type_id", "in", picking_types.ids),
        ("scheduled_date", ">=", date_from), ("scheduled_date", "<", date_end),
    ], ["picking_type_id", "state"], ["__count"])
    period_stock_metrics = sorted((kind.id, state, count) for kind, state, count in stock_rows)
    return {
        "financial": digest({key: financial_report[key] for key in ("sections", "gross_profit", "net_profit", "rows")}),
        "purchase": digest(purchase_metrics),
        "stock": digest((overview_metrics, period_stock_metrics)),
    }


def run(env):
    target = os.environ.get("BASEER_SPREADSHEET_PLUS_RETIREMENT_DB", "")
    require(target == env.cr.dbname and (target == "baseer_prod" or re.fullmatch(r"baseer_qa_[a-z0-9_]+", target)),
            "Spreadsheet retirement does not match the authenticated database")
    require(env.su and not config["http_enable"] and not config["workers"] and not config["max_cron_threads"],
            "Spreadsheet retirement requires the protected quiescent Odoo shell")

    begin_read_only(env)
    before = module_states(env)
    require(not any(state in {"to install", "to upgrade", "to remove"} for state, _version in before.values()),
            "Other module operations are pending")
    legacy = env["ir.module.module"].search([("name", "=", ADDON)])
    require(len(legacy) == 1 and legacy.state == "installed" and not legacy.downstream_dependencies(),
            "The spreadsheet add-on is absent or another add-on depends on it")
    remove_ids = verified_dashboards(env)
    surviving = surviving_dashboard_fingerprint(env, remove_ids)
    scopes = replacement_scopes(env)
    next_month = datetime.now(RIYADH).date().replace(day=1)
    first = (next_month - timedelta(days=1)).replace(day=1)
    metrics = replacement_fingerprint(env, scopes, first, next_month)
    env.cr.rollback()
    legacy.button_immediate_uninstall()

    begin_read_only(env)
    after = module_states(env)
    require(after.pop(ADDON, ("",))[0] == "uninstalled", "The spreadsheet add-on is still installed")
    before.pop(ADDON)
    require(before == after, "An unrelated add-on state or version changed")
    require(not env[DASHBOARD].browse(remove_ids).exists()
            and not env["ir.model.data"].search_count([("module", "=", ADDON)]),
            "A retired spreadsheet dashboard remains")
    require(surviving_dashboard_fingerprint(env, remove_ids) == surviving,
            "An unrelated dashboard, setting, share or workbook changed")
    require(replacement_scopes(env) == scopes
            and replacement_fingerprint(env, scopes, first, next_month) == metrics,
            "A replacement's access or metrics changed")
    env.cr.rollback()

    env["ir.module.module"].search([("name", "=", ADDON), ("state", "=", "uninstalled")]).unlink()
    require(not env["ir.module.module"].search_count([("name", "=", ADDON)]),
            "The retired add-on is still present in the application catalog")
    env.cr.commit()
    print(f"SPREADSHEET_PLUS_PERIOD={first.isoformat()}:{(next_month - timedelta(days=1)).isoformat()}", flush=True)
    print("SPREADSHEET_PLUS_REPLACEMENT_CHECKS=3", flush=True)
    print("SPREADSHEET_PLUS_RETIREMENT=GO", flush=True)


run(env)
