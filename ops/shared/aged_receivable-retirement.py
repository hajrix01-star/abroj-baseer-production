"""Uninstall the legacy receivables report after the shared report has taken over."""
import ast
import base64
from datetime import datetime, timedelta
import hashlib
from io import BytesIO
import json
import os
from pathlib import Path
import re
from zipfile import ZipFile
from zoneinfo import ZoneInfo

from odoo import SUPERUSER_ID
from odoo.exceptions import ValidationError
from odoo.tools import config


ADDON = "baseer_aged_receivable_report"
CODE = "aged_receivable"
OLD_MODEL = "baseer.aged.receivable.report"
OLD_TEMPLATE = f"{ADDON}.aged_receivable_pdf"
OLD_RENDERER = f"report.{OLD_TEMPLATE}"
ARCHIVE = "baseer.report.execution.archive"
ARCHIVE_FILE = f"{ARCHIVE}.file"
VERSIONS = {
    ADDON: "19.0.1.1.0",
    "baseer_reports_menu": "19.0.1.1.11",
    "baseer_report_engine": "19.0.1.3.9",
}
ACCOUNTING_GROUPS = (
    "account.group_account_readonly", "account.group_account_user", "account.group_account_manager",
)
EXPECTED_XML_IDS = {
    "action_aged_receivable_pdf": "ir.actions.report",
    "aged_receivable_pdf": "ir.ui.view",
    "paperformat_aged_receivable": "report.paperformat",
}
for model in (OLD_MODEL, OLD_RENDERER):
    suffix = model.replace(".", "_")
    EXPECTED_XML_IDS[f"model_{suffix}"] = "ir.model"
    for name in ("id", "display_name"):
        EXPECTED_XML_IDS[f"field_{suffix}__{name}"] = "ir.model.fields"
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


def verify_legacy_scope(env):
    metadata = env["ir.model.data"]
    owned = metadata.search([("module", "=", ADDON)])
    require(len(owned) == len(EXPECTED_XML_IDS) and {row.name: row.model for row in owned} == EXPECTED_XML_IDS,
            "The legacy add-on owns records outside the approved scope")
    for entry in owned:
        require(env[entry.model].browse(entry.res_id).exists() and not metadata.search_count([
            ("module", "!=", ADDON), ("model", "=", entry.model), ("res_id", "=", entry.res_id),
        ]), "A legacy record is missing or shared with another add-on")
    for model in (OLD_MODEL, OLD_RENDERER):
        suffix = model.replace(".", "_")
        definition = env.ref(f"{ADDON}.model_{suffix}")
        require(model in env and env[model]._abstract and definition.model == model,
                "A legacy model differs from the reviewed abstract model")
        for name in ("id", "display_name"):
            field = env.ref(f"{ADDON}.field_{suffix}__{name}")
            require(field.model_id == definition and field.name == name, "A legacy field has unexpected ownership")
    pdf = env.ref(f"{ADDON}.action_aged_receivable_pdf")
    paperformat = env.ref(f"{ADDON}.paperformat_aged_receivable")
    view = env.ref(OLD_TEMPLATE)
    require(pdf.model == OLD_MODEL and pdf.report_name == OLD_TEMPLATE and pdf.report_type == "qweb-pdf"
            and pdf.paperformat_id == paperformat and view.key == OLD_TEMPLATE and view.type == "qweb",
            "The legacy PDF action does not match its approved records")
    require(not env["ir.actions.report"].search_count([("paperformat_id", "=", paperformat.id), ("id", "!=", pdf.id)])
            and not env["ir.ui.view"].with_context(active_test=False).search_count([("inherit_id", "=", view.id)])
            and not env["ir.ui.menu"].with_context(active_test=False).search_count([
                ("action", "=", f"ir.actions.report,{pdf.id}"),
            ]), "Another action, view or menu depends on the older PDF")
    require(not env["ir.attachment"].search_count([
        "|", ("res_model", "in", [OLD_MODEL, OLD_RENDERER]),
        "&", ("res_model", "=", "ir.ui.view"), ("res_id", "=", view.id),
    ]), "The retired report has attached records")


def verify_dispatchers(env):
    export = env["baseer.report.export"].with_context(lang="en_US")
    drill = env["baseer.report.drill"].with_context(lang="en_US")
    for method, args, expected in (
        (export._document, (CODE, {}), "This report does not support unified export yet."),
        (drill._provider, (CODE, {}, {}), "Select a supported report."),
    ):
        try:
            method(*args)
        except ValidationError as error:
            require(str(error) == expected, "A legacy dispatcher still accepts the aged receivable key")
        else:
            raise RuntimeError("A legacy dispatcher still accepts the aged receivable key")


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()


