"""Protected Odoo shell payload for the fixed Heritage retirement releases."""

import json
import os
import re
from datetime import date
from hashlib import sha256
from pathlib import Path

from odoo import SUPERUSER_ID
from odoo.addons.baseer_reports_menu.archive_import import _execution_values, import_report_executions
from odoo.exceptions import AccessError
from odoo.tools import SQL, config


HERITAGE_MODULES = frozenset((
    "baseer_arabic_ui", "baseer_cash_categories", "eh_account_base", "eh_account_dynamic_reports",
))
ARCHIVE_MODEL = "baseer.report.execution.archive"
ARCHIVE_FILE_MODEL = "baseer.report.execution.archive.file"
EXECUTION_MODEL = "eh.account.report.execution"
CASH_GROUP = "baseer_cash_report.group_cash_report_reader"
ARCHIVE_GROUP = "baseer_reports_menu.group_report_archive_reader"
ZATCA_MODULES = ("account_edi", "l10n_sa_edi", "l10n_sa_edi_pos", "baseer_zatca_pos_scope")
START = date(2026, 12, 1)
END = date(2026, 12, 8)


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def digest(value):
    return sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()


def begin_read_only(env):
    env.cr.rollback()
    env.invalidate_all(flush=False)
    env.cr.execute("SET TRANSACTION READ ONLY")


def module_states(env):
    return {record.name: (record.state, record.latest_version) for record in env["ir.module.module"].search([])}


def validate_retirement(env, modules):
    require(not any(state in ("to install", "to upgrade", "to remove") for state, _ in modules.values()),
            "An Odoo module operation is pending")
    require(modules.get("baseer_cash_report") == ("installed", "19.0.1.0.1"),
            "The reviewed replacement cash viewer must already be installed")
    require(all(modules.get(module, (None,))[0] == "installed" for module in HERITAGE_MODULES),
            "The four Heritage retirement modules must all be installed")
    heritage = env["ir.module.module"].search([("name", "=", "eh_account_base")])
    removal = frozenset((heritage | heritage.downstream_dependencies()).mapped("name"))
    require(removal == HERITAGE_MODULES, f"Unexpected Odoo removal closure: {sorted(removal)}")
    return heritage


def review_legacy_state(env):
    for model, columns in (
        ("account.move", ("eh_sealed", "eh_legacy_unverified_seal")),
        ("ir.attachment", ("eh_legacy_unverified_legal_pdf",)),
    ):
        for field in columns:
            require(not env[model].with_context(active_test=False).search_count([(field, "=", True)], limit=1),
                    f"Protected Heritage data remains on {model}.{field}")
    for model in (
        "eh.account.legacy.seal.reversal", "eh.account.report.annotation",
        "eh.account.report.saved_view", "eh.noncash.transaction",
    ):
        require(not env[model].with_context(active_test=False).search_count([], limit=1),
                f"Unarchived Heritage records remain in {model}")

    folds = env["eh.account.report.fold.state"].search_read(
        [], ["user_id", "report_code", "line_id", "is_unfolded"], order="id", load=None,
    )
    tags = env["ir.model.data"].search([
        ("module", "in", sorted(HERITAGE_MODULES)), ("model", "=", "account.account.tag"),
    ], order="id")
    accounts = env["account.account"].with_context(active_test=False).search([
        ("tag_ids", "in", tags.mapped("res_id")),
    ], order="id")
    tag_ids = set(tags.mapped("res_id"))
    return {
        "fold_preferences": folds,
        "tags": [(tag.complete_name, tag.res_id) for tag in tags],
        "account_tag_memberships": [(account.id, sorted(tag_ids.intersection(account.tag_ids.ids)))
                                    for account in accounts],
    }


def attachment_digest(attachment):
    """Check the protected bytes without asking to generate or send a document."""
    require(attachment.type == "binary", f"Attachment {attachment.id} is not a stored binary")
    checksum = sha256()
    size = 0
    if attachment.store_fname:
        require(re.fullmatch(r"[0-9a-f]{2}/[0-9a-f]{40}", attachment.store_fname),
                f"Unexpected filestore path on attachment {attachment.id}")
        with Path(attachment._full_path(attachment.store_fname)).open("rb") as stream:
            while chunk := stream.read(1024 * 1024):
                checksum.update(chunk)
                size += len(chunk)
    else:
        raw = attachment.raw or b""
        checksum.update(raw)
        size = len(raw)
    require(size == attachment.file_size and size > 0, f"Attachment size mismatch for {attachment.id}")
    return size, checksum.hexdigest()


