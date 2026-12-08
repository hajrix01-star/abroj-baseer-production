"""Remove the reviewed BWork addons through the quiescent release shell."""
import hashlib
import json
import os
import re

from psycopg2 import sql

from odoo.tools import config


ROOT = "baseer_bwork"
ADDONS = {ROOT, "baseer_bwork_admin", "baseer_bwork_dashboard", "baseer_bwork_procurement"}
CATALOG = ADDONS | {"baseer_bwork_permission_guards", "baseer_bwork_document_permission_guards"}
PROCUREMENT = "baseer_procurement_requests"
ACCESS_ROLES = "baseer_access_roles"
PROCUREMENT_GROUPS = (
    "group_procurement_user",
    "group_procurement_cashier",
    "group_procurement_manager",
    "group_procurement_accountant",
)
BRIDGE_FIELDS = [
    "source_channel", "internal_submitted_at", "bwork_room_id", "bwork_message_id",
    "receipt_client_token", "receipt_payload_hash", "receipt_share_uuid", "receipt_result_message_id",
]
TEST_CANCELLATION_FIELDS = ["state", "cancellation_reason", "write_uid", "write_date"]


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def begin_read_only(env):
    env.cr.rollback()
    env.cr.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")


def module_states(env):
    return {row.name: (row.state, row.latest_version) for row in env["ir.module.module"].search([])}


def procurement_fingerprint(env, test_request_id):
    env.cr.execute("""
        SELECT tablename
        FROM pg_tables
        WHERE schemaname = current_schema() AND starts_with(tablename, 'baseer_procurement_')
        ORDER BY tablename
    """)
    tables = [row[0] for row in env.cr.fetchall()]
    require("baseer_procurement_request" in tables and "baseer_procurement_request_line" in tables,
            "Native procurement tables are absent")
    result = {}
    for table in tables:
        row_value = sql.SQL("to_jsonb(r)")
        params = ()
        if table == "baseer_procurement_request":
            row_value = sql.SQL(
                "to_jsonb(r) - %s::text[] - CASE WHEN r.id = %s THEN %s::text[] ELSE '{}'::text[] END"
            )
            params = (BRIDGE_FIELDS, test_request_id, TEST_CANCELLATION_FIELDS)
        env.cr.execute(sql.SQL("SELECT {} FROM {} r ORDER BY 1").format(row_value, sql.Identifier(table)), params)
        digest = hashlib.sha256()
        while rows := env.cr.fetchmany(1024):
            digest.update(json.dumps(rows, ensure_ascii=False, sort_keys=True, default=str).encode())
        result[table] = digest.hexdigest()
    return result


def native_access(env):
    result = {"base.group_user": sorted(env.ref("base.group_user").all_user_ids.ids)}
    model = env["ir.model"]._get("baseer.procurement.request")
    for xmlid in PROCUREMENT_GROUPS:
        group = env.ref(f"{PROCUREMENT}.{xmlid}")
        acl = env["ir.model.access"].search([("model_id", "=", model.id), ("group_id", "=", group.id)])
        require(bool(acl), "A native procurement role has no request ACL")
        result[xmlid] = (
            sorted(group.all_user_ids.ids),
            sorted((row.id, row.active, row.perm_read, row.perm_create, row.perm_write, row.perm_unlink)
                   for row in acl),
        )
    return result