def menu_proof(env):
    parent = env.ref("account.menu_finance_reports")
    menu = env.ref("baseer_report_engine.menu_aged_receivable")
    active = env.ref("baseer_report_engine.action_aged_receivable")
    alias = env.ref("baseer_report_engine.action_legacy_aged_receivable")
    for action in (active, alias):
        require(action._name == "ir.actions.client" and action.tag == "baseer_report_engine"
                and ast.literal_eval(action.context).get("report_code") == CODE,
                "A current receivables link does not open the shared report")
    legacy_context = ast.literal_eval(alias.context)
    require(legacy_context.get("baseer_legacy_receivable") is True
            and legacy_context.get("baseer_options") == {
                "account_types": ["receivable", "non_trade_receivable"], "posted_only": True, "aging_basis": "due_date",
            }, "The stable legacy action no longer preserves its reviewed filters")
    require(alias != active and menu.active and menu.parent_id == parent and menu.action == active
            and not env["ir.ui.menu"].with_context(active_test=False).search_count([
                ("action", "=", f"ir.actions.client,{alias.id}"),
            ]),
            "The active or hidden receivables links do not match the expected routing")
    archive_menu = env.ref("baseer_reports_menu.menu_report_execution_archive")
    archive_action = env.ref("baseer_reports_menu.action_report_execution_archive")
    require(archive_menu.active and archive_menu.parent_id == parent and archive_menu.action == archive_action
            and archive_action.res_model == ARCHIVE, "Archive navigation is missing")
    menus = ["name", "action", "active", "parent_id", "sequence", "group_ids"]
    return menu.id, digest((
        menu.read(menus), archive_menu.read(menus), archive_action.read(["res_model", "domain", "group_ids"]),
        active.read(["name", "tag", "context"]), alias.read(["name", "tag", "context"]),
    ))


def archived_bytes(attachment):
    require(attachment.type == "binary" and not attachment.public and not attachment.access_token,
            "An archived file is not a private binary")
    checksum = hashlib.sha256()
    size = 0
    if attachment.store_fname:
        require(re.fullmatch(r"[0-9a-f]{2}/[0-9a-f]{40}", attachment.store_fname),
                "An archived file has an unexpected storage path")
        with Path(attachment._full_path(attachment.store_fname)).open("rb") as stream:
            while chunk := stream.read(1024 * 1024):
                checksum.update(chunk)
                size += len(chunk)
    else:
        raw = attachment.raw or b""
        checksum.update(raw)
        size = len(raw)
    require(size == attachment.file_size and size > 0, "An archive file does not match its stored size")
    return size, checksum.hexdigest()


def archive_proof(env):
    archive = env[ARCHIVE].with_context(active_test=False).search([], order="id")
    archive_fields = [name for name, field in archive._fields.items() if field.store and field.type not in (
        "one2many", "many2many", "binary",
    )]
    companies = [(record.id, sorted(record.company_ids.ids)) for record in archive]
    files = env[ARCHIVE_FILE].search([], order="id")
    attachments = env["ir.attachment"].with_context(bin_size=False, skip_res_field_check=True).search([
        ("res_model", "=", ARCHIVE_FILE), ("res_id", "in", files.ids),
    ]).grouped("res_id")
    file_checksums = []
    for file in files:
        stored = attachments.get(file.id)
        require(stored and len(stored) == 1 and stored.res_field == "data",
                "An archived file does not have one backing attachment")
        checksum = archived_bytes(stored)
        require(checksum == (file.file_size, file.sha256), "The archived bytes do not match their recorded hash")
        file_checksums.append((file.id, file.archive_id.id, file.source_id, file.kind, file.name,
                               stored.id, checksum))
    privacy = []
    for key in ("rule_report_archive_company_scope", "rule_report_archive_file_company_scope"):
        rule = env.ref(f"baseer_reports_menu.{key}")
        require(rule.active, "An archive company-scope rule is disabled")
        privacy.append(rule.read(["model_id", "domain_force", "groups", "perm_read"]))
    return len(archive), len(files), digest((archive.read(archive_fields, load=None), companies, file_checksums, privacy))


def company_scopes(env, menu_id):
    groups = env["res.groups"]
    for xmlid in ACCOUNTING_GROUPS:
        groups |= env.ref(xmlid)
    users = groups.all_user_ids.filtered(lambda user: user.active and not user.share and user.id != SUPERUSER_ID)
    users = users.sorted("id")
    companies = env["res.company"].search([("currency_id.name", "=", "SAR")], order="id")
    require(len(companies) == 5, "The reviewed set of five accounting companies differs")
    scopes = {}
    for company in companies:
        for user in users:
            if company not in user.company_ids:
                continue
            menus = env["ir.ui.menu"].with_user(user).with_context(allowed_company_ids=[company.id])
            if menu_id in menus._visible_menu_ids():
                scopes[company.id] = user.id
                break
        require(company.id in scopes, "A company has no eligible accountant for the active receivables report")
    return scopes


