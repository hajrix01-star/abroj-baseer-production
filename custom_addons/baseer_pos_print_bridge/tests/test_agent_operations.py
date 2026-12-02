import base64
import hashlib
import json
import struct
from datetime import timedelta
from unittest.mock import MagicMock, patch

from odoo import Command, fields
from odoo.exceptions import UserError, ValidationError
from odoo.tests.common import TransactionCase, tagged

from ..controllers import agent_api


@tagged('post_install', '-at_install')
class TestBaseerAgentOperations(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        cls.config = cls.env['pos.config'].create({'name': 'Agent status QA'})
        cls.agent = cls.env['baseer.print.agent'].create({
            'name': 'Agent operations Windows',
            'device_uid': 'agent-operations-windows-0001',
            'allowed_company_ids': [Command.set([cls.company.id])],
        })
        cls.agent.with_context(baseer_print_internal=True).write({'agent_version': '1.4.6'})
        cls.printer = cls.env['baseer.print.printer'].with_context(baseer_print_discovery=True).create({
            'name': 'Agent operations printer',
            'agent_id': cls.agent.id,
            'machine_identifier': 'AGENT-OPERATIONS-PRINTER',
            'allowed_company_ids': [Command.set([cls.company.id])],
            'active': True,
        })
        cls.config.write({
            'baseer_direct_print_enabled': True,
            'baseer_receipt_printer_id': cls.printer.id,
        })

    def test_status_is_server_derived_and_has_no_device_secret(self):
        now = fields.Datetime.now()
        self.agent.with_context(baseer_print_internal=True).write({
            'state': 'online', 'last_seen_at': now,
        })
        status = self.env['pos.config'].baseer_agent_status(self.config.id)
        self.assertEqual(status['state'], 'online')
        self.assertTrue(status['configured'])
        self.assertNotIn('token', status)
        self.assertNotIn('printer', status)

        self.agent.with_context(baseer_print_internal=True).write({
            'last_seen_at': now - timedelta(seconds=20),
        })
        self.assertEqual(self.env['pos.config'].baseer_agent_status(self.config.id)['state'], 'stale')

        self.agent.with_context(baseer_print_internal=True).write({
            'last_seen_at': now - timedelta(seconds=31),
        })
        status = self.env['pos.config'].baseer_agent_status(self.config.id)
        self.assertEqual(status['state'], 'offline')
        self.assertTrue(status['repair_uri_allowed'])

    def test_runtime_lease_allows_only_one_active_agent(self):
        """A copied pairing token must never let two agents print together."""
        first_runtime = 'runtime-owner-0001'
        second_runtime = 'runtime-owner-0002'

        self.assertTrue(self.agent._claim_runtime(first_runtime))
        self.assertFalse(self.agent._claim_runtime(second_runtime))
        # Older agents that do not send a runtime ID cannot run beside a
        # current owner either.
        self.assertFalse(self.agent._claim_runtime())

        # Use the same PostgreSQL clock as the lease predicate.  It is fixed
        # at the start of this transaction during a TransactionCase.
        self.env.cr.execute("""
            UPDATE baseer_print_agent
               SET runtime_lease_expires_at = NOW() - INTERVAL '5 minutes'
             WHERE id = %s
        """, [self.agent.id])
        self.assertTrue(self.agent._claim_runtime(second_runtime))
        self.assertFalse(self.agent._heartbeat(runtime_id=first_runtime))
        self.assertTrue(self.agent._heartbeat(runtime_id=second_runtime))

    def test_heartbeat_skips_recent_unchanged_write(self):
        now = fields.Datetime.now()
        self.agent.with_context(baseer_print_internal=True).write({
            'state': 'online', 'last_seen_at': now, 'agent_version': '1.4.6',
        })
        model = type(self.agent)
        original = model.write
        with patch.object(model, 'write', autospec=True, side_effect=original) as write:
            self.assertTrue(self.agent._heartbeat('1.4.6'))
            write.assert_not_called()
            self.agent.with_context(baseer_print_internal=True).write({
                'last_seen_at': now - timedelta(seconds=3),
            })
            write.reset_mock()
            self.assertTrue(self.agent._heartbeat('1.4.6'))
            self.assertEqual(write.call_count, 1)
            write.reset_mock()
            self.assertTrue(self.agent._heartbeat('1.4.7'))
            self.assertEqual(write.call_count, 1)

    def test_runtime_fast_path_and_renewal(self):
        runtime = 'runtime-fast-path-0001'
        self.assertTrue(self.agent._claim_runtime(runtime))
        self.agent.invalidate_recordset(['runtime_instance_id', 'runtime_lease_expires_at'])
        expiry = self.agent.runtime_lease_expires_at
        with self.assertQueryCount(0):
            self.assertTrue(self.agent._claim_runtime(runtime))
        self.assertFalse(self.agent._claim_runtime('runtime-other-owner-0002'))
        self.env.cr.execute("UPDATE baseer_print_agent SET runtime_lease_expires_at = NOW() + INTERVAL '30 seconds' WHERE id = %s", [self.agent.id])
        self.agent.invalidate_recordset(['runtime_lease_expires_at'])
        self.assertTrue(self.agent._claim_runtime(runtime))
        self.assertGreaterEqual(self.agent.runtime_lease_expires_at, expiry)

    def test_poll_contract_and_runtime_errors(self):
        api = agent_api.BaseerPrintAgentApi()
        # The route decorator validates HTTP responses; call the undecorated handler.
        poll = type(api).poll.__wrapped__
        agent = MagicMock()
        agent._heartbeat.return_value = True
        job_model = MagicMock()
        request = MagicMock()
        request.env.__getitem__.return_value = job_model
        body = {'agent_version': '1.4.6', 'runtime_id': 'runtime-fast-path-0001'}
        with patch.object(api, '_body', return_value=body), patch.object(api, '_agent', return_value=agent), \
                patch.object(api, '_response', side_effect=lambda payload, status=200: (payload, status)), \
                patch.object(agent_api, 'request', request):
            job_model._claim_for_agent.return_value = False
            self.assertEqual(poll(api), ({'job': None, 'printers_synced': False, 'next_poll_ms': 3000}, 200))
            job_model._claim_for_agent.return_value = {'id': 17}
            self.assertEqual(poll(api), ({'job': {'id': 17}, 'printers_synced': False, 'next_poll_ms': 1000}, 200))
            agent._heartbeat.return_value = False
            self.assertEqual(poll(api), ({'error': 'agent_already_running'}, 409))
            with patch.object(api, '_agent', return_value=False):
                self.assertEqual(poll(api), ({'error': 'unauthorized'}, 401))
            body['printers'] = 'invalid'
            self.assertEqual(poll(api), ({'error': 'invalid_request'}, 400))

    def test_printer_sync_cache_only_remembers_committed_sync(self):
        api = agent_api.BaseerPrintAgentApi()
        request = MagicMock()
        request.env.cr.dbname = 'test-cache'
        agent = MagicMock(id=987654)
        printer = {'display_name': 'Printer', 'machine_identifier': 'A', 'driver_name': ''}
        callbacks = []
        request.env.cr.postcommit.add.side_effect = callbacks.append
        model = request.env.__getitem__.return_value
        agent_api.PRINTER_SYNC_CACHE.clear()
        try:
            with patch.object(agent_api, 'request', request):
                api._sync_printers_cached(agent, [printer])
                api._sync_printers_cached(agent, [printer])  # No commit yet.
                self.assertEqual(model._sync_from_agent.call_count, 2)
                callbacks[-1]()
                api._sync_printers_cached(agent, [printer])
                self.assertEqual(model._sync_from_agent.call_count, 2)
                api._sync_printers_cached(agent, [dict(printer, display_name='Changed')])
                self.assertEqual(model._sync_from_agent.call_count, 3)
                callbacks[-1]()
                with patch.object(agent_api.time, 'monotonic', return_value=10**12):
                    api._sync_printers_cached(agent, [dict(printer, display_name='Changed')])
                self.assertEqual(model._sync_from_agent.call_count, 4)
        finally:
            agent_api.PRINTER_SYNC_CACHE.clear()

    def test_controlled_release_requires_the_exact_active_runtime(self):
        """Repair may hand over locally, but never force another owner out."""
        current_runtime = 'runtime-current-owner-0001'
        different_runtime = 'runtime-different-owner-0002'
        replacement_runtime = 'runtime-replacement-owner-0003'

        self.assertTrue(self.agent._claim_runtime(current_runtime))
        self.assertFalse(self.agent._release_runtime(different_runtime))
        self.assertFalse(self.agent._claim_runtime(replacement_runtime))

        self.assertTrue(self.agent._release_runtime(current_runtime))
        self.agent.invalidate_recordset(['runtime_instance_id', 'runtime_lease_expires_at'])
        self.assertFalse(self.agent.runtime_instance_id)
        self.assertFalse(self.agent.runtime_lease_expires_at)
        self.assertTrue(self.agent._claim_runtime(replacement_runtime))

    def test_approved_release_is_hashed_and_immutable(self):
        payload = b'QA Windows agent installer artifact'
        release = self.env['baseer.print.agent.release'].create({
            'name': 'QA Windows agent',
            'version': '9.9.9-qa',
            'artifact_filename': 'Baseer.PrintAgent.exe',
            'artifact': base64.b64encode(payload),
        })
        release.action_approve()
        self.assertEqual(release.state, 'approved')
        self.assertEqual(release.artifact_sha256, hashlib.sha256(payload).hexdigest())
        with self.assertRaises(UserError):
            release.write({'artifact': base64.b64encode(b'mutated')})
        self.assertEqual(
            'https://baseer.abroj.sa/downloads/Baseer.PrintAgent.exe',
            release.action_download()['url'],
        )

    def test_approved_release_github_link_is_restricted(self):
        release = self.env['baseer.print.agent.release'].create({
            'version': '9.9.9-github-link',
            'artifact_filename': 'Baseer.PrintAgent.exe',
            'artifact': base64.b64encode(b'installer'),
        })
        release.action_approve()
        url = ('https://github.com/hajrix01-star/abroj-baseer-production/'
               'releases/download/9.9.9/Baseer.PrintAgent.exe')
        release.write({'github_download_url': url})
        self.assertEqual(release.github_download_url, url)
        self.assertEqual(release.action_download()['url'], url)
        self.assertEqual(self.env['baseer.print.agent.release'].auto_update_manifest(), {
            'version': '9.9.9-github-link', 'download_url': url,
            'sha256': hashlib.sha256(b'installer').hexdigest(),
        })
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            release.write({'github_download_url': 'https://example.com/installer.exe'})
        self.assertEqual(release.github_download_url, url)

    def test_last_approved_release_cannot_be_retired(self):
        release = self.env['baseer.print.agent.release'].create({
            'name': 'Permanent QA Windows agent',
            'version': '9.9.9-permanent-qa',
            'artifact_filename': 'Baseer.PrintAgent.exe',
            'artifact': base64.b64encode(b'permanent approved installer'),
        })
        release.action_approve()
        with self.assertRaises(UserError):
            release.action_retire()

        replacement = self.env['baseer.print.agent.release'].create({
            'name': 'Replacement QA Windows agent',
            'version': '9.9.9-replacement-qa',
            'artifact_filename': 'Baseer.PrintAgent.exe',
            'artifact': base64.b64encode(b'replacement approved installer'),
        })
        replacement.action_approve()
        release.action_retire()
        self.assertEqual(release.state, 'retired')
        self.assertEqual(replacement.state, 'approved')

    def test_versioned_user_download_preserves_machine_manifest_and_legacy(self):
        releases = self.env['baseer.print.agent.release'].sudo()
        legacy = releases.create({
            'version': '1.5.15-pairing-test',
            'artifact_filename': 'Baseer.PrintAgent.exe',
            'artifact': base64.b64encode(b'previous pairing installer'),
        })
        legacy.action_approve()
        legacy.write({'approved_at': fields.Datetime.now() - timedelta(days=1)})
        digest = 'dcc183a967686ce3d5a262bfa5d100a02f615e24fed007892d7e6d8c4dd09593'
        releases._register_github_release('1.5.22', digest)
        current = releases.search([('version', '=', '1.5.22')], limit=1)
        fixed = ('https://github.com/hajrix01-star/abroj-baseer-production/'
                 'releases/download/baseer-print-agent-1.5.22/Baseer.PrintAgent.exe')
        named = fixed.replace('Baseer.PrintAgent.exe', 'Baseer.PrintAgent-1.5.22.exe')
        self.assertEqual(current.github_download_url, fixed)
        self.assertEqual(current.user_download_url, named)
        self.assertEqual(current.action_download()['url'], named)
        self.assertEqual(self.config.action_baseer_download_agent()['url'], named)
        self.assertEqual(releases._pilot_update_manifest()['download_url'], fixed)
        self.assertEqual(releases.auto_update_manifest()['download_url'], fixed)
        self.assertEqual(releases._approved_pairing_release(), legacy)
        self.assertEqual(legacy.state, 'approved')
        older = releases.search([('version', '=', '1.5.16')], limit=1)
        if older:
            self.assertEqual(older.user_download_url, older.github_download_url)

    def test_pos_settings_open_the_permanent_download_url(self):
        self.env['baseer.print.agent.release'].search([('catalog_only', '=', True)]).write({'state': 'retired'})
        action = self.config.action_baseer_download_agent()
        self.assertEqual(action, {
            'type': 'ir.actions.act_url',
            'url': 'https://baseer.abroj.sa/downloads/Baseer.PrintAgent.exe',
            'target': 'new',
        })

    def test_reviewed_github_release_is_idempotent_and_keeps_pairing_available(self):
        releases = self.env['baseer.print.agent.release']
        legacy = releases.create({
            'version': '9.9.20-legacy',
            'artifact_filename': 'Baseer.PrintAgent.exe',
            'artifact': base64.b64encode(b'pairing installer'),
        })
        legacy.action_approve()
        digest = hashlib.sha256(b'GitHub installer').hexdigest()
        releases.sudo()._register_github_release('9.9.20', digest)
        releases.sudo()._register_github_release('9.9.20', digest)
        current = releases.search([('version', '=', '9.9.20')])
        self.assertEqual(len(current), 1)
        self.assertFalse(current.artifact)
        self.assertEqual(current.artifact_sha256, digest)
        self.assertEqual(current.state, 'approved')
        self.assertEqual(self.config.action_baseer_download_agent()['url'], current.github_download_url)
        self.assertEqual(releases._approved_pairing_release(), legacy)
        with self.assertRaises(UserError):
            legacy.action_retire()
        with self.assertRaises(ValidationError):
            releases.sudo()._register_github_release('9.9.20', '0' * 64)
        releases.sudo()._register_github_release('9.9.21', digest)
        releases.sudo()._register_github_release('9.9.20', digest)
        self.assertEqual(current.state, 'retired')
        self.assertEqual(legacy.state, 'approved')

    def test_one_click_download_uses_pending_agent_and_one_time_envelope(self):
        release = self.env['baseer.print.agent.release'].create({
            'name': 'Bootstrap QA Windows agent',
            'version': '9.9.10-qa',
            'artifact_filename': 'Baseer.PrintAgent.exe',
            'artifact': base64.b64encode(b'QA Windows agent installer artifact'),
        })
        release.action_approve()
        pending = self.env['baseer.print.agent'].create({
            'name': 'Pending bootstrap computer',
            'device_uid': 'PENDING-bootstrap-agent-0001',
            'allowed_company_ids': [Command.set([self.company.id])],
        })
        action = release.action_download_and_connect(pending)
        self.assertIn('bootstrap_agent_id=%s' % pending.id, action['url'])
        self.assertNotIn('pairing_code', action['url'])
        pairing_code = pending._generate_pairing_code()
        artifact = release._bootstrap_artifact('https://qa.example.test', pairing_code)
        self.assertTrue(artifact.endswith(b'BASEER-BOOTSTRAP-V1'))
        self.assertIn(pairing_code.encode(), artifact)
        envelope_size = struct.unpack('<I', artifact[-len(b'BASEER-BOOTSTRAP-V1') - 4:-len(b'BASEER-BOOTSTRAP-V1')])[0]
        envelope = json.loads(artifact[-len(b'BASEER-BOOTSTRAP-V1') - 4 - envelope_size:-len(b'BASEER-BOOTSTRAP-V1') - 4])
        self.assertEqual(envelope, {
            'ServerUrl': 'https://qa.example.test',
            'PairingCode': pairing_code,
        })
        self.assertNotEqual(pending.pairing_fingerprint, pairing_code)
        with self.assertRaises(ValidationError):
            release.action_download_and_connect(self.agent)

    def test_pos_print_tab_downloads_a_connection_file_without_the_release_center(self):
        self.env['ir.config_parameter'].sudo().set_param('web.base.url', 'https://qa.example.test')
        release = self.env['baseer.print.agent.release'].create({
            'name': 'POS tab bootstrap agent',
            'version': '9.9.11-qa',
            'artifact_filename': 'Baseer.PrintAgent.exe',
            'artifact': base64.b64encode(b'POS tab bootstrap installer'),
        })
        release.action_approve()

        action = self.config.action_baseer_download_and_connect_agent()
        pending = self.env['baseer.print.agent'].browse(int(action['url'].split('=')[-1]))

        self.assertTrue(pending.device_uid.startswith('PENDING-'))
        self.assertIn('bootstrap_agent_id=%s' % pending.id, action['url'])
        self.assertNotIn('pairing_code', action['url'])

    def test_discovered_windows_printer_is_immediately_available_to_the_pos(self):
        self.env['baseer.print.printer']._sync_from_agent(self.agent, [{
            'display_name': 'Discovered thermal receipt printer',
            'machine_identifier': 'DISCOVERED-THERMAL-80',
            'driver_name': 'Thermal driver',
        }])
        printer = self.env['baseer.print.printer'].search([
            ('agent_id', '=', self.agent.id),
            ('machine_identifier', '=', 'DISCOVERED-THERMAL-80'),
        ])
        self.assertTrue(printer.active)
        self.assertEqual(printer.driver_name, 'Thermal driver')

    def test_release_center_download_uses_the_same_connection_file(self):
        self.env['ir.config_parameter'].sudo().set_param('web.base.url', 'https://qa.example.test')
        release = self.env['baseer.print.agent.release'].create({
            'name': 'Release center bootstrap agent',
            'version': '9.9.12-qa',
            'artifact_filename': 'Baseer.PrintAgent.exe',
            'artifact': base64.b64encode(b'Release center bootstrap installer'),
        })
        release.action_approve()

        action = release.action_download_and_connect_current_company()
        pending = self.env['baseer.print.agent'].browse(int(action['url'].split('=')[-1]))

        self.assertTrue(pending.device_uid.startswith('PENDING-'))
        self.assertIn('bootstrap_agent_id=%s' % pending.id, action['url'])
        self.assertNotIn('pairing_code', action['url'])
