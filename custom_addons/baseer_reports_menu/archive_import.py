"""One-time translator for Heritage evidence. Native report reads never use it."""

from base64 import b64decode, b64encode
from hashlib import sha1, sha256
import json

from odoo import Command
from odoo.exceptions import AccessError, ValidationError


_LEGACY_EXECUTION = "eh.account.report.execution"
_ARCHIVE_EXECUTION = "baseer.report.execution.archive"
_ARCHIVE_FILE = "baseer.report.execution.archive.file"
_BATCH_SIZE = 100
_EXPORT_MIME = {
    "pdf": "application/pdf",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
}
_SOURCE_FIELDS = {
    "name": "name",
    "report_code": "report_code",
    "executed_at": "executed_at",
    "state": "state",
    "result_format": "result_format",
    "duration_ms": "duration_ms",
    "row_count": "row_count",
    "move_version": "move_version_at_start",
    "options_snapshot": "options_snapshot",
    "options_hash": "options_hash",
    "result_hash": "result_hash",
    "error_message": "error_message",
}


def _execution_values(source):
    values = {target: source[original] for target, original in _SOURCE_FIELDS.items()}
    return {
        **values,
        "source_id": source.id,
        "executed_by_id": source.executed_by.id or False,
        "source_reused_id": source.served_from_execution_id.id or 0,
        "company_scope_size": _verified_scope_size(source),
    }


def _verified_scope_size(source):
    try:
        snapshot = json.loads(source.options_snapshot)
    except (TypeError, ValueError):
        return 0
    original = snapshot.get("company_ids") if isinstance(snapshot, dict) else None
    if not isinstance(original, list) or not original or any(type(company) is not int or company < 1 for company in original):
        return 0
    current = set(source.company_ids.ids)
    canonical_key = ",".join(map(str, sorted(current)))
    return len(current) if set(original) == current and source.company_ids_key == canonical_key else 0


def _archive_file(archive, source, original, existing, model):
    raw = original.raw or b""
    if original.type != "binary" or len(raw) != original.file_size or not original.checksum:
        raise ValidationError(f"Historical file {original.id} has no complete readable binary.")
    if not raw or sha1(raw).hexdigest() != original.checksum:
        raise ValidationError(f"Historical file {original.id} does not match its stored checksum.")
    digest = sha256(raw).hexdigest()
    if original.res_field == "result_payload":
        if source.payload_hash and digest != source.payload_hash:
            raise ValidationError(f"Historical payload {original.id} does not match the execution digest.")
        kind = "payload"
    elif original.mimetype == _EXPORT_MIME.get(source.result_format) and digest == source.result_hash:
        kind = "output"
    else:
        kind = "other"

    values = {
        "archive_id": archive.id,
        "source_id": original.id,
        "name": original.name,
        "kind": kind,
        "sha256": digest,
        "file_size": len(raw),
    }
    if existing:
        if existing.archive_id != archive or any(
            existing[key] != value for key, value in values.items() if key != "archive_id"
        ):
            raise ValidationError(f"Archived file {original.id} no longer matches its source metadata.")
        if sha256(b64decode(existing.data or b"")).hexdigest() != digest:
            raise ValidationError(f"Archived file {original.id} no longer matches its source bytes.")
    else:
        archived_file = model.create({**values, "data": b64encode(raw)})
        if sha256(b64decode(archived_file.data or b"")).hexdigest() != digest:
            raise ValidationError(f"Historical file {original.id} was not stored with its original bytes.")


def import_report_executions(env, report_codes=None):
    """Copy finalized Heritage runs and binaries, optionally for selected report codes."""
    if not env.su:
        raise AccessError("Only an authorized server-side migration can import report evidence.")
    counts = {"executions": 0, "files": 0}
    if _LEGACY_EXECUTION not in env:
        if env["ir.module.module"].search_count([
            ("name", "=", "eh_account_base"), ("state", "in", ("installed", "to upgrade")),
        ]):
            raise ValidationError("The installed Heritage report audit model is unavailable to the archive migration.")
        return counts
    if report_codes is not None and (not isinstance(report_codes, (tuple, list)) or not report_codes or any(
        not isinstance(code, str) or not code for code in report_codes
    )):
        raise ValidationError("Explicit report codes are required for this migration.")

    source_model = env[_LEGACY_EXECUTION].with_context(bin_size=False, active_test=False)
    attachment_model = env["ir.attachment"].with_context(bin_size=False, skip_res_field_check=True)
    execution_model = env[_ARCHIVE_EXECUTION].with_context(active_test=False)
    file_model = env[_ARCHIVE_FILE].with_context(bin_size=False)
    domain = [("report_code", "in", list(report_codes))] if report_codes is not None else []
    last_id = 0
    while sources := source_model.search([*domain, ("id", ">", last_id)], order="id", limit=_BATCH_SIZE):
        last_id = sources[-1].id
        originals = attachment_model.search([
            ("res_model", "=", _LEGACY_EXECUTION), ("res_id", "in", sources.ids),
        ])
        by_execution = originals.grouped("res_id")
        archives = {record.source_id: record for record in execution_model.search([("source_id", "in", sources.ids)])}
        files = {record.source_id: record for record in file_model.search([("source_id", "in", originals.ids)])}
        for source in sources:
            if source.state == "running":
                raise ValidationError(f"Heritage execution {source.id} is still running.")
            values = _execution_values(source)
            archive = archives.get(source.id)
            if archive:
                original_companies = set(source.company_ids.ids)
                archived_companies = set(archive.company_ids.ids)
                same_scope = (
                    archive.company_scope_size == values["company_scope_size"]
                    and archived_companies == original_companies
                )
                inactive_companies = set(source.company_ids.filtered(lambda company: not company.active).ids)
                recover_inactive_scope = (
                    archive.company_scope_size == 0 and values["company_scope_size"] > 0
                    and archived_companies < original_companies
                    and original_companies - archived_companies <= inactive_companies
                )
                if (
                    (archive.executed_by_id.id or False) != values["executed_by_id"]
                    or any(archive[key] != value for key, value in values.items()
                           if key not in ("executed_by_id", "company_scope_size"))
                    or not (same_scope or recover_inactive_scope)
                    or source.payload_hash and archive.source_payload_hash != source.payload_hash
                ):
                    raise ValidationError(f"Archived execution {source.id} no longer matches its source.")
                if recover_inactive_scope:
                    archive.write({
                        "company_ids": [Command.set(source.company_ids.ids)],
                        "company_scope_size": values["company_scope_size"],
                    })
            else:
                archive = execution_model.create({
                    **values,
                    "company_ids": [Command.set(source.company_ids.ids)],
                    "source_payload_hash": source.payload_hash,
                })
            counts["executions"] += 1
            for original in by_execution.get(source.id, ()):
                _archive_file(archive, source, original, files.get(original.id), file_model)
                counts["files"] += 1
    return counts