def fields_signature(env, table, columns):
    """Return bounded SQL fingerprints over all rows in a fixed protected table."""
    identifiers = SQL(", ").join(SQL.identifier(name) for name in columns)
    env.cr.execute(SQL(
        "SELECT count(*), sum(hashtextextended(jsonb_build_array(%s)::text, 0)::numeric) FROM %s",
        identifiers, SQL.identifier(table),
    ))
    return env.cr.fetchone()


def accounting_proof(env):
    fields = {
        "account_move": (
            "id", "company_id", "journal_id", "date", "state", "move_type", "name",
            "amount_total", "amount_residual", "secure_sequence_number", "inalterable_hash",
        ),
        "account_move_line": (
            "id", "move_id", "company_id", "account_id", "partner_id", "date",
            "debit", "credit", "balance", "amount_currency", "amount_residual", "full_reconcile_id",
        ),
        "account_payment": ("id", "move_id", "company_id", "journal_id", "state", "date", "amount"),
        "account_bank_statement": ("id", "company_id", "journal_id", "date", "balance_start", "balance_end_real"),
        "account_bank_statement_line": ("id", "move_id", "statement_id", "amount", "amount_currency"),
        "account_partial_reconcile": ("id", "debit_move_id", "credit_move_id", "amount", "full_reconcile_id"),
        "account_full_reconcile": ("id",),
        "account_journal": ("id", "company_id", "type", "restrict_mode_hash_table"),
        "res_company": ("id", "fiscalyear_lock_date", "tax_lock_date", "hard_lock_date", "sale_lock_date", "purchase_lock_date"),
        "pos_order": ("id", "company_id", "session_id", "state", "account_move", "amount_total", "amount_tax", "amount_paid"),
        "pos_payment": ("id", "pos_order_id", "payment_method_id", "amount", "payment_date"),
        "pos_session": ("id", "config_id", "state", "start_at", "stop_at", "move_id"),
    }
    if "account.edi.document" in env:
        fields["account_edi_document"] = (
            "id", "move_id", "edi_format_id", "state", "attachment_id", "blocking_level", "error",
        )
        fields["account_move"] += ("edi_state",)
    if "l10n_sa_uuid" in env["account.move"]._fields:
        fields["account_move"] += ("l10n_sa_uuid", "l10n_sa_chain_index", "l10n_sa_invoice_signature",
                                   "l10n_sa_edi_chain_head_id")
        fields["account_journal"] += ("l10n_sa_latest_submission_hash", "l10n_sa_chain_sequence_id")

    proof = {table: fields_signature(env, table, columns) for table, columns in fields.items()}
    if "l10n_sa_chain_sequence_id" in env["account.journal"]._fields:
        sequence_ids = env["account.journal"].with_context(active_test=False).search([
            ("l10n_sa_chain_sequence_id", "!=", False),
        ]).mapped("l10n_sa_chain_sequence_id").ids
        # Reading the database sequence's current value never advances it.
        sequences = []
        for sequence in env["ir.sequence"].browse(sorted(sequence_ids)):
            sequences.append((sequence.id, sequence.number_next_actual, [
                (row.id, row.number_next_actual) for row in sequence.date_range_ids.sorted("id")
            ]))
        proof["saudi_chain_sequences"] = sequences

    # Include EDI-linked artifacts and existing customer invoice XML/PDF.
    edi_links = SQL("")
    if "account.edi.document" in env:
        edi_links = SQL("OR EXISTS (SELECT 1 FROM account_edi_document edi WHERE edi.attachment_id = a.id)")
    env.cr.execute(SQL("""
        SELECT a.id
          FROM ir_attachment a
         WHERE (a.res_model = 'account.move' AND a.type = 'binary'
                AND (a.mimetype IN ('application/pdf', 'application/xml', 'text/xml')
                     OR a.name ILIKE '%%.xml' OR a.name ILIKE '%%.pdf')
                AND EXISTS (SELECT 1 FROM account_move m
                            WHERE m.id = a.res_id AND m.move_type IN ('out_invoice', 'out_refund')))
         %s
         ORDER BY a.id
        """, edi_links))
    ids = [row[0] for row in env.cr.fetchall()]
    attachments = env["ir.attachment"].with_context(bin_size=False, skip_res_field_check=True)
    files = sha256()
    for attachment_id in ids:
        attachment = attachments.browse(attachment_id)
        files.update(digest((attachment.id, attachment.res_model, attachment.res_id, attachment.res_field,
                             attachment.checksum, attachment_digest(attachment))).encode())
    proof["invoice_and_edi_files"] = (len(ids), files.hexdigest())
    return proof