def verify_no_operational_use(env):
    for model in ("task", "media", "push.device", "receipt", "binding"):
        require(not env[f"baseer.bwork.{model}"].with_context(active_test=False).search_count([], limit=1),
                f"BWork {model} contains records outside the reviewed scope")
    requests = env["baseer.procurement.request"].with_context(active_test=False).search([
        "|", ("source_channel", "=", "bchat"), ("bwork_room_id", "!=", False),
    ])
    require(len(requests) <= 1, "Unexpected BWork-linked purchase requests")
    if requests:
        require(env.cr.dbname == "baseer_bwork_retirement_local" or requests.id == 836,
                "This is not the reviewed test request")
        require(requests.state == "sent" and not any((
            requests.picking_id, requests.receipt_result_message_id, requests.manager_received_at,
            requests.actual_confirmed_at, requests.catalog_direct_submitted, requests.history_removed_at,
        )),
                "The reviewed test request has operational activity")
        administrator = env.ref("base.user_admin")
        require(administrator.active and requests.company_id in administrator.company_ids
                and administrator.has_group(f"{PROCUREMENT}.group_procurement_user"),
                "The Odoo administrator cannot cancel the test request through native procurement")
        references = {
            "baseer.procurement.bill.allocation": "request_id",
            "baseer.procurement.custody.event": "procurement_request_id",
            "baseer.procurement.representative.advance": "procurement_request_id",
            "baseer.purchase.batch": "procurement_request_id",
            "baseer.purchase.batch.line": "procurement_request_id",
        }
        for model, field in references.items():
            if model in env and field in env[model]._fields:
                require(not env[model].with_context(active_test=False).search_count([(field, "=", requests.id)], limit=1),
                        "The test request has a linked financial document")
    messages = env["baseer.bwork.message"].with_context(active_test=False).search([])
    require(messages == requests.bwork_message_id, "Unexpected messages outside the test request")
    return requests.id


def run(env):
    target = os.environ.get("BASEER_BWORK_RETIREMENT_DB", "")
    require(target == env.cr.dbname and (
        target in {"baseer_prod", "baseer_bwork_retirement_local"} or re.fullmatch(r"baseer_qa_[a-z0-9_]+", target)
    ), "BWork retirement does not match the authenticated database")
    require(env.su and not config["http_enable"] and not config["workers"] and not config["max_cron_threads"],
            "BWork retirement requires the protected quiescent Odoo shell")

    begin_read_only(env)
    before = module_states(env)
    require(not any(state in {"to install", "to upgrade", "to remove"} for state, _version in before.values()),
            "Other module operations are pending")
    require(all(before.get(name, ("",))[0] == "installed" for name in ADDONS | {PROCUREMENT, ACCESS_ROLES}),
            "Installed addons do not match the rehearsal")
    legacy = env["ir.module.module"].search([("name", "=", ROOT)])
    require(set(legacy.downstream_dependencies().mapped("name")) == ADDONS - {ROOT},
            "Another addon depends on BWork")
    test_request_id = verify_no_operational_use(env)
    data_before = procurement_fingerprint(env, test_request_id)
    access_before = native_access(env)
    env.cr.rollback()
    legacy.button_immediate_uninstall()

    begin_read_only(env)
    after = module_states(env)
    require(all(after.get(name, ("",))[0] == "uninstalled" for name in ADDONS),
            "The BWork addons are still installed")
    require({k: v for k, v in before.items() if k not in ADDONS}
            == {k: v for k, v in after.items() if k not in ADDONS},
            "An unrelated addon state or version changed")
    require(not any(name.startswith("baseer.bwork.") for name in env.registry.models)
            and not env["ir.model.data"].search_count([("module", "in", sorted(ADDONS))]),
            "BWork registry entries or application menus remain")
    require(procurement_fingerprint(env, test_request_id) == data_before, "Native procurement data changed")
    require(native_access(env) == access_before, "Native procurement permissions changed")
    env.cr.rollback()

    if test_request_id:
        request = env["baseer.procurement.request"].browse(test_request_id)
        request = request.with_user(env.ref("base.user_admin")).with_company(request.company_id)
        request = request.with_context(tracking_disable=True)
        request.cancellation_reason = "طلب تجريبي أُلغي عند إزالة بي وورك"
        request.action_cancel()
        require(request.state == "cancel", "The BWork test request is still open")
    catalog = env["ir.module.module"].search([("name", "in", sorted(CATALOG))])
    require(all(row.state in {"uninstalled", "uninstallable"} for row in catalog),
            "Unexpected installed BWork catalog add-on")
    catalog.unlink()
    require(not env["ir.module.module"].search_count([("name", "in", sorted(CATALOG))]),
            "BWork is still visible in the application catalog")
    require(procurement_fingerprint(env, test_request_id) == data_before, "Native procurement data changed")
    require(native_access(env) == access_before, "Native procurement permissions changed")
    env.cr.commit()
    print(f"BWORK_PROCUREMENT_TABLES_MATCHED={len(data_before)}", flush=True)
    print("BWORK_RETIREMENT=GO", flush=True)


run(env)
