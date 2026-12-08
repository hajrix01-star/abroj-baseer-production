from ast import literal_eval
from base64 import b64decode, b64encode
from hashlib import sha256
from unittest import SkipTest

from odoo import Command
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import HttpCase, tagged

from ..archive_import import import_report_executions


@tagged("post_install", "-at_install")
class TestReportExecutionArchive(HttpCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        cls.other_company = cls.env["res.company"].create({"name": "Second archive company"})
        cls.companies = cls.company | cls.other_company
        cls.archive_model = cls.env["baseer.report.execution.archive"]
        cls.file_model = cls.env["baseer.report.execution.archive.file"]
        cls.reader = cls._make_user("archive_reader", "baseer_reports_menu.group_report_archive_reader")
        cls.manager = cls._make_user("archive_account_manager", "account.group_account_manager")
        cls.archive = cls.archive_model.create({
            "source_id": 87351,
            "name": "Historical cash movement",
            "report_code": "baseer_cash_categories",
            "executed_at": "2023-01-01 09:00:00",
            "state": "done",
            "result_format": "pdf",
            "options_snapshot": "{}",
            "company_ids": [Command.set(cls.companies.ids)],
            "company_scope_size": 2,
        })
        cls.file = cls.file_model.create({
            "archive_id": cls.archive.id,
            "source_id": 87621,
            "name": "test-payload.bin",
            "kind": "payload",
            "sha256": sha256(b"original bytes").hexdigest(),
            "file_size": len(b"original bytes"),
            "data": b64encode(b"original bytes"),
        })
        cls.attachment = cls.env["ir.attachment"].search([
            ("res_model", "=", cls.file_model._name), ("res_id", "=", cls.file.id), ("res_field", "=", "data"),
        ])

    @classmethod
    def _make_user(cls, login, xml_id):
        return cls.env["res.users"].with_context(no_reset_password=True).create({
            "name": login,
            "login": login,
            "company_id": cls.company.id,
            "company_ids": [Command.set(cls.companies.ids)],
            "group_ids": [Command.set([
                cls.env.ref("base.group_user").id, cls.env.ref("account.group_account_readonly").id,
                cls.env.ref(xml_id).id,
            ])],
        })

    def test_archived_history_and_binary_require_grant_and_all_companies(self):
        model = self.archive_model.with_user(self.reader)
        scoped = model.with_context(allowed_company_ids=self.companies.ids)
        partial = model.with_context(allowed_company_ids=self.company.ids)
        self.assertIn(self.archive.id, scoped.search([("source_id", "=", 87351)]).ids)
        self.assertFalse(partial.search([("source_id", "=", 87351)]))
        with self.assertRaises(AccessError):
            partial.browse(self.archive.id).read(["name"])
        with self.assertRaises(AccessError):
            self.archive.with_user(self.manager).with_context(allowed_company_ids=self.companies.ids).read(["name"])

        self.assertFalse(self.attachment.public)
        self.assertFalse(self.attachment.access_token)
        self.assertFalse(self.archive.has_original_output)
        full_binary = scoped.env["ir.binary"]
        record = full_binary._find_record(res_model=self.file_model._name, res_id=self.file.id, field="data")
        self.assertEqual(b64decode(record.data), b"original bytes")
        attachment = full_binary._find_record(res_model="ir.attachment", res_id=self.attachment.id)
        self.assertEqual(attachment.raw, b"original bytes")
        for context in (partial.env, scoped.with_user(self.manager).env):
            with self.assertRaises(AccessError):
                context["ir.binary"]._find_record(res_model=self.file_model._name, res_id=self.file.id, field="data")
            with self.assertRaises(AccessError):
                context["ir.binary"]._find_record(res_model="ir.attachment", res_id=self.attachment.id)

    def test_browser_download_checks_current_companies_on_both_native_urls(self):
        urls = [
            f"/web/content/{self.file_model._name}/{self.file.id}/data?download=1",
            f"/web/content/{self.attachment.id}?download=1",
        ]
        authorized = "-".join(map(str, self.companies.ids))
        self.authenticate(self.reader.login, "synthetic")
        for url in urls:
            response = self.url_open(url, cookies={"cids": authorized})
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.content, b"original bytes")
            self.assertIn(self.url_open(url, cookies={"cids": str(self.company.id)}).status_code, (403, 404))
            self.assertIn(self.url_open(url, cookies={"cids": authorized + "-999999999"}).status_code, (403, 404))
        self.authenticate(self.manager.login, "synthetic")
        for url in urls:
            self.assertIn(self.url_open(url, cookies={"cids": authorized}).status_code, (403, 404))

    def test_archive_is_read_only_and_never_opens_a_reduced_company_scope(self):
        record = self.archive.with_user(self.reader).with_context(allowed_company_ids=self.companies.ids)
        with self.assertRaises(AccessError):
            record.write({"name": "modified"})
        with self.assertRaises(AccessError):
            record.unlink()
        with self.assertRaises(AccessError):
            self.file.with_user(self.reader).write({"name": "modified"})
        self.archive.write({"company_ids": [Command.set(self.company.ids)]})
        self.assertFalse(record.search([("id", "=", self.archive.id)]))
        with self.assertRaises(AccessError):
            record.read(["name"])

    def test_import_copies_exact_data_once_and_refuses_a_mismatch(self):
        if "eh.account.report.execution" not in self.env:
            raise SkipTest("Migration source is only installed on the Heritage rehearsal database.")
        from odoo.addons.eh_account_base.tools.payload_codec import compress_payload

        source = self.env["eh.account.report.execution"].start_execution(
            "baseer_cash_categories", "Existing cash movement",
            {"month": "2026-11", "company_ids": self.companies.ids}, self.companies.ids,
        )
        payload = compress_payload({"lines": ["original"]})
        source.complete_execution(row_count=1, result_payload=payload)
        other = self.env["eh.account.report.execution"].start_execution(
            "analytic_balance", "Existing other report", {"company_ids": self.company.ids}, self.company.ids,
        )
        other.complete_execution(row_count=1, result_payload=payload)
        codes = ("baseer_cash_categories",)
        first = import_report_executions(self.env, codes)
        second = import_report_executions(self.env, codes)
        self.assertEqual(first, second)
        target = self.archive_model.search([("source_id", "=", source.id)])
        self.assertEqual(len(target), 1)
        self.assertEqual(target.options_snapshot, source.options_snapshot)
        self.assertEqual(target.company_ids, source.company_ids)
        self.assertEqual(target.executed_at, source.executed_at)
        self.assertEqual(target.row_count, 1)
        self.assertEqual(target.file_ids.kind, "payload")
        self.assertEqual(target.file_ids.sha256, sha256(payload).hexdigest())
        self.assertEqual(target.file_ids.data, b64encode(payload))
        self.assertFalse(self.archive_model.search([("source_id", "=", other.id)]))
        import_report_executions(self.env)
        whole_archive = self.archive_model.search([("source_id", "in", [source.id, other.id])])
        self.assertEqual(set(whole_archive.mapped("report_code")), {"baseer_cash_categories", "analytic_balance"})
        self.assertEqual(len(whole_archive.file_ids), 2)
        self.assertEqual(literal_eval(self.env.ref("baseer_reports_menu.action_report_execution_archive").domain), [])
        target.file_ids.write({"data": b64encode(b"damaged")})
        with self.assertRaises(ValidationError):
            import_report_executions(self.env, codes)

    def test_import_hides_evidence_when_the_original_company_scope_was_reduced(self):
        if "eh.account.report.execution" not in self.env:
            raise SkipTest("Migration source is only installed on the Heritage rehearsal database.")
        source = self.env["eh.account.report.execution"].start_execution(
            "baseer_cash_categories", "Prior multi-company report",
            {"company_ids": self.companies.ids}, self.company.ids,
        )
        source.complete_execution(row_count=1)
        import_report_executions(self.env, ("baseer_cash_categories",))
        target = self.archive_model.search([("source_id", "=", source.id)])
        self.assertEqual(target.company_scope_size, 0)
        with self.assertRaises(AccessError):
            target.with_user(self.reader).with_context(allowed_company_ids=self.companies.ids).read(["name"])

    def test_archive_restores_only_missing_inactive_company_links(self):
        if "eh.account.report.execution" not in self.env:
            raise SkipTest("Migration source is only installed on the Heritage rehearsal database.")
        source = self.env["eh.account.report.execution"].start_execution(
            "profit_and_loss", "Prior two-company report", {"company_ids": self.companies.ids}, self.companies.ids,
        )
        source.complete_execution(row_count=1)
        import_report_executions(self.env)
        target = self.archive_model.search([("source_id", "=", source.id)])
        target.write({"company_scope_size": 0, "company_ids": [Command.set(self.company.ids)]})
        self.other_company.active = False

        import_report_executions(self.env)
        self.assertEqual(target.company_scope_size, 2)
        self.assertEqual(target.with_context(active_test=False).company_ids, self.companies)
        self.assertEqual(self.archive_model.search_count([("source_id", "=", source.id)]), 1)
        restricted = target.with_user(self.reader).with_context(allowed_company_ids=self.company.ids)
        with self.assertRaises(AccessError):
            restricted.read(["name"])
        self.authenticate(self.reader.login, "synthetic")
        response = self.url_open(
            f"/web/content/{self.file_model._name}/{self.file.id}/data?download=1",
            cookies={"cids": "-".join(map(str, self.companies.ids))},
        )
        self.assertIn(response.status_code, (403, 404))