def xlsx_proof(engine, options):
    result = engine.export_xlsx(CODE, options)
    require(result["filename"].endswith(".xlsx"), "The shared receivables export did not return an XLSX")
    with ZipFile(BytesIO(base64.b64decode(result["content"], validate=True))) as workbook:
        return digest([
            (part, hashlib.sha256(workbook.read(part)).hexdigest())
            for part in ("xl/workbook.xml", "xl/worksheets/sheet1.xml", "xl/sharedStrings.xml")
        ])


def drill_proof(engine, options, partner):
    action = engine.get_move_line_action(CODE, options, partner["code"], "total", partner["partner_id"])
    require(action["res_model"] == "account.move.line", "The receivables details do not open journal items")
    lines = engine.env["account.move.line"].search(action["domain"], order="id")
    require(lines and set(lines.company_id.ids) == {engine.env.company.id}, "The receivables detail scope is invalid")
    return digest(lines.ids)


def report_proof(env, scopes, cutoff):
    options = {"preset": "custom", "as_of": cutoff.isoformat(), "posted_only": True, "period_length": 30}
    results = {}
    xlsx = drill = None
    for company, user in scopes.items():
        engine = env["baseer.report.engine"].with_user(user).with_context(
            allowed_company_ids=[company], lang="en_US", tz="Asia/Riyadh",
        )
        payload = engine.get_report(CODE, options)
        require(payload["report"]["code"] == CODE and payload["options"]["date_to"] == options["as_of"]
                and [row["id"] for row in payload["companies"]] == [company] and payload["lines"][-1]["code"] == "total",
                "The shared receivables report returned an unexpected scope")
        results[company] = digest({key: payload[key] for key in ("options", "columns", "lines", "has_draft_entries")})
        partner = next((row for row in payload["lines"] if row.get("partner_id") and row.get("foldable")), None)
        if partner and drill is None:
            drill = drill_proof(engine, options, partner)
            xlsx = xlsx_proof(engine, options)
    require(xlsx and drill, "No eligible partner row was available for the export and detail proof")
    return results, xlsx, drill


def run(env):
    target = os.environ.get("BASEER_AGED_RECEIVABLE_RETIREMENT_DB", "")
    require(target == env.cr.dbname and (target == "baseer_prod" or re.fullmatch(r"baseer_qa_[a-z0-9_]+", target)),
            "Receivables retirement does not match the authenticated database")
    require(env.su and not config["http_enable"] and not config["workers"] and not config["max_cron_threads"],
            "Receivables retirement requires the protected quiescent Odoo shell")

    read_only(env)
    before = module_states(env)
    require(not any(state in {"to install", "to upgrade", "to remove"} for state, _version in before.values()),
            "Other module operations are pending")
    require(all(before.get(name) == ("installed", version) for name, version in VERSIONS.items()),
            "The legacy module and the exact replacements from QA are not installed")
    legacy = env["ir.module.module"].search([("name", "=", ADDON)])
    require(len(legacy) == 1 and not legacy.downstream_dependencies(), "Another add-on requires the old report")
    verify_legacy_scope(env)
    verify_dispatchers(env)
    menu_id, menu = menu_proof(env)
    archive = archive_proof(env)
    scopes = company_scopes(env, menu_id)
    cutoff = datetime.now(RIYADH).date().replace(day=1) - timedelta(days=1)
    reports = report_proof(env, scopes, cutoff)
    env.cr.rollback()
    legacy.button_immediate_uninstall()

    read_only(env)
    after = module_states(env)
    require(after.pop(ADDON, ("",))[0] == "uninstalled", "The legacy receivables add-on is still installed")
    before.pop(ADDON)
    require(before == after, "An unrelated add-on state or version changed")
    require(not env["ir.model.data"].search_count([("module", "=", ADDON)])
            and OLD_MODEL not in env and OLD_RENDERER not in env
            and not env["ir.model"].search_count([("model", "in", [OLD_MODEL, OLD_RENDERER])]),
            "Legacy receivables records or models remain")
    verify_dispatchers(env)
    require(menu_proof(env) == (menu_id, menu) and company_scopes(env, menu_id) == scopes,
            "A receivables link or accounting access changed")
    require(archive_proof(env) == archive, "The protected archive or its privacy changed")
    require(report_proof(env, scopes, cutoff) == reports, "The shared receivables results, export or detail changed")
    env.cr.rollback()
    print(f"AGED_RECEIVABLE_COMPANIES={len(scopes)}", flush=True)
    print(f"AGED_RECEIVABLE_ARCHIVES={archive[0]}", flush=True)
    print(f"AGED_RECEIVABLE_ARCHIVE_FILES={archive[1]}", flush=True)
    print("AGED_RECEIVABLE_RETIREMENT=GO", flush=True)


run(env)