def archive_proof(env, *, check_source=False):
    archives = env[ARCHIVE_MODEL].with_context(active_test=False).search([], order="source_id")
    attachment_model = env["ir.attachment"].with_context(bin_size=False, skip_res_field_check=True)
    attachments = attachment_model.search([
        ("res_model", "=", ARCHIVE_FILE_MODEL), ("res_id", "in", archives.file_ids.ids),
    ]).grouped("res_id")
    target_by_source = {}
    evidence = {}
    for archive in archives:
        company_ids = sorted(archive.company_ids.ids)
        values = archive.read([
            "name", "report_code", "state", "executed_at", "executed_by_id", "result_format",
            "duration_ms", "row_count", "move_version", "options_snapshot", "options_hash",
            "result_hash", "error_message", "source_payload_hash", "source_reused_id", "company_scope_size",
        ], load=None)[0]
        files = {}
        for archived_file in archive.file_ids:
            stored = attachments.get(archived_file.id)
            require(stored is not None and len(stored) == 1 and stored.res_field == "data"
                    and not stored.public and not stored.access_token,
                    f"Archive file {archived_file.id} does not have one private backing attachment")
            size, checksum = attachment_digest(stored)
            require((size, checksum) == (archived_file.file_size, archived_file.sha256),
                    f"Archive file {archived_file.id} does not match its preserved bytes")
            files[archived_file.source_id] = (archived_file.id, archived_file.name, archived_file.kind, size, checksum)
            target_by_source[archived_file.source_id] = (archive.source_id, size, checksum)
        evidence[archive.source_id] = (values, company_ids, files)

    if check_source:
        sources = env[EXECUTION_MODEL].with_context(active_test=False).search([], order="id")
        for source in sources:
            require(source.state != "running", f"Heritage execution {source.id} is still running")
            target = evidence.get(source.id)
            require(target is not None, f"Heritage execution {source.id} is not archived")
            values, companies, _files = target
            expected = _execution_values(source)
            expected.pop("source_id")
            expected["source_payload_hash"] = source.payload_hash
            require(all(values[field] == value for field, value in expected.items())
                    and companies == sorted(source.company_ids.ids),
                    f"Archived Heritage execution {source.id} differs from source")
        for original in attachment_model.search([("res_model", "=", EXECUTION_MODEL)], order="id"):
            size, checksum = attachment_digest(original)
            require(target_by_source.get(original.id) == (original.res_id, size, checksum),
                    f"Heritage attachment {original.id} has no identical archived copy")

    action = env.ref("baseer_reports_menu.action_report_execution_archive")
    require(action.res_model == ARCHIVE_MODEL, "The native report archive action is unavailable")
    return evidence


def matching_readers(env, *group_xmlids):
    group_ids = [env.ref(xmlid).id for xmlid in group_xmlids]
    return env["res.users"].search([
        ("id", "!=", SUPERUSER_ID), ("active", "=", True), ("share", "=", False),
        ("all_group_ids", "in", group_ids),
    ], order="id")


def archive_reader_scope(env):
    permissions = {}
    for reader in matching_readers(env, ARCHIVE_GROUP):
        allowed = reader.company_ids.filtered("active").ids
        archive = env[ARCHIVE_MODEL].with_user(reader).with_context(allowed_company_ids=allowed)
        scope = archive.search([], order="id")
        files = archive.env[ARCHIVE_FILE_MODEL].search([], order="id")
        require(all(row.scope_accessible for row in scope)
                and all(row.archive_id.id in scope.ids for row in files),
                f"Report archive scope proof failed for reader {reader.id}")
        permissions[reader.id] = (scope.ids, files.ids)
    for name in ("rule_report_archive_company_scope", "rule_report_archive_file_company_scope"):
        rule = env.ref(f"baseer_reports_menu.{name}")
        require(rule.active, f"The native report archive rule {name} is disabled")
        permissions[name] = rule.domain_force
    return permissions


