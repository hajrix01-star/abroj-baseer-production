"""Uninstall only the empty stand-alone accounting report upgrade markers."""
import ast
from datetime import datetime, timedelta
import hashlib
import json
import os
import re
from zoneinfo import ZoneInfo

from psycopg2 import sql

from odoo import SUPERUSER_ID
from odoo.modules.module import Manifest
from odoo.tools import config


REPORTS = ("trial_balance", "balance_sheet", "aged_payable")
ADDONS = {f"baseer_{code}_report" for code in REPORTS}
OLD_MODELS = {f"baseer.{code.replace('_', '.')}.report" for code in REPORTS}
MARKER_VERSION = "19.0.1.2.0"
SHARED_ADDONS = {"baseer_report_engine", "baseer_reports_menu"}
ACCOUNTING_GROUPS = (
    "account.group_account_readonly", "account.group_account_user", "account.group_account_manager",
)
ARCHIVE = "baseer.report.execution.archive"
ARCHIVE_FILE = f"{ARCHIVE}.file"
RIYADH = ZoneInfo("Asia/Riyadh")


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def read_only(env):
    env.cr.rollback()
    env.invalidate_all(flush=False)
    env.cr.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")


def module_states(env):
    return {row.name: (row.state, row.latest_version) for row in env["ir.module.module"].search([])}


def verify_empty_markers(env):
    require(not env["ir.model.data"].search_count([("module", "in", sorted(ADDONS))])
            and not OLD_MODELS.intersection(env.registry.models),
            "A retired marker still owns records or a report model")
    for name in sorted(ADDONS):
        manifest = Manifest.for_addon(name)
        require(manifest and manifest.version == MARKER_VERSION
                and set(manifest["depends"]) == SHARED_ADDONS
                and not any(manifest.get(key) for key in ("data", "demo", "assets", "uninstall_hook")),
                "An installed report marker is not backed by the reviewed empty source")


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()


def archive_fingerprint(env):
    link = env[ARCHIVE]._fields["company_ids"]
    queries = (
        ("SELECT to_jsonb(a) FROM baseer_report_execution_archive a ORDER BY id", ()),
        ("SELECT to_jsonb(f) FROM baseer_report_execution_archive_file f ORDER BY id", ()),
        (sql.SQL("SELECT {}, {} FROM {} ORDER BY 1, 2").format(
            *(sql.Identifier(name) for name in (link.column1, link.column2, link.relation)),
        ), ()),
        ("""
            SELECT id, res_id, res_field, checksum, file_size, store_fname, public
            FROM ir_attachment WHERE res_model IN %s ORDER BY id
        """, ((ARCHIVE, ARCHIVE_FILE),)),
    )
    result = []
    for query, params in queries:
        fingerprint = hashlib.sha256()
        count = 0
        env.cr.execute(query, params)
        while rows := env.cr.fetchmany(512):
            fingerprint.update(digest(rows).encode())
            count += len(rows)
        result.append((count, fingerprint.hexdigest()))
    return result


def menu_proof(env):
    parent = env.ref("account.menu_finance_reports")
    rows = {}
    fields = ["name", "parent_id", "action", "active", "sequence", "group_ids"]
    for code in REPORTS:
        action = env.ref(f"baseer_report_engine.action_{code}")
        menu = env.ref(f"baseer_report_engine.menu_{code}")
        require(action._name == "ir.actions.client" and action.tag == "baseer_report_engine"
                and ast.literal_eval(action.context).get("report_code") == code
                and menu.active and menu.parent_id == parent and menu.action == action,
                "A shared report menu does not open the expected action")
        definition = env.ref(f"baseer_report_engine.report_{code}")
        require(definition._name == "baseer.report.definition" and definition.code == code,
                "A shared report definition is missing")
        rows[code] = (menu.id, menu.read(fields), action.read(["name", "tag", "context"]))
    action = env.ref("baseer_reports_menu.action_report_execution_archive")
    menu = env.ref("baseer_reports_menu.menu_report_execution_archive")
    require(action._name == "ir.actions.act_window" and action.res_model == ARCHIVE
            and menu.active and menu.parent_id == parent and menu.action == action,
            "The independent archive menu or action is missing")
    rows["archive"] = (menu.id, menu.read(fields),
                       action.read(["name", "res_model", "view_mode", "group_ids", "domain"]))
    return rows


