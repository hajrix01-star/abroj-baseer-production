"""Uninstall Dashboard 2 from the exact database admitted by the release wrapper."""
import hashlib
import json
import os
import re
from datetime import date
from decimal import Decimal

from odoo.tools import config


LEGACY = "baseer_dashboard2"
REPLACEMENTS = {"baseer_financial_dashboard": "19.0.1.3.6", "baseer_pos_summary": "19.0.1.7.3"}
POS_ACLS = {
    "pos_order_account_read": "pos.order",
    "pos_payment_account_read": "pos.payment",
    "pos_method_account_read": "pos.payment.method",
    "pos_session_account_read": "pos.session",
    "pos_config_account_read": "pos.config",
}
PERIODS = (
    ("november", date(2026, 11, 1), date(2026, 11, 30)),
    ("december", date(2026, 12, 1), date(2026, 12, 8)),
)
PROTECTED_QUERIES = {
    "entries": "SELECT id, company_id, state, date, write_date FROM account_move ORDER BY id",
    "journal_items": "SELECT id, company_id, debit, credit, balance, write_date FROM account_move_line ORDER BY id",
    "pos_orders": "SELECT id, company_id, state, amount_total, write_date FROM pos_order ORDER BY id",
    "pos_payments": "SELECT id, company_id, pos_order_id, amount, write_date FROM pos_payment ORDER BY id",
    "documents": "SELECT id, move_id, state, attachment_id, write_date FROM account_edi_document ORDER BY id",
    "archive": "SELECT id, report_code, result_hash, source_payload_hash FROM baseer_report_execution_archive ORDER BY id",
    "archive_files": "SELECT id, sha256, file_size FROM baseer_report_execution_archive_file ORDER BY id",
}


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def checksum(value):
    return hashlib.sha256(json.dumps(value, default=str, sort_keys=True).encode()).hexdigest()


def begin_read_only(env):
    env.cr.rollback()
    env.cr.execute("SET TRANSACTION READ ONLY")


def states(env):
    return {module.name: (module.state, module.latest_version)
            for module in env["ir.module.module"].search([])}


def verify_permissions(env):
    group = env.ref("account.group_account_readonly")
    for key, name in POS_ACLS.items():
        acl = env.ref("baseer_pos_summary." + key)
        require(acl.model_id.model == name and acl.group_id == group
                and acl.active and acl.perm_read and not (acl.perm_write or acl.perm_create or acl.perm_unlink),
                "The permanent accounting reader ACL does not match the verified scope")


def mapping_values(row, legacy=False):
    return (
        row.company_id.id, row.source, row.pos_payment_method_id.id or 0,
        row.account_id.id or 0, row.journal_id.id or 0,
        row.channel_id.key if legacy else row.app_key,
    )


def verify_migration(env):
    for settings in env["baseer.dashboard2.settings"].with_context(active_test=False).search([]):
        company = settings.company_id
        require(company.baseer_delivery_pos_cutover_date == settings.pos_cutover_date
                and set(company.baseer_delivery_commission_account_ids.ids) == set(settings.app_commission_account_ids.ids),
                "Dashboard delivery settings changed since migration")
    legacy = env["baseer.dashboard2.channel.map"].search([("kind", "=", "app"), ("active", "=", True)])
    migrated = env["baseer.financial.delivery.mapping"].search([("legacy_map_id", ">", 0)])
    require({row.id: mapping_values(row, legacy=True) for row in legacy}
            == {row.legacy_map_id: mapping_values(row) for row in migrated},
            "Dashboard delivery channel mappings changed since migration")


def protected_data(env):
    result = {}
    for name, query in PROTECTED_QUERIES.items():
        if name == "documents" and "account.edi.document" not in env:
            continue
        digest = hashlib.sha256()
        count = 0
        env.cr.execute(query)
        while rows := env.cr.fetchmany(1024):
            digest.update(json.dumps(rows, default=str).encode())
            count += len(rows)
        result[name] = (count, digest.hexdigest())
    return result


def delivery_proof(env, company_ids):
    result = {}
    dashboard = env.ref("baseer_financial_dashboard.dashboard_financial_performance")
    require(dashboard.is_published and dashboard.baseer_dashboard_kind == "financial_dashboard",
            "The Financial Performance dashboard is unavailable")
    for company in env["res.company"].browse(company_ids):
        reports = env["baseer.financial.dashboard.report"].with_context(
            allowed_company_ids=company.ids, lang="en_US",
        ).with_context(_baseer_delivery_contrib={})
        for key, start, end in PERIODS:
            period = {
                "key": key, "_company": company, "_start": start, "_end": end,
                "_journal_ids": [], "_basis": "accrual", "domain": reports._domain(company, start, end, []),
            }
            payload = reports._delivery_apps_analysis(company, [], period, Decimal(0))
            source = reports.env.context["_baseer_delivery_contrib"][reports._delivery_contrib_key(company, period)]
            contributions = {
                metric: {app: sorted((record._name, record.id, str(amount)) for record, amount in items)
                         for app, items in by_app.items()}
                for metric, by_app in source.items()
            }
            result[(company.id, key)] = checksum((payload, contributions))
    return result


def run(env):
    target = os.environ.get("BASEER_DASHBOARD2_RETIREMENT_DB", "")
    require(target == env.cr.dbname and (
        target in {"baseer_prod", "baseer_dashboard2_guard_local"} or re.fullmatch(r"baseer_qa_[a-z0-9_]+", target)
    ), "Dashboard retirement target does not match the authenticated database")
    require(env.su and not config["http_enable"] and not config["workers"] and not config["max_cron_threads"],
            "Dashboard retirement requires the protected quiescent Odoo shell")

    begin_read_only(env)
    before = states(env)
    require(all(state not in {"to install", "to upgrade", "to remove"} for state, _version in before.values()),
            "The database has pending module operations")
    require(all(before.get(module) == ("installed", version) for module, version in REPLACEMENTS.items()),
            "The reviewed replacement modules and permissions must be installed")
    legacy = env["ir.module.module"].search([("name", "=", LEGACY)])
    require(legacy.state == "installed" and not legacy.downstream_dependencies(),
            "Dashboard 2 is absent or other modules would be affected")
    verify_permissions(env)
    verify_migration(env)
    company_ids = env["res.company"].search([("currency_id.name", "=", "SAR")], order="id").ids
    require(bool(company_ids), "No Saudi companies are available for acceptance")
    reports_before = delivery_proof(env, company_ids)
    data_before = protected_data(env)
    env.cr.rollback()
    legacy.button_immediate_uninstall()

    begin_read_only(env)
    after = states(env)
    require(after.get(LEGACY, ("",))[0] == "uninstalled", "Dashboard 2 was not fully uninstalled")
    require({name: value for name, value in before.items() if name != LEGACY}
            == {name: value for name, value in after.items() if name != LEGACY},
            "An unrelated module state or version changed")
    require(not env["ir.model"].search_count([("model", "=like", "baseer.dashboard2.%")])
            and not env["ir.model.data"].search_count([("module", "=", LEGACY)]),
            "Legacy Dashboard 2 model or menu definitions remain")
    verify_permissions(env)
    require(protected_data(env) == data_before, "Accounting, POS, EDI or report archive data changed")
    require(delivery_proof(env, company_ids) == reports_before, "Delivery app amounts or source details changed")
    env.cr.rollback()
    print(json.dumps({"dashboard2_retirement": {"companies": len(company_ids), "scopes": len(reports_before),
                                               "protected_tables": len(data_before)}}), flush=True)
    print("DASHBOARD2_RETIREMENT=GO", flush=True)


run(env)