def cash_reader_scope(env):
    permissions = {}
    for reader in matching_readers(env, CASH_GROUP):
        viewer = env["baseer.cash.report.viewer"].with_user(reader).with_context(lang="en_US")
        try:
            boot = viewer.bootstrap()
        except AccessError:
            permissions[reader.id] = ()
        else:
            permissions[reader.id] = tuple(sorted(company["id"] for company in boot["companies"]))
    require(any(permissions.values()), "No authorized replacement cash viewer exists")
    return permissions


def report_proof(env, companies, viewers):
    result = {}
    month = START.strftime("%Y-%m")
    accountants = matching_readers(
        env, "account.group_account_readonly", "account.group_account_user", "account.group_account_manager",
    )
    for company in companies:
        candidates = [reader_id for reader_id, allowed in viewers.items() if company.id in allowed]
        require(candidates, f"No authorized cash viewer can inspect company {company.id}")
        scope = {"allowed_company_ids": [company.id], "lang": "en_US"}
        viewer = env["baseer.cash.report.viewer"].with_user(candidates[0]).with_context(**scope)
        options = {"company_id": company.id, "months": [month], "include_tax": True}
        cash = viewer.load_report(options)["meta"]
        require(cash["exact_totals"]["balance_check"] == "0.00",
                f"Cash movement failed balance control for company {company.id}")
        drill_ids = ()
        if cash["exact_totals"]["actual_net_movement"] != "0.00":
            action = viewer.drill_report(options, "baseer-total-actual_net_movement", "month_" + month.replace("-", "_"))
            require(action["res_model"] == "account.move.line", "The cash drill-down is not a journal item action")
            lines = viewer.env["account.move.line"].search(action["domain"])
            require(lines and all(line.company_id.id == company.id for line in lines),
                    f"Cash drill-down was empty or exceeded company {company.id}")
            drill_ids = tuple(sorted(lines.ids))

        flow = env["baseer.report.engine"].with_user(candidates[0]).with_context(**scope).get_report("cash_flow", {
            "preset": "custom", "date_from": START.isoformat(), "date_to": END.isoformat(),
            "as_of": END.isoformat(), "posted_only": True, "hide_zero": False,
            "comparison": 0, "comparison_unit": "month", "journal_ids": [], "analytic_account_ids": [],
        })
        rows = [(row["code"], [cell.get("value") for cell in row.get("amounts", [])]) for row in flow["lines"]]
        require({"beginning", "net", "closing"} <= {code for code, amounts in rows if amounts},
                f"The approved cash flow report is incomplete for company {company.id}")
        filters = {
            "company_id": company.id,
            "period": {"kind": "custom", "date_from": START.isoformat(), "date_to": END.isoformat()},
            "comparison": {"kind": "none"}, "journal_ids": [],
        }
        pnl = None
        pnl_reader_id = None
        for reader in accountants.filtered(lambda user: company in user.company_ids):
            try:
                dashboard = env["baseer.financial.dashboard.report"].with_user(reader).with_context(**scope)
                pnl = dashboard.get_dashboard_report(filters)
            except AccessError:
                continue
            pnl_reader_id = reader.id
            break
        result[company.id] = {
            "approved_cash_flow": digest(rows),
            "financial_dashboard": None if pnl is None else digest({field: pnl[field] for field in (
                "period", "recognition_basis", "sections", "gross_profit", "net_profit", "rows", "reconciliation",
            )}),
            "financial_dashboard_reader": pnl_reader_id,
            "cash_movement": digest((cash["exact_totals"], cash["exact_rows"], cash["month_exact_totals"], drill_ids)),
            "journal_items": len(drill_ids),
        }
    require(result, "No operational SAR companies were available for the report proof")
    require(any(row["financial_dashboard"] for row in result.values()),
            "No existing accounting user can open the financial dashboard in the report scope")
    return result