def company_readers(env, menus):
    users = env["res.users"]
    for xmlid in ACCOUNTING_GROUPS:
        users |= env.ref(xmlid).all_user_ids
    users = users.filtered(lambda row: row.active and not row.share and row.id != SUPERUSER_ID).sorted("id")
    companies = env["res.company"].search([("currency_id.name", "=", "SAR")], order="id")
    require(bool(companies), "No Saudi accounting companies were found")
    reports = {menus[code][0] for code in REPORTS}
    scopes = {}
    for company in companies:
        for user in users:
            if company not in user.company_ids:
                continue
            visible = (env["ir.ui.menu"].with_user(user).with_context(allowed_company_ids=[company.id])
                       ._visible_menu_ids())
            if reports.issubset(visible):
                scopes[company.id] = user.id
                break
        require(company.id in scopes, "A company has no eligible reader of the three active reports")
    return scopes


def report_fingerprint(env, scopes, first, last):
    options = {
        "preset": "custom", "date_from": first.isoformat(), "date_to": last.isoformat(),
        "as_of": last.isoformat(), "posted_only": True, "comparison": 0,
    }
    results = {}
    for company_id, user_id in scopes.items():
        engine = env["baseer.report.engine"].with_user(user_id).with_context(
            allowed_company_ids=[company_id], lang="en_US", tz="Asia/Riyadh",
        )
        for code in REPORTS:
            payload = engine.get_report(code, options, with_accounts=(code == "balance_sheet"))
            require(payload["report"]["code"] == code and payload["lines"]
                    and payload["options"]["date_to"] == options["date_to"],
                    "A shared report did not return results in the requested period")
            results[company_id, code] = digest({
                key: payload[key] for key in ("report", "options", "columns", "lines", "has_draft_entries")
            })
    return results


def run(env):
    target = os.environ.get("BASEER_LEGACY_REPORTS_RETIREMENT_DB", "")
    require(target == env.cr.dbname and (target == "baseer_prod" or re.fullmatch(r"baseer_qa_[a-z0-9_]+", target)),
            "Accounting retirement does not match the authenticated database")
    require(env.su and not config["http_enable"] and not config["workers"] and not config["max_cron_threads"],
            "Accounting retirement requires the protected quiescent Odoo shell")

    read_only(env)
    before = module_states(env)
    require(not any(state in {"to install", "to upgrade", "to remove"} for state, _version in before.values()),
            "Other module operations are pending")
    require(all(before.get(name) == ("installed", MARKER_VERSION) for name in ADDONS)
            and all(before.get(name, ("",))[0] == "installed" for name in SHARED_ADDONS),
            "The reviewed report markers and shared replacements are not installed")
    markers = env["ir.module.module"].search([("name", "in", sorted(ADDONS))])
    require(not markers.downstream_dependencies(), "Another add-on requires an old report marker")
    verify_empty_markers(env)
    menus = menu_proof(env)
    archive = archive_fingerprint(env)
    scopes = company_readers(env, menus)
    last = datetime.now(RIYADH).date().replace(day=1) - timedelta(days=1)
    first = last.replace(day=1)
    reports = report_fingerprint(env, scopes, first, last)
    env.cr.rollback()
    markers.button_immediate_uninstall()

    read_only(env)
    after = module_states(env)
    require(all(after.get(name) == ("uninstalled", False) for name in ADDONS),
            "An old report marker is still installed")
    require({k: v for k, v in before.items() if k not in ADDONS}
            == {k: v for k, v in after.items() if k not in ADDONS},
            "An unrelated add-on state or version changed")
    verify_empty_markers(env)
    require(menu_proof(env) == menus and company_readers(env, menus) == scopes,
            "Shared report or archive navigation changed")
    require(archive_fingerprint(env) == archive, "An archived report, file or company scope changed")
    require(report_fingerprint(env, scopes, first, last) == reports,
            "Results from a shared accounting report changed")
    env.cr.rollback()
    print(f"LEGACY_REPORTS_COMPANY_CHECKS={len(scopes)}", flush=True)
    print(f"LEGACY_REPORTS_MATCHED={len(reports)}", flush=True)
    print(f"LEGACY_REPORTS_ARCHIVES={archive[0][0]}", flush=True)
    print("LEGACY_REPORTS_RETIREMENT=GO", flush=True)


run(env)