def retire(env):
    target = os.environ.get("BASEER_HERITAGE_DATABASE", "")
    require(target == env.cr.dbname and (
        target == "baseer_prod" or target == "baseer_heritage_cutover_lab"
        or re.fullmatch(r"baseer_qa_[a-z0-9_]+", target)
    ), "The authenticated shell database differs from the authorized retirement target")
    require(env.su and not config["http_enable"] and not config["workers"] and not config["max_cron_threads"],
            "Heritage retirement requires the quiescent protected Odoo shell")

    begin_read_only(env)
    states_before = module_states(env)
    heritage = validate_retirement(env, states_before)
    if target == "baseer_prod":
        require(all(states_before.get(module, (None,))[0] == "installed" for module in ZATCA_MODULES)
                and "account.edi.document" in env and "l10n_sa_uuid" in env["account.move"]._fields,
                "The expected production ZATCA accounting models are unavailable")
    legacy = review_legacy_state(env)
    archive_before = archive_proof(env)
    cash_acl_before = cash_reader_scope(env)
    sar_companies = env["res.company"].search([("active", "=", True), ("currency_id.name", "=", "SAR")], order="id")
    companies = sar_companies.filtered(lambda company: env["account.move"].search_count([
        ("company_id", "=", company.id), ("state", "=", "posted"), ("date", "<=", END),
    ], limit=1))
    if not companies and target.startswith("baseer_qa_"):
        # A dry QA fixture still has to exercise the actual report paths.
        companies = sar_companies.filtered(lambda company: any(company.id in allowed for allowed in cash_acl_before.values()))
    company_ids = companies.ids
    reports_before = report_proof(env, companies, cash_acl_before)
    accounting_before = accounting_proof(env)
    print(json.dumps({"heritage_legacy_preferences": legacy}, default=str, sort_keys=True), flush=True)

    env.cr.rollback()
    # Source report runs can arrive after the last archive release. Copy them
    # under the same stopped service and recovery pair as the removal.
    import_report_executions(env)
    archive_complete = archive_proof(env, check_source=True)
    require(all(archive_complete.get(key) == row for key, row in archive_before.items()),
            "The final Heritage archive catch-up altered earlier evidence")
    archive_acl_before = archive_reader_scope(env)
    heritage.button_immediate_uninstall()

    begin_read_only(env)
    states_after = module_states(env)
    require(all(states_after.get(module, (None,))[0] == "uninstalled" for module in HERITAGE_MODULES),
            "The four approved Heritage modules were not fully removed")
    require({name: state for name, state in states_after.items() if name not in HERITAGE_MODULES}
            == {name: state for name, state in states_before.items() if name not in HERITAGE_MODULES},
            "An unrelated module changed state or version")
    require(env.ref("baseer_report_engine.action_cash_flow"), "The approved cash flow action is unavailable")
    require(archive_proof(env) == archive_complete, "Evidence in the native report archive changed")
    require(archive_reader_scope(env) == archive_acl_before, "Native report archive access changed")
    require(cash_reader_scope(env) == cash_acl_before, "Replacement cash reader access changed")
    reports_after = report_proof(env, env["res.company"].browse(company_ids), cash_acl_before)
    require(reports_after == reports_before, "Approved financial report values or drill-down source records changed")
    accounting_after = accounting_proof(env)
    differences = sorted(key for key in accounting_before if accounting_before[key] != accounting_after.get(key))
    require(accounting_after == accounting_before, f"Protected accounting evidence changed: {differences}")
    print(json.dumps({
        "heritage_retirement": {
            "removed_modules": sorted(HERITAGE_MODULES), "financial_period": [str(START), str(END)],
            "company_reports": reports_after, "native_cash_readers": len(cash_acl_before),
            "archive_executions": len(archive_complete),
            "archive_files": sum(len(row[2]) for row in archive_complete.values()),
            "archived_at_cutover": len(archive_complete) - len(archive_before),
            "accounting_and_edi": accounting_after,
            "zatca_modules": {module: states_after.get(module) for module in ZATCA_MODULES},
        },
    }, default=str, sort_keys=True), flush=True)
    env.cr.rollback()
    print("HERITAGE_RETIREMENT=GO", flush=True)


retire(env)
