import base64
import io
import json
import re
import shutil
import subprocess
from pathlib import Path
from datetime import timedelta
from urllib.parse import unquote

from PIL import Image

from odoo import Command, fields
from odoo.exceptions import AccessError, ValidationError
from odoo.addons.abroj_project_dashboard.hooks import backfill_duration
from odoo.tests import HttpCase, TransactionCase, tagged


class AbrojProjectDashboardCase(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.today = fields.Date.today()
        cls.client = cls.env['res.partner'].create({'name': 'Dashboard client'})
        cls.manager = cls.env.user
        cls.project = cls.env['project.project'].create({
            'name': 'Dashboard fixture', 'company_id': cls.env.company.id,
            'partner_id': cls.client.id, 'user_id': cls.manager.id,
            'abroj_budget': 100, 'abroj_contract_value': 200,
            'abroj_type': 'residential', 'date_start': cls.today,
            'date': cls.today + timedelta(days=30),
        })
        cls.engineer = cls.env['res.users'].create({
            'name': 'Dashboard engineer', 'login': 'dashboard_engineer_test',
            'group_ids': [Command.set([cls.env.ref('base.group_user').id, cls.env.ref('project.group_project_user').id])],
        })

    def test_contracting_project_notebook(self):
        arch = self.env.ref('abroj_contracting.project_form')._get_combined_arch()
        voucher_arch = self.env.ref('abroj_contracting.voucher_list')._get_combined_arch()
        for voucher_list, preceding_field in (
            (voucher_arch, 'project_id'),
            (arch.xpath("//field[@name='voucher_ids']/list")[0], 'kind'),
        ):
            budget_fields = voucher_list.xpath("./field[@name='abroj_budget_line_id']")
            self.assertEqual(len(budget_fields), 1)
            budget_field = budget_fields[0]
            self.assertIsNone(budget_field.get('column_invisible'))
            self.assertNotEqual(budget_field.get('optional'), 'hide')
            self.assertIsNone(budget_field.get('invisible'))
            self.assertEqual(budget_field.getprevious().get('name'), preceding_field)
        pages = arch.xpath('//notebook/page')
        self.assertEqual([page.get('string') for page in pages], [
            'بنود الميزانية', 'حركات العهدة', 'السندات', 'العقود والاتفاقيات',
            'الفواتير والمصروفات', 'المعلومات العامة والعقد', 'المراحل',
            'الملاحظات', 'المكتبة', 'التقارير اليومية', 'السجلات',
        ])
        budget = arch.xpath("//page[@name='abroj_budget_lines']/field[@name='abroj_budget_line_ids']/list")[0]
        self.assertEqual(budget.xpath('./field/@name'), ['name', 'task_id', 'parent_id', 'group_name', 'currency_id', 'account_id', 'budget', 'manual_actual', 'actual', 'advance_paid', 'total_spent', 'remaining_budget', 'over_budget'])
        page = arch.xpath("//page[@name='invoices_costs']")[0]
        self.assertEqual(page.xpath('./field/@name'), ['invoice_ids', 'cost_ids'])
        for field in page.xpath('./field'):
            self.assertTrue(field.xpath("./list/button[@name='action_confirm'][@invisible=\"state != 'draft'\"]"))
        self.assertFalse(arch.xpath("//page[@name='logs']//field[@name='cost_ids']"))
        self.assertFalse(arch.xpath("//page[@name='contractors']//field[@name='invoice_ids']"))
        for name in ('vouchers',):
            self.assertTrue(arch.xpath("//page[@name='%s']//list/button[@name='action_open_accounting_issue'][@invisible='not abroj_can_accounting_approve']" % name))

    def ids(self, filters):
        return [p['id'] for p in self.env['project.project'].get_abroj_dashboard_data(filters)['projects']]

    def test_shared_gallery_metadata(self):
        task = self.env['project.task'].create({'name': 'Gallery phase', 'project_id': self.project.id})
        other = self.env['project.project'].create({'name': 'Other gallery'})
        image = self.env['ir.attachment'].create({'name': 'image.png', 'mimetype': 'image/png', 'datas': 'eA==', 'res_model': 'project.task', 'res_id': task.id})
        self.env['ir.attachment'].create({'name': 'other.png', 'mimetype': 'image/png', 'datas': 'eA==', 'res_model': 'project.project', 'res_id': other.id})
        task.message_post(body='Gallery test note', message_type='comment', subtype_xmlid='mail.mt_note')
        gallery = self.env['abroj.gallery']
        rows = self.project.get_abroj_gallery()
        self.assertTrue(any(row['id'] == image.id and row['phase'] == task.name and row['type'] == 'image' for row in rows))
        self.assertTrue(any(row['type'] == 'note' and row['description'] == 'Gallery test note' for row in rows))
        self.assertEqual(rows, gallery.get_items('project.project', self.project.id))
        self.assertEqual([row['id'] for row in gallery.get_items('project.project', self.project.id, type='image')], [image.id])
        self.assertEqual(gallery.get_items('project.project', self.project.id, task_id=99999999), [])

    def test_project_navigation_includes_closed_and_inactive(self):
        closed = self.env['project.project'].create({'name': 'Closed navigation', 'last_update_status': 'done'})
        inactive = self.env['project.project'].create({'name': 'Inactive navigation', 'active': False})
        model = self.env['project.project']
        normal = model.get_abroj_dashboard_data()['projects']
        all_projects = model.get_abroj_dashboard_data(include_archived=True)['projects']
        self.assertNotIn(inactive.id, [p['id'] for p in normal])
        by_id = {p['id']: p for p in all_projects}
        self.assertFalse(by_id[self.project.id]['archived'])
        self.assertTrue(by_id[closed.id]['archived'])
        self.assertTrue(by_id[inactive.id]['archived'])
        self.assertEqual(model.get_abroj_project_detail(inactive.id)['id'], inactive.id)

    def test_close_summary_and_permissions(self):
        self.env['project.task'].create({'name': 'Outstanding', 'project_id': self.project.id})
        self.env['abroj.contracting.subcontractor'].create({'project_id': self.project.id, 'partner_id': self.client.id, 'agreed_amount': 80})
        voucher = self.env['abroj.contracting.voucher'].create({'project_id': self.project.id, 'partner_id': self.client.id, 'kind': 'receipt', 'payment_purpose': 'advance', 'amount': 50})
        voucher.action_issue()
        self.env['abroj.contracting.voucher'].create({'project_id': self.project.id, 'partner_id': self.client.id, 'kind': 'receipt', 'payment_purpose': 'advance', 'amount': 10})
        summary = self.project.abroj_close_summary()
        self.assertIn('Outstanding', summary['unfinished'])
        self.assertEqual(summary['receivable'], 150)
        self.assertEqual(summary['payable'], 80)
        self.assertEqual(len(summary['draft_vouchers']), 1)
        with self.assertRaises(AccessError):
            self.project.with_user(self.engineer).abroj_close_summary()
        with self.assertRaises(AccessError):
            self.project.with_user(self.engineer).abroj_set_closed(True)

    def test_close_reopen_and_active_views(self):
        owner = self.env['res.users'].create({'name': 'Close owner', 'login': 'close_owner_test', 'group_ids': [Command.set([self.env.ref('project.group_project_manager').id])]})
        self.env['project.project'].ensure_abroj_closed_stage()
        self.env['project.project.stage'].search([('fold', '=', False)], limit=1) or self.env['project.project.stage'].create({'name': 'Active'})
        self.env['project.task'].create({'name': 'Today', 'project_id': self.project.id, 'x_abroj_date_start': self.today, 'x_abroj_duration_days': 1})
        self.project.with_user(owner).abroj_set_closed(True, 'Finished')
        self.assertTrue(self.project.stage_id.fold)
        self.assertEqual(self.project.abroj_closed_date, self.today)
        self.assertNotIn(self.project.id, self.ids({}))
        self.assertNotIn(self.project.id, [p['id'] for p in self.env['project.project'].get_abroj_my_day()])
        archive = [p for p in self.env['project.project'].get_abroj_dashboard_data(include_archived=True)['projects'] if p['archived']]
        self.assertIn(self.project.id, [p['id'] for p in archive])
        self.project.with_user(owner).abroj_set_closed(False)
        self.assertFalse(self.project.abroj_closed_date)
        self.assertFalse(self.project.stage_id.fold)
        self.assertIn(self.project.id, self.ids({}))

    def test_pwa_has_no_native_dialogs(self):
        js_dir = Path(__file__).resolve().parents[1] / 'static' / 'pwa' / 'js'
        for path in js_dir.glob('*.js'):
            source = path.read_text(encoding='utf-8')
            self.assertNotIn('alert(', source, path.name)
            self.assertNotIn('confirm(', source, path.name)

    def test_drawer_open_in_odoo(self):
        node = shutil.which('node')
        if not node:
            self.skipTest('Node.js is required to execute the drawer renderer')
        js_dir = Path(__file__).resolve().parents[1] / 'static' / 'pwa' / 'js'
        source = (js_dir / 'screens.js').read_text(encoding='utf-8')
        translations = (js_dir / 'i18n.js').read_text(encoding='utf-8')
        self.assertIn('"openInOdoo": {"ar": "فتح في أودو", "en": "Open in Odoo"}', translations)
        renderer = source[source.index('function renderDrawer()'):source.index('async function openDrawer(')]
        script = "let currentProject, drawerExpanded=false; const drawer={}; const document={getElementById:()=>drawer}; const t=k=>k; const tr=(a,b)=>a; const data={is_owner:false};\n" + renderer + """
            for (const [project, href] of [[null, '/odoo/project'], [{id: 42}, '/odoo/project/42']]) {
                currentProject = project; renderDrawer();
                if (!drawer.innerHTML.includes(`href="${href}" target="_blank" rel="noopener"`) ||
                    !drawer.innerHTML.includes('openInOdoo')) throw new Error('Incorrect drawer link');
            }
        """
        subprocess.run([node, '-e', script], check=True, capture_output=True, text=True)

    def test_pwa_gregorian_date_formatter(self):
        node = shutil.which('node')
        if not node:
            self.skipTest('Node.js is required to execute the PWA formatter')
        source = (Path(__file__).resolve().parents[1] / 'static' / 'pwa' / 'js' / 'app.js').read_text(encoding='utf-8')
        formatter = next(line for line in source.splitlines() if line.startswith('const date='))
        number_formatter = next(line for line in source.splitlines() if line.startswith('const number='))
        money_formatter = next(line for line in source.splitlines() if line.startswith('const money='))
        locale_formatter = next(line for line in source.splitlines() if line.startswith('const locale='))
        for path in (Path(__file__).resolve().parents[1] / 'static' / 'pwa' / 'js').glob('*.js'):
            self.assertNotRegex(path.read_text(encoding='utf-8'), r'[٠-٩۰-۹]', path.name)
        script = "let lang;\n" + locale_formatter + "\n" + number_formatter + "\n" + money_formatter + "\n" + formatter + "\n" + """
            for (lang of ['ar', 'en']) {
                if (/[٠-٩۰-۹]/.test(number(1234.5) + money(1234))) throw new Error('Non-Latin digits');
                if (date('2026-10-30') !== '30/10/2026' ||
                    date('2024-02-29') !== '29/02/2024' ||
                    date('2026-02-29') !== '—' || date('') !== '—') {
                    throw new Error('Unexpected date format for ' + lang);
                }
            }
        """
        subprocess.run([node, '-e', script], check=True, capture_output=True, text=True)

    def test_voice_gesture_translations(self):
        source = (Path(__file__).resolve().parents[1] / 'static' / 'pwa' / 'js' / 'i18n.js').read_text(encoding='utf-8')
        self.assertIn("stopRecord:['إيقاف التسجيل','Stop recording']", source)
        self.assertIn("tapRecord:['اضغط لبدء التسجيل','Tap to start recording']", source)
        media = (Path(__file__).resolve().parents[1] / 'static' / 'pwa' / 'js' / 'media.js').read_text(encoding='utf-8')
        voice = media[media.index('function openVoice'):media.index('function updateTimer')]
        for hold in ('pointerdown', 'pointerup', 'touchstart', 'touchend', 'mousedown', 'mouseup', 'holdRecord'):
            self.assertNotIn(hold, voice)
        gallery = (Path(__file__).resolve().parents[1] / 'static' / 'src' / 'gallery.xml').read_text(encoding='utf-8')
        self.assertIn('t-on-click="toggleRecording"', gallery)
        self.assertIn("invoiceCapture:['فاتورة','Invoice']", source)
        self.assertIn("invoiceChoice:['إضافة فاتورة','Add invoice']", source)
        self.assertIn("invoiceDraft:['فاتورة مورد مسودة','Draft vendor bill']", source)

    def test_my_day_grouping_dates_and_permissions(self):
        public = self.env['project.project'].create({'name': 'My Day public', 'company_id': self.env.company.id, 'privacy_visibility': 'employees'})
        private = self.env['project.project'].create({'name': 'My Day private', 'company_id': self.env.company.id, 'privacy_visibility': 'followers'})
        tasks = self.env['project.task']
        def phase(project, name, start=None, duration=1, deadline=None):
            values = {'project_id': project.id, 'name': name, 'x_abroj_duration_days': duration}
            if start:
                values['x_abroj_date_start'] = start
            if deadline:
                values['date_deadline'] = deadline
            return tasks.create(values)
        spanning = phase(public, 'Spanning', self.today - timedelta(days=1), 3)
        due = phase(public, 'Due', deadline=fields.Datetime.to_datetime(self.today))
        other = phase(self.project, 'Today', self.today)
        past = phase(public, 'Past', self.today - timedelta(days=2))
        phase(public, 'Future', self.today + timedelta(days=1))
        hidden = phase(private, 'Hidden', self.today)
        groups = self.env['project.project'].get_abroj_my_day()
        by_project = {g['id']: {p['id'] for p in g['phases']} for g in groups}
        self.assertEqual(by_project[public.id], {past.id, spanning.id, due.id})
        self.assertIn(other.id, by_project[self.project.id])
        self.assertIn(hidden.id, by_project[private.id])
        public.user_id = self.engineer
        visible = self.env['project.project'].with_user(self.engineer).get_abroj_my_day()
        self.assertNotIn(private.id, {g['id'] for g in visible})
        self.assertEqual({p['id'] for g in visible if g['id'] == public.id for p in g['phases']}, {past.id, spanning.id, due.id})

    def test_my_day_priority_and_local_day(self):
        import pytz

        model = self.env['project.project'].with_context(tz='Pacific/Kiritimati')
        today = fields.Date.context_today(model)
        local_start = pytz.timezone('Pacific/Kiritimati').localize(fields.Datetime.to_datetime(today))
        utc_start = local_start.astimezone(pytz.UTC).replace(tzinfo=None)
        projects = self.env['project.project'].create([
            {'name': 'My Day rest first'}, {'name': 'My Day priority second'},
            {'name': 'My Day priority third'}, {'name': 'My Day rest last'},
        ])
        tasks = self.env['project.task']
        def phase(project, name, start, deadline, state='01_in_progress'):
            task = tasks.create({'project_id': project.id, 'name': name, 'x_abroj_date_start': start, 'state': state})
            # Set explicit datetime deadlines to exercise the local midnight boundary.
            self.env.cr.execute('UPDATE project_task SET date_deadline = %s WHERE id = %s', [deadline, task.id])
            task.invalidate_recordset(['date_deadline'])
            return task

        future = today + timedelta(days=1)
        rest1 = phase(projects[0], 'Rest first', future, utc_start + timedelta(hours=1))
        rest2 = phase(projects[1], 'Rest in priority group', future, utc_start + timedelta(hours=1))
        current = phase(projects[1], 'Today', today, utc_start + timedelta(hours=1))
        late1 = phase(projects[1], 'Overdue earlier', today - timedelta(days=3), utc_start - timedelta(minutes=1))
        late2 = phase(projects[1], 'Overdue later', today - timedelta(days=2), utc_start - timedelta(days=1))
        phase(projects[1], 'Done overdue', today - timedelta(days=2), utc_start - timedelta(days=1), '1_done')
        phase(projects[1], 'Canceled overdue', today - timedelta(days=2), utc_start - timedelta(days=1), '1_canceled')
        done = phase(projects[1], 'Done today', today, utc_start + timedelta(hours=1), '1_done')
        current2 = phase(projects[2], 'Another today', today, utc_start + timedelta(hours=1))
        rest3 = phase(projects[3], 'Rest last', future, utc_start + timedelta(hours=1))
        groups = [group for group in model.get_abroj_my_day() if group['id'] in projects.ids]
        self.assertEqual([group['id'] for group in groups], [projects[1].id, projects[2].id, projects[0].id, projects[3].id])
        self.assertEqual([p['id'] for p in groups[0]['phases']], [late1.id, late2.id, current.id, done.id, rest2.id])
        statuses = {p['id']: (p['status'], p['overdue_days']) for p in groups[0]['phases']}
        self.assertEqual(statuses[late1.id], ('overdue', 1))
        self.assertEqual(statuses[late2.id], ('overdue', 1))
        self.assertEqual(statuses[current.id], ('on_time', 0))
        self.assertEqual(statuses[done.id], ('done', 0))
        self.assertEqual([[p['id'] for p in group['phases']] for group in groups[1:]], [[current2.id], [rest1.id], [rest3.id]])

    def test_dashboard_labels_follow_language(self):
        from odoo.addons.abroj_project_dashboard.models.dashboard import STATUS, TYPES
        self.project.last_update_status = 'on_track'
        project = self.project.with_context(lang='en_US')
        detail = project._abroj_data()
        self.assertEqual(detail['type_label'], 'Residential / villas')
        self.assertEqual(detail['status_label'], 'On track')
        self.assertEqual(next(t['name'] for t in project.get_abroj_dashboard_data()['types'] if t['id'] == 'residential'), 'Residential / villas')
        self.assertEqual(dict(TYPES)['residential'], 'سكني / فلل')
        self.assertEqual(STATUS['on_track'], 'على المسار')

    def test_duration_inclusive_and_recompute(self):
        task = self.env['project.task'].create({'name': 'Phase', 'project_id': self.project.id, 'x_abroj_date_start': '2026-11-01', 'x_abroj_duration_days': 3})
        self.assertEqual(fields.Date.to_date(task.date_deadline), fields.Date.to_date('2026-11-03'))
        task.write({'x_abroj_date_start': '2026-11-08'})
        self.assertEqual(fields.Date.to_date(task.date_deadline), fields.Date.to_date('2026-11-10'))
        task.write({'x_abroj_duration_days': 1})
        self.assertEqual(fields.Date.to_date(task.date_deadline), fields.Date.to_date('2026-11-08'))
        task.write({'date_deadline': '2027-01-01 00:00:00'})
        self.assertEqual(fields.Date.to_date(task.date_deadline), fields.Date.to_date('2026-11-08'))

    def test_duration_without_start_preserves_deadline(self):
        task = self.env['project.task'].create({'name': 'Unscheduled', 'project_id': self.project.id, 'date_deadline': '2026-11-03 12:00:00'})
        task.write({'x_abroj_duration_days': 3})
        self.assertEqual(fields.Datetime.to_string(task.date_deadline), '2026-11-03 12:00:00')

    def test_duration_validation(self):
        task = self.env['project.task'].create({'name': 'Phase', 'project_id': self.project.id})
        for duration in (0, -1):
            with self.assertRaises(ValidationError), self.env.cr.savepoint():
                task.write({'x_abroj_duration_days': duration})

    def test_duration_backfill(self):
        task = self.env['project.task'].create({'name': 'Legacy', 'project_id': self.project.id, 'x_abroj_date_start': '2026-11-01'})
        task.flush_recordset()
        self.env.cr.execute("UPDATE project_task SET date_deadline = '2026-11-03 12:00:00' WHERE id = %s", [task.id])
        backfill_duration(self.env.cr)
        task.invalidate_recordset(['x_abroj_duration_days', 'date_deadline'])
        self.assertEqual(task.x_abroj_duration_days, 3)
        self.assertEqual(fields.Datetime.to_string(task.date_deadline), '2026-11-03 12:00:00')

    def test_analytic_actual_cost(self):
        plan = self.env['account.analytic.plan'].create({'name': 'Dashboard plan'})
        account = self.env['account.analytic.account'].create({'name': 'Dashboard account', 'plan_id': plan.id, 'company_id': self.env.company.id})
        self.project.account_id = account
        line = self.env['abroj.project.budget.line'].create({'project_id': self.project.id, 'name': 'Cost', 'budget': 40, 'manual_actual': 5})
        for amount in (-50, 100):
            self.env['account.analytic.line'].create({'name': 'Entry', 'account_id': account.id, 'company_id': self.env.company.id, 'date': self.today, 'amount': amount, 'abroj_budget_line_id': line.id})
        self.assertEqual(self.project._abroj_data()['actual'], 55)
        self.assertEqual(line.actual, 55)
        engineer_data = self.project.with_user(self.engineer)._abroj_data()
        self.assertEqual(engineer_data['actual'], 5)
        self.assertEqual(engineer_data['categories'][0]['actual'], 5)

    def _financial_analytic_fixture(self):
        plan = self.env['account.analytic.plan'].create({'name': 'Financial metrics plan'})
        self.project.account_id = self.env['account.analytic.account'].create({
            'name': 'Financial metrics account', 'plan_id': plan.id,
            'company_id': self.env.company.id,
        })
        category = self.env['abroj.project.budget.line'].create({
            'project_id': self.project.id, 'name': 'Financial costs',
            'budget': 100, 'manual_actual': 5,
        })
        journal = self.env['account.journal'].create({
            'name': 'Financial metrics journal', 'code': 'FMET', 'type': 'general',
            'company_id': self.env.company.id,
        })
        accounts = {}
        for index, kind in enumerate(('expense', 'expense_direct_cost', 'expense_depreciation',
                                      'asset_current', 'asset_cash', 'asset_receivable',
                                      'liability_payable', 'equity')):
            accounts[kind] = self.env['account.account'].create({
                'name': 'Metrics ' + kind, 'code': 'FMET%s' % index,
                'account_type': kind,
                'reconcile': kind in ('asset_receivable', 'liability_payable'),
            })
        return category, journal, accounts

    def _linked_financial_analytic(self, category, journal, accounts, kind, balance, posted=True):
        move = self.env['account.move'].create({
            'journal_id': journal.id, 'date': self.today,
            'line_ids': [
                Command.create({'name': 'Metrics source', 'account_id': accounts[kind].id,
                                'partner_id': self.client.id,
                                'date_maturity': self.today if kind in ('asset_receivable', 'liability_payable') else False,
                                'debit': max(balance, 0), 'credit': max(-balance, 0)}),
                Command.create({'name': 'Metrics offset', 'account_id': accounts['equity'].id,
                                'debit': max(-balance, 0), 'credit': max(balance, 0)}),
            ],
        })
        if posted:
            move.action_post()
        source = move.line_ids.filtered(lambda line: line.account_id == accounts[kind])
        analytic = self.env['account.analytic.line'].create({
            'name': 'Metrics analytic', 'account_id': self.project.account_id.id,
            'company_id': self.env.company.id, 'date': self.today, 'amount': -balance,
            'move_line_id': source.id, 'abroj_budget_line_id': category.id,
        })
        return move, analytic

    def test_actual_excludes_receipt_and_payment_balance_sheet_lines(self):
        category, journal, accounts = self._financial_analytic_fixture()
        # These are the debit sides that previously made 5,000 received + 4,700
        # paid appear as 9,700 of actual expense. They are balance-sheet movements.
        self._linked_financial_analytic(category, journal, accounts, 'asset_current', 5000)
        self._linked_financial_analytic(category, journal, accounts, 'asset_receivable', -5000)
        self._linked_financial_analytic(category, journal, accounts, 'liability_payable', 4700)
        self._linked_financial_analytic(category, journal, accounts, 'asset_cash', -4700)
        self.assertEqual(self.project._abroj_data()['actual'], 5)
        self.assertEqual(category.actual, 5)

    def test_actual_nets_posted_expense_refund_and_reversal(self):
        category, journal, accounts = self._financial_analytic_fixture()
        self._linked_financial_analytic(category, journal, accounts, 'expense', 100)
        self._linked_financial_analytic(category, journal, accounts, 'expense', -20)
        self._linked_financial_analytic(category, journal, accounts, 'expense_direct_cost', 30)
        self._linked_financial_analytic(category, journal, accounts, 'expense_direct_cost', -30)
        self._linked_financial_analytic(category, journal, accounts, 'expense_depreciation', 10)
        self.assertEqual(self.project._abroj_data()['actual'], 95)
        self.assertEqual(category.actual, 95)

    def test_actual_excludes_draft_expense(self):
        category, journal, accounts = self._financial_analytic_fixture()
        self._linked_financial_analytic(category, journal, accounts, 'expense', 100, posted=False)
        self.assertEqual(self.project._abroj_data()['actual'], 5)
        self.assertEqual(category.actual, 5)

    def test_actual_shared_analytic_account_is_company_scoped(self):
        plan = self.env['account.analytic.plan'].create({'name': 'Shared metrics plan'})
        account = self.env['account.analytic.account'].create({
            'name': 'Shared metrics account', 'plan_id': plan.id, 'company_id': False,
        })
        self.project.account_id = account
        other_company = self.env['res.company'].create({'name': 'Other metrics company'})
        for company, amount in ((self.env.company, -10), (other_company, -900)):
            self.env['account.analytic.line'].with_company(company).create({
                'name': 'Shared account cost', 'account_id': account.id,
                'company_id': company.id, 'date': self.today, 'amount': amount,
            })
        data = self.project.with_context(allowed_company_ids=(self.env.company | other_company).ids)._abroj_data()
        self.assertEqual(data['actual'], 10)

    def test_financial_budget_precedence_and_canonical_contract(self):
        self.project.write({'contract_value': 300, 'abroj_contract_value': 200,
                            'estimated_cost': 80, 'abroj_budget': 100})
        data = self.project._abroj_data()
        self.assertEqual(data['contract'], 300)
        self.assertTrue(data['budget_available'])
        self.assertEqual((data['budget'], data['expected_profit']), (100, 200))
        self.assertEqual(self.project.abroj_effective_budget, 100)
        self.assertEqual(self.project.abroj_expected_profit, 200)
        self.project.abroj_budget = 0
        data = self.project._abroj_data()
        self.assertEqual((data['budget'], data['expected_profit']), (80, 220))

    def test_missing_budget_does_not_claim_forecast_or_overrun(self):
        self.project.write({'abroj_budget': 0, 'estimated_cost': 0})
        self.env['abroj.project.budget.line'].create({
            'project_id': self.project.id, 'name': 'Unapproved detail',
            'budget': 80, 'manual_actual': 120,
        })
        data = self.project._abroj_data()
        self.assertFalse(data['budget_available'])
        self.assertIsNone(data['expected_profit'])
        self.assertIsNone(data['over'])
        self.assertEqual(data['actual'], 120)
        self.assertEqual(data['budget'], 0)
        self.assertEqual(data['budget_lines_total'], 80)
        self.assertFalse(self.project.abroj_budget_available)
        self.assertEqual(self.project.abroj_over, 0)

    def test_budget_detail_mismatch_does_not_replace_approved_total(self):
        line = self.env['abroj.project.budget.line'].create({
            'project_id': self.project.id, 'name': 'Partial or overlapping detail',
            'budget': 150,
        })
        data = self.project._abroj_data()
        self.assertEqual(data['budget'], 100)
        self.assertEqual(data['budget_lines_total'], 150)
        self.assertTrue(data['budget_mismatch'])
        self.assertEqual(data['expected_profit'], 100)
        line.budget = 100
        self.assertFalse(self.project._abroj_data()['budget_mismatch'])

    def test_cached_actual_refreshes_after_manual_and_analytic_edits(self):
        plan = self.env['account.analytic.plan'].create({'name': 'Cached metrics plan'})
        self.project.account_id = self.env['account.analytic.account'].create({
            'name': 'Cached metrics account', 'plan_id': plan.id,
            'company_id': self.env.company.id,
        })
        category = self.env['abroj.project.budget.line'].create({
            'project_id': self.project.id, 'name': 'Editable cost', 'manual_actual': 5,
        })
        analytic = self.env['account.analytic.line'].create({
            'name': 'Editable operational cost', 'account_id': self.project.account_id.id,
            'company_id': self.env.company.id, 'date': self.today,
            'amount': -50, 'abroj_budget_line_id': category.id,
        })
        self.assertEqual((self.project.abroj_actual, category.actual), (55, 55))
        category.manual_actual = 10
        self.assertEqual((self.project.abroj_actual, category.actual), (60, 60))
        analytic.amount = -70
        self.assertEqual((self.project.abroj_actual, category.actual), (80, 80))
        # Uncategorized project costs must invalidate the project cache too.
        analytic.abroj_budget_line_id = False
        self.assertEqual((self.project.abroj_actual, category.actual), (80, 10))
        analytic.amount = -90
        self.assertEqual((self.project.abroj_actual, category.actual), (100, 10))
        self.assertEqual(self.project._abroj_data()['actual'], 100)

    def test_financial_summary_preserves_project_overruns_and_unknown_budget(self):
        self.env['abroj.project.budget.line'].create({
            'project_id': self.project.id, 'name': 'Overrun', 'manual_actual': 120,
        })
        other = self.env['project.project'].create({
            'name': 'Under budget metrics project', 'company_id': self.env.company.id,
            'contract_value': 300, 'abroj_budget': 100,
        })
        self.env['abroj.project.budget.line'].create({
            'project_id': other.id, 'name': 'Under budget', 'manual_actual': 50,
        })
        summary = self.env['project.project']._abroj_financial_summary([
            self.project._abroj_data(), other._abroj_data(),
        ])
        self.assertEqual(summary['actual'], 170)
        self.assertEqual(summary['budget'], 200)
        # An underrun on one project must not hide another project's overrun.
        self.assertEqual(summary['over'], 20)
        self.assertEqual(summary['expected_profit'], 300)
        other.abroj_budget = 0
        summary = self.env['project.project']._abroj_financial_summary([
            self.project._abroj_data(), other._abroj_data(),
        ])
        self.assertFalse(summary['budget_available'])
        self.assertIsNone(summary['expected_profit'])
        self.assertIsNone(summary['over'])

    def test_over_budget_positive(self):
        self.env['abroj.project.budget.line'].create({'project_id': self.project.id, 'name': 'Cost', 'manual_actual': 120})
        self.assertEqual(self.project._abroj_data()['over'], 20)

    def test_under_budget_with_over_category(self):
        self.env['abroj.project.budget.line'].create({'project_id': self.project.id, 'name': 'Cost', 'budget': 10, 'manual_actual': 20})
        data = self.project._abroj_data()
        self.assertEqual((data['over'], data['over_categories']), (0, 1))

    def test_project_metrics_match_dashboard(self):
        self.project.write({'abroj_use_manual_progress': True, 'abroj_manual_progress': 42, 'abroj_budget': 100})
        data = self.project._abroj_data()
        self.assertEqual(self.project.abroj_progress, data['progress'])
        self.assertEqual(self.project.abroj_actual, data['actual'])
        self.assertEqual(self.project.abroj_over, data['over'])

    def test_manual_progress(self):
        self.project.write({'abroj_use_manual_progress': True, 'abroj_manual_progress': 75})
        self.assertEqual(self.project._abroj_data()['progress'], 75)

    def test_task_progress(self):
        self.env['project.task'].create([{'name': 'Done', 'project_id': self.project.id, 'state': '1_done'}, {'name': 'Open', 'project_id': self.project.id}])
        self.assertEqual(self.project._abroj_data()['progress'], 50)

    def test_liquidity(self):
        if 'abroj.contracting.voucher' in self.env:
            subcontract = self.env['abroj.contracting.subcontractor'].create({'project_id': self.project.id, 'partner_id': self.client.id, 'agreed_amount': 200})
            for kind, amount in [('receipt', 150), ('payment', 40)]:
                voucher = self.env['abroj.contracting.voucher'].create({'project_id': self.project.id, 'partner_id': self.client.id, 'kind': kind, 'payment_purpose': 'advance', 'amount': amount, 'subcontractor_id': subcontract.id if kind == 'payment' else False})
                voucher.action_issue()
            refund = self.env['abroj.contracting.voucher'].create({
                'project_id': self.project.id, 'partner_id': self.client.id,
                'kind': 'receipt', 'payment_purpose': 'supplier_refund', 'amount': 10, 'subcontractor_id': subcontract.id,
            })
            refund.action_issue()
            data = self.project._abroj_data()
            self.assertEqual((data['received'], data['paid'], data['liquidity']), (160, 40, 120))
            self.assertEqual(data['customer_received'], 150)
            # Legacy contract value remains the fallback when contract_value is 0.
            self.assertEqual(data['contract'], 200)
            self.assertEqual(data['remaining'], 50)
            self.assertEqual(self.project.abroj_close_summary()['receivable'], 50)
            self.assertEqual(len(data['vouchers']), 3)
        else:
            self.assertEqual(self.project._abroj_data()['liquidity'], 0)

    def test_delayed_task(self):
        self.env['project.task'].create({'name': 'Late', 'project_id': self.project.id, 'date_deadline': fields.Datetime.now() - timedelta(days=2)})
        self.assertTrue(self.project._abroj_data()['delayed'])

    def test_delayed_project(self):
        self.project.date = self.today - timedelta(days=1)
        self.assertTrue(self.project._abroj_data()['delayed'])

    def test_stalled_status(self):
        self.project.last_update_status = 'off_track'
        self.assertTrue(self.project._abroj_data()['stalled'])

    def test_stalled_inactivity(self):
        self.env.cr.execute('UPDATE project_project SET write_date = %s WHERE id = %s', [fields.Datetime.now() - timedelta(days=40), self.project.id])
        self.project.invalidate_recordset(['write_date'])
        self.assertTrue(self.project._abroj_data()['stalled'])

    def test_completed_not_delayed_or_stalled(self):
        self.project.write({'last_update_status': 'done', 'date': self.today - timedelta(days=1)})
        data = self.project._abroj_data()
        self.assertTrue(data['completed'])
        self.assertFalse(data['delayed'] or data['stalled'])

    def test_dashboard_data(self):
        data = self.env['project.project'].get_abroj_dashboard_data()
        self.assertIn(self.project.id, [p['id'] for p in data['projects']])
        self.assertTrue(data['types'])

    def test_filter_type(self):
        self.assertIn(self.project.id, self.ids({'type': 'residential'}))
        self.assertNotIn(self.project.id, self.ids({'type': 'commercial'}))

    def test_filter_status(self):
        self.assertIn(self.project.id, self.ids({'status': 'ongoing'}))
        self.assertNotIn(self.project.id, self.ids({'status': 'completed'}))
        self.project.last_update_status = 'off_track'
        self.assertIn(self.project.id, self.ids({'status': 'stalled'}))
        self.assertIn(self.project.id, self.ids({'status': 'off_track'}))
        self.project.date = self.today - timedelta(days=1)
        self.assertIn(self.project.id, self.ids({'status': 'delayed'}))
        self.project.date = self.today + timedelta(days=30)
        self.project.last_update_status = 'done'
        self.assertNotIn(self.project.id, self.ids({'status': 'completed'}))
        self.assertIn(self.project.id, [p['id'] for p in self.env['project.project'].get_abroj_dashboard_data({'status': 'completed'}, include_archived=True)['projects']])
        self.assertNotIn(self.project.id, self.ids({'status': 'ongoing'}))

    def test_filter_manager(self):
        self.assertIn(self.project.id, self.ids({'manager': self.manager.id}))
        self.assertNotIn(self.project.id, self.ids({'manager': self.engineer.id}))

    def test_filter_client(self):
        Party = self.env['abroj.contracting.party']
        party = Party.create({'name': 'Filter client party', 'party_type': 'client'})
        other = Party.create({'name': 'Other client party', 'party_type': 'client'})
        self.project.abroj_client_party_id = party
        self.assertIn(self.project.id, self.ids({'client': party.id}))
        self.assertNotIn(self.project.id, self.ids({'client': other.id}))

    def test_filter_search(self):
        self.assertIn(self.project.id, self.ids({'search': 'fixture'}))
        self.assertNotIn(self.project.id, self.ids({'search': 'unmatched'}))

    def test_filter_period(self):
        self.assertIn(self.project.id, self.ids({'from': str(self.today), 'to': str(self.today)}))
        self.assertNotIn(self.project.id, self.ids({'from': str(self.today + timedelta(days=31))}))
        self.assertNotIn(self.project.id, self.ids({'to': str(self.today - timedelta(days=1))}))

    def test_detail(self):
        data = self.env['project.project'].get_abroj_project_detail(self.project.id)
        self.assertEqual((data['id'], data['client'], data['contract']), (self.project.id, self.client.name, 200))
        self.assertFalse(self.env['project.project'].get_abroj_project_detail(999999999))

    def test_engineer_budget_permissions(self):
        with self.assertRaises(AccessError):
            self.project.with_user(self.engineer).write({'abroj_budget': 100})
        with self.assertRaises(AccessError):
            self.env['abroj.project.budget.line'].with_user(self.engineer).create({'project_id': self.project.id, 'name': 'Cost'})
        self.assertFalse(self.project.with_user(self.engineer)._abroj_data()['can_edit_budget'])


@tagged('-at_install', 'post_install')
class AbrojDashboardHttpCase(HttpCase):
    def rpc(self, path, params):
        response = self.url_open(path, data=json.dumps({'jsonrpc': '2.0', 'method': 'call', 'params': params, 'id': 1}), headers={'Content-Type': 'application/json'})
        return response.json()['result']

    def test_phase_status_payload(self):
        today = fields.Date.today()
        project = self.env['project.project'].create({'name': 'Phase status payload'})
        tasks = self.env['project.task'].create([
            {'name': 'Done', 'project_id': project.id, 'x_abroj_date_start': today - timedelta(days=3), 'state': '1_done'},
            {'name': 'On time', 'project_id': project.id, 'x_abroj_date_start': today + timedelta(days=2)},
            {'name': 'Overdue', 'project_id': project.id, 'x_abroj_date_start': today - timedelta(days=2)},
            {'name': 'No deadline', 'project_id': project.id},
        ])
        self.authenticate('admin', 'admin')
        detail = self.rpc('/abroj/app/data', {'project_id': project.id})
        phases = {p['id']: (p['status'], p['overdue_days']) for p in detail['phases']}
        self.assertEqual(phases[tasks[0].id], ('done', 3))
        self.assertEqual(phases[tasks[1].id], ('on_time', 0))
        self.assertEqual(phases[tasks[2].id], ('overdue', 2))
        self.assertEqual(phases[tasks[3].id], ('on_time', 0))
        dashboard = self.rpc('/abroj/app/data', {})
        listed = next(p for p in dashboard['projects'] if p['id'] == project.id)
        self.assertEqual({p['id']: (p['status'], p['overdue_days']) for p in listed['phases']}, phases)

    def test_gallery_metadata_filters_and_text_note(self):
        project = self.env['project.project'].create({'name': 'Gallery project', 'company_id': self.env.company.id})
        task = self.env['project.task'].create({'name': 'Gallery phase', 'project_id': project.id})
        png = io.BytesIO()
        Image.new('RGB', (2000, 1500), (0, 0, 255)).save(png, format='PNG')
        attachments = self.env['ir.attachment'].create([
            {'name': 'project.png', 'mimetype': 'image/png', 'datas': base64.b64encode(png.getvalue()), 'res_model': 'project.project', 'res_id': project.id, 'description': 'Project photo'},
            {'name': 'phase.webm', 'mimetype': 'audio/webm', 'datas': 'eA==', 'res_model': 'project.task', 'res_id': task.id},
        ])
        self.authenticate('admin', 'admin')
        note = self.rpc('/abroj/app/note', {'model': 'project.task', 'record_id': task.id, 'body': 'Phase progress'})
        self.assertIn('id', note)
        args = {'model': 'project.project', 'record_id': project.id}
        rows = self.rpc('/abroj/app/attachments', args)
        image = next(x for x in rows if x['type'] == 'image' and x['id'] == attachments[0].id)
        audio = next(x for x in rows if x['type'] == 'audio' and x['id'] == attachments[1].id)
        text = next(x for x in rows if x['type'] == 'note' and x['id'] == note['id'])
        self.assertTrue(image['create_uid'])
        self.assertRegex(image['create_date'], r'^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$')
        self.assertRegex(text['create_date'], r'^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$')
        thumbnail = self.url_open('/web/image/%s/320x320' % attachments[0].id)
        self.assertEqual(thumbnail.status_code, 200)
        with Image.open(io.BytesIO(thumbnail.content)) as preview:
            self.assertLessEqual(max(preview.size), 320)
            self.assertEqual(preview.convert('RGB').getpixel((0, 0)), (0, 0, 255))
        self.assertEqual(image['description'], 'Project photo')
        self.assertIsNone(image['phase'])
        self.assertEqual(audio['phase'], 'Gallery phase')
        self.assertEqual(text['description'], 'Phase progress')
        self.assertTrue(all(x['type'] == 'audio' for x in self.rpc('/abroj/app/attachments', dict(args, type='audio'))))
        self.assertTrue(all(x['res_model'] == 'project.task' and x['res_id'] == task.id for x in self.rpc('/abroj/app/attachments', dict(args, task_id=task.id))))
        self.assertTrue(all(x['uploader_id'] == image['uploader_id'] for x in self.rpc('/abroj/app/attachments', dict(args, uploader_id=image['uploader_id']))))
        self.assertEqual(self.rpc('/abroj/app/attachments', dict(args, uploader_id=99999999)), [])
        asc = self.rpc('/abroj/app/attachments', dict(args, sort='asc'))
        self.assertEqual([(x['type'], x['id']) for x in asc], list(reversed([(x['type'], x['id']) for x in rows])))

    def test_gallery_private_project_access(self):
        project = self.env['project.project'].create({'name': 'Private gallery', 'company_id': self.env.company.id, 'privacy_visibility': 'followers'})
        self.env['ir.attachment'].create({'name': 'secret.jpg', 'datas': 'eA==', 'res_model': 'project.project', 'res_id': project.id})
        self.env['res.users'].create({'name': 'Gallery outsider', 'login': 'gallery_outsider', 'password': 'gallery_outsider', 'group_ids': [Command.set([self.env.ref('base.group_user').id, self.env.ref('project.group_project_user').id])]})
        self.authenticate('gallery_outsider', 'gallery_outsider')
        self.assertIn('error', self.rpc('/abroj/app/attachments', {'model': 'project.project', 'record_id': project.id}))
        self.assertIn('error', self.rpc('/abroj/app/note', {'model': 'project.project', 'record_id': project.id, 'body': 'Denied'}))

    def test_account_avatar_and_system_identity(self):
        import base64
        from ..controllers.app import AbrojApp

        self.assertFalse(AbrojApp._real_image(False))
        self.assertFalse(AbrojApp._real_image(base64.b64encode(b'<svg></svg>')))
        self.assertTrue(AbrojApp._real_image(base64.b64encode(b'photo bytes')))
        self.authenticate('admin', 'admin')
        user = self.rpc('/abroj/app/data', {})['current_user']
        self.assertTrue(user['is_system'])
        self.assertIn('avatar_url', user)
        self.assertIn('department', user)

    def test_create_project_fields(self):
        self.authenticate('admin', 'admin')
        partner = self.env['abroj.contracting.party'].create({'name': 'Creation customer', 'party_type': 'client'})
        result = self.rpc('/abroj/app/project/create', {'name': ' New project ', 'customer_id': partner.id,
            'location': 'Riyadh', 'budget': 1250.5, 'start': '2026-01-01', 'end': '2026-02-01',
            'manager_id': self.env.ref('base.user_admin').id, 'project_type': 'commercial'})
        project = self.env['project.project'].browse(result['id'])
        self.assertFalse(project.partner_id)
        self.assertEqual((project.name, project.abroj_client_party_id.id, project.abroj_location, project.abroj_budget, project.abroj_type),
                         ('New project', partner.id, 'Riyadh', 1250.5, 'commercial'))
        self.assertEqual(str(project.date_start), '2026-01-01')
        self.assertEqual(str(project.date), '2026-02-01')
        self.assertEqual(project.user_id, self.env.ref('base.user_admin'))
        self.env['res.users'].create({'name': 'Create owner', 'login': 'create_owner', 'password': 'create_owner',
            'group_ids': [Command.set([self.env.ref('base.group_user').id, self.env.ref('project.group_project_manager').id])]})
        self.authenticate('create_owner', 'create_owner')
        result = self.rpc('/abroj/app/project/create', {'name': 'Customer creation', 'customer_name': 'New customer'})
        self.assertEqual(self.env['project.project'].browse(result['id']).abroj_client_party_id.name, 'New customer')

    def test_create_project_validation(self):
        self.authenticate('admin', 'admin')
        self.assertEqual(self.rpc('/abroj/app/project/create', {'name': '  '})['field'], 'name')
        self.assertEqual(self.rpc('/abroj/app/project/create', {'name': 'Invalid dates', 'start': '2026-02-01', 'end': '2026-01-01'})['field'], 'end')
        self.assertIn('error', self.rpc('/abroj/app/project/create', {'name': 'Invalid budget', 'budget': -1}))

    def test_create_project_engineer_denied(self):
        self.env['res.users'].create({'name': 'Create engineer', 'login': 'create_engineer', 'password': 'create_engineer',
            'group_ids': [Command.set([self.env.ref('base.group_user').id, self.env.ref('project.group_project_user').id])]})
        self.authenticate('create_engineer', 'create_engineer')
        self.assertFalse(self.rpc('/abroj/app/data', {})['can_create_project'])
        self.assertIn('error', self.rpc('/abroj/app/project/options', {}))
        self.assertIn('error', self.rpc('/abroj/app/project/create', {'name': 'Denied', 'customer_name': 'Must not exist'}))
        self.assertFalse(self.env['res.partner'].search([('name', '=', 'Must not exist')]))

    def test_login_redirect(self):
        response = self.url_open('/abroj/app', allow_redirects=False)
        self.assertIn('/web/login', response.headers['Location'])
        self.assertIn('/abroj/app', unquote(response.headers['Location']))
        short = self.url_open('/app', allow_redirects=False)
        self.assertIn('/web/login', short.headers['Location'])
        self.assertIn('redirect=/app', unquote(short.headers['Location']))

    def test_pwa_cache_policy(self):
        response = self.url_open('/abroj/app/sw.js')
        self.assertIn('no-store', response.headers['Cache-Control'])
        self.assertIn('/web/', response.text)
        self.assertIn("request.mode === 'navigate'", response.text)
        self.assertIn('url.pathname !== SHELL', response.text)
        self.assertIn('self.registration.scope', response.text)
        self.assertEqual(response.headers['Service-Worker-Allowed'], '/abroj/app')
        self.assertEqual(self.url_open('/app/sw.js').headers['Service-Worker-Allowed'], '/app')
        self.assertIn('ASSETS.includes(url.pathname)', response.text)
        self.assertIn("request.method !== 'GET'", response.text)
        self.assertIn("includes('json')", response.text)
        self.assertIn('self.skipWaiting()', response.text)
        self.assertIn('self.clients.claim()', response.text)
        self.assertIn('caches.delete(key)', response.text)
        self.assertIn('fetch(request).catch(', response.text)
        self.authenticate('admin', 'admin')
        self.assertIn('no-store', self.url_open('/abroj/app').headers['Cache-Control'])
        self.assertIn('no-cache', self.url_open('/abroj/app/manifest.webmanifest').headers['Cache-Control'])
        short = self.url_open('/app', allow_redirects=False)
        self.assertEqual(short.status_code, 200)
        self.assertIn('<meta name="app-base" content="/app">', short.text)
        self.assertIn('href="/app/manifest.webmanifest"', short.text)
        manifest = self.url_open('/app/manifest.webmanifest').json()
        self.assertEqual((manifest['start_url'], manifest['scope']), ('/app', '/app'))
        legacy = self.url_open('/abroj/app/manifest.webmanifest').json()
        self.assertEqual((legacy['start_url'], legacy['scope']), ('/abroj/app', '/abroj/app'))

    def test_pwa_asset_versions_match(self):
        self.authenticate('admin', 'admin')
        page = self.url_open('/abroj/app').text
        worker = self.url_open('/abroj/app/sw.js').text
        version = re.search(r"const VERSION = '([0-9a-f]{12})'", worker).group(1)
        self.assertNotIn('ASSET_VERSION_PLACEHOLDER', page)
        self.assertNotIn('ASSET_VERSION_PLACEHOLDER', worker)
        assets = re.findall(r'(?:src|href)="(/abroj_project_dashboard/static/pwa/[^"]+)"', page)
        self.assertTrue(assets)
        for asset in assets:
            self.assertTrue(asset.endswith('?v=' + version), asset)
        for icon in self.url_open('/abroj/app/manifest.webmanifest').json()['icons']:
            self.assertTrue(icon['src'].endswith('?v=' + version))
        self.assertIn("'abroj-v54-' + VERSION", worker)
        self.assertIn("cache: 'reload'", worker)
        self.assertIn("url.searchParams.get('v') !== VERSION", worker)
        self.assertNotIn('static/pwa/index.html', worker)

    def test_brand_assets_and_manifest(self):
        manifest = self.url_open('/abroj/app/manifest.webmanifest').json()
        icons = manifest['icons']
        self.assertEqual({icon['sizes'] for icon in icons}, {'192x192', '512x512'})
        self.assertTrue(any(icon.get('purpose') == 'maskable' for icon in icons))
        for icon in icons:
            response = self.url_open(icon['src'])
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.content[:8], b'\x89PNG\r\n\x1a\n')
        worker = self.url_open('/abroj/app/sw.js').text
        for asset in ('js/screens.js', 'css/tokens.css', 'logo-white.png'):
            self.assertIn(asset, worker)

    def test_unauthenticated_json_session_expired(self):
        response = self.url_open('/abroj/app/data', data=json.dumps({'jsonrpc': '2.0', 'method': 'call', 'params': {}, 'id': 1}), headers={'Content-Type': 'application/json'})
        self.assertEqual(response.json()['error']['code'], 100)

    def test_dashboard_json(self):
        self.authenticate('admin', 'admin')
        result = self.rpc('/abroj/app/data', {'filters': {'search': 'no such project'}})
        self.assertEqual(result['projects'], [])
        self.assertTrue(result['types'])
        user = self.env.ref('base.user_admin')
        self.assertEqual(result['current_user']['id'], user.id)
        self.assertEqual(result['current_user']['name'], user.name)
        self.assertEqual(result['current_user']['email'], user.email or '')
        self.assertEqual(result['current_user']['phone'], user.phone or '')
        self.assertIn('job_title', result['current_user'])

    def test_language_preference(self):
        self.authenticate('admin', 'admin')
        self.assertTrue(self.rpc('/abroj/app/language', {'lang': 'en'})['ok'])
        self.env.user.invalidate_recordset(['lang'])
        self.assertEqual(self.env.ref('base.user_admin').lang, 'en_US')
        self.assertIn('name="user-lang" content="en"', self.url_open('/abroj/app').text)

    def test_language_switch_translates_dashboard_and_errors(self):
        self.env['res.lang']._activate_lang('ar_001')
        project = self.env['project.project'].create({
            'name': 'Language fixture', 'company_id': self.env.company.id,
            'abroj_type': 'residential', 'last_update_status': 'on_track',
        })
        self.authenticate('admin', 'admin')
        self.assertTrue(self.rpc('/abroj/app/language', {'lang': 'ar'})['server_synced'])
        self.env.ref('base.user_admin').invalidate_recordset(['lang'])
        self.assertEqual(self.env.ref('base.user_admin').lang, 'ar_001')
        arabic = self.rpc('/abroj/app/data', {'project_id': project.id})
        self.assertEqual(arabic['type_label'], 'سكني / فلل')
        self.assertTrue(self.rpc('/abroj/app/language', {'lang': 'en'})['ok'])
        english = self.rpc('/abroj/app/data', {'project_id': project.id})
        self.assertEqual(english['type_label'], 'Residential / villas')
        self.assertEqual(english['status_label'], 'On track')
        self.assertEqual(self.rpc('/abroj/app/save', {'model': 'invalid', 'values': {}})['error'],
                         'Could not save. Check your permissions and input.')

    def test_language_unavailable_falls_back_to_ui(self):
        self.env['res.lang'].search([('code', '=like', 'ar%')]).write({'active': False})
        self.authenticate('admin', 'admin')
        result = self.rpc('/abroj/app/language', {'lang': 'ar'})
        self.assertEqual(result, {'ok': True, 'server_synced': False, 'ui_lang': 'ar'})
        self.assertEqual(self.rpc('/abroj/app/language', {'lang': 'invalid'}),
                         {'ok': True, 'server_synced': False, 'ui_lang': 'en'})

    def test_language_maps_to_active_arabic(self):
        self.env['res.lang'].search([('code', '=like', 'ar%')]).write({'active': False})
        self.env['res.lang']._activate_lang('ar_SY')
        self.authenticate('admin', 'admin')
        result = self.rpc('/abroj/app/language', {'lang': 'ar'})
        self.assertEqual(result, {'ok': True, 'server_synced': True, 'ui_lang': 'ar'})
        admin = self.env.ref('base.user_admin')
        admin.invalidate_recordset(['lang'])
        self.assertEqual(admin.lang, 'ar_SY')

    def test_detail_json(self):
        project = self.env['project.project'].create({'name': 'HTTP detail', 'company_id': self.env.company.id})
        self.authenticate('admin', 'admin')
        result = self.rpc('/abroj/app/data', {'project_id': project.id})
        self.assertEqual(result['name'], 'HTTP detail')
        self.assertTrue(result['can_edit_budget'])

    def test_save_json_rejects_forbidden_field(self):
        self.authenticate('admin', 'admin')
        result = self.rpc('/abroj/app/save', {'model': 'project.project', 'values': {'name': 'forbidden'}})
        self.assertIn('error', result)

    def test_media_original_bytes_and_audio_mimes(self):
        import re
        project = self.env['project.project'].create({'name': 'Media quality', 'company_id': self.env.company.id})
        self.authenticate('admin', 'admin')
        token = re.search(r'name="csrf-token" content="([^"]+)', self.url_open('/abroj/app').text).group(1)
        original = bytes(range(256)) * 4097
        for name, mime in [('original.jpg', 'image/jpeg'), ('voice.webm', 'audio/webm;codecs=opus'), ('voice.mp4', 'audio/mp4')]:
            response = self.url_open('/abroj/app/upload', data={'csrf_token': token, 'model': 'project.project', 'record_id': str(project.id)}, files={'file': (name, original, mime)})
            attachment = self.env['ir.attachment'].browse(response.json()['id'])
            self.assertEqual(attachment.raw, original)
            self.assertEqual(self.url_open('/web/content/%s' % attachment.id).content, original)
        too_large = self.url_open('/abroj/app/upload', data={'csrf_token': token, 'model': 'project.project', 'record_id': str(project.id)}, files={'file': ('large.bin', b'x' * (25 * 1024 * 1024 + 1), 'application/octet-stream')})
        self.assertIn('error', too_large.json())
        for name, mime in [('voice.webm', 'audio/webm;codecs=opus'), ('voice.mp4', 'audio/mp4')]:
            response = self.url_open('/abroj/app/voice', data={'csrf_token': token, 'project_id': str(project.id), 'body': 'Voice'}, files={'file': (name, original, mime)})
            self.assertIn('id', response.json())

    def test_upload_rejects_mismatched_owner(self):
        import re
        project = self.env['project.project'].create({'name': 'Owner mismatch', 'company_id': self.env.company.id})
        self.authenticate('admin', 'admin')
        token = re.search(r'name="csrf-token" content="([^"]+)', self.url_open('/abroj/app').text).group(1)
        response = self.url_open('/abroj/app/upload', data={'csrf_token': token, 'model': 'project.project', 'record_id': str(project.id), 'owner_uid': str(self.env.ref('base.user_admin').id + 99999)}, files={'file': ('mismatch.jpg', b'photo', 'image/jpeg')})
        self.assertEqual(response.status_code, 403)
        self.assertIn('error', response.json())
        self.assertFalse(self.env['ir.attachment'].search([('res_model', '=', 'project.project'), ('res_id', '=', project.id), ('name', '=', 'mismatch.jpg')]))

    def test_camera_caption_and_translations(self):
        import re
        project = self.env['project.project'].create({'name': 'Captioned photo', 'company_id': self.env.company.id})
        self.authenticate('admin', 'admin')
        token = re.search(r'name="csrf-token" content="([^"]+)', self.url_open('/abroj/app').text).group(1)
        original = b'original photo bytes\x00\xff'
        response = self.url_open('/abroj/app/upload', data={'csrf_token': token, 'model': 'project.project', 'record_id': str(project.id), 'description': 'Site progress'}, files={'file': ('photo.jpg', original, 'image/jpeg')})
        attachment = self.env['ir.attachment'].browse(response.json()['id'])
        self.assertEqual(attachment.raw, original)
        self.assertEqual(attachment.description, 'Site progress')
        source = (Path(__file__).resolve().parents[1] / 'static' / 'pwa' / 'js' / 'i18n.js').read_text(encoding='utf-8')
        for key in ('choosePhotos', 'photoPreview', 'addPhoto', 'caption', 'zoom'):
            self.assertRegex(source, rf"{key}:\['[^']+','[^']+'\]")

    def test_upload_and_gallery(self):
        import io
        import re
        from PIL import Image
        image = io.BytesIO()
        Image.new('RGB', (2200, 100), 'red').save(image, 'PNG')
        original = image.getvalue()
        project = self.env['project.project'].create({'name': 'Upload fixture', 'company_id': self.env.company.id})
        self.authenticate('admin', 'admin')
        page = self.url_open('/abroj/app').text
        token = re.search(r'name="csrf-token" content="([^"]+)', page).group(1)
        response = self.url_open('/abroj/app/upload', data={'csrf_token': token, 'model': 'project.project', 'record_id': str(project.id)}, files={'file': ('original.png', original, 'image/png')})
        attachment_id = response.json()['id']
        attachment = self.env['ir.attachment'].browse(attachment_id)
        self.assertEqual(attachment.raw, original)
        gallery = self.rpc('/abroj/app/attachments', {'model': 'project.project', 'record_id': project.id})
        self.assertIn(attachment_id, [item['id'] for item in gallery])

    def test_invoice_upload_requires_invoicing_rights(self):
        import re
        user = self.env['res.users'].create({'name': 'Invoice denied', 'login': 'invoice_denied', 'password': 'invoice_denied',
            'group_ids': [Command.set([self.env.ref('base.group_user').id, self.env.ref('project.group_project_manager').id])]})
        project = self.env['project.project'].create({'name': 'Invoice denied fixture', 'company_id': self.env.company.id, 'user_id': user.id})
        self.authenticate('invoice_denied', 'invoice_denied')
        self.assertFalse(self.rpc('/abroj/app/data', {})['can_create_invoice'])
        detail = self.rpc('/abroj/app/data', {'project_id': project.id})
        self.assertTrue(detail['can_write'])
        self.assertFalse(detail['can_create_invoice'])
        source = (Path(__file__).resolve().parents[1] / 'static' / 'pwa' / 'js' / 'screens.js').read_text(encoding='utf-8')
        self.assertIn('currentProject.can_write&&currentProject.can_create_invoice?`<button onclick="closeDrawer();invoiceChoice()"', source)
        token = re.search(r'name="csrf-token" content="([^"]+)', self.url_open('/abroj/app').text).group(1)
        response = self.url_open('/abroj/app/invoice', data={'csrf_token': token, 'project_id': str(project.id)}, files={'file': ('invoice.pdf', b'invoice bytes', 'application/pdf')})
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json()['error'], 'You do not have permission to create vendor bills.')

    def test_invoice_upload_creates_draft_and_inbox(self):
        import re
        project = self.env['project.project'].create({'name': 'Invoice fixture', 'company_id': self.env.company.id})
        self.env['res.users'].create({'name': 'Invoice owner', 'login': 'invoice_owner', 'password': 'invoice_owner',
            'group_ids': [Command.set([self.env.ref('base.group_user').id, self.env.ref('project.group_project_manager').id, self.env.ref('account.group_account_invoice').id])]})
        self.authenticate('invoice_owner', 'invoice_owner')
        self.assertTrue(self.rpc('/abroj/app/data', {})['can_create_invoice'])
        self.assertTrue(self.rpc('/abroj/app/data', {'project_id': project.id})['can_create_invoice'])
        token = re.search(r'name="csrf-token" content="([^"]+)', self.url_open('/abroj/app').text).group(1)
        response = self.url_open('/abroj/app/invoice', data={'csrf_token': token, 'project_id': str(project.id)}, files={'file': ('invoice.pdf', b'invoice bytes', 'application/pdf')})
        result = response.json()
        self.assertEqual(response.status_code, 200, result)
        bill = self.env['account.move'].browse(result['id'])
        self.assertEqual((bill.move_type, bill.state, result['extraction']), ('in_invoice', 'draft', 'pending'))
        self.assertIn(str(project.id), bill.ref)
        invoice_attachment = self.env['ir.attachment'].search([('res_model', '=', 'account.move'), ('res_id', '=', bill.id)])
        self.assertEqual(invoice_attachment.raw, b'invoice bytes')
        self.assertTrue(invoice_attachment.abroj_is_invoice)
        inbox = self.env['abroj.contracting.inbox'].search([('abroj_invoice_bill_id', '=', bill.id)])
        self.assertEqual((inbox.project_id.id, inbox.state), (project.id, 'pending'))
        inbox_attachment = self.env['ir.attachment'].search([('res_model', '=', inbox._name), ('res_id', '=', inbox.id), ('res_field', '=', 'file')])
        self.assertTrue(inbox_attachment)
        self.assertFalse(inbox.project_note_ids)
    def test_document_upload_does_not_create_invoice_inbox(self):
        import re
        project = self.env['project.project'].create({'name': 'Documentation', 'company_id': self.env.company.id})
        self.authenticate('admin', 'admin')
        token = re.search(r'name="csrf-token" content="([^"]+)', self.url_open('/abroj/app').text).group(1)
        response = self.url_open('/abroj/app/upload', data={'csrf_token': token, 'model': 'project.project', 'record_id': str(project.id)}, files={'file': ('wall.jpg', b'photo', 'image/jpeg')})
        self.assertIn('id', response.json())
        self.assertFalse(self.env['abroj.contracting.inbox'].search([('project_id', '=', project.id)]))
        self.assertFalse(self.env['account.move'].search([('ref', 'like', 'ID %s)' % project.id)]))

    def test_create_phase_with_duration(self):
        project = self.env['project.project'].create({'name': 'Phase HTTP', 'company_id': self.env.company.id})
        self.authenticate('admin', 'admin')
        result = self.rpc('/abroj/app/save', {'model': 'project.task', 'values': {'name': 'Phase', 'project_id': project.id, 'x_abroj_date_start': '2026-11-01', 'x_abroj_duration_days': 3}})
        self.assertIn('id', result)
        detail = self.rpc('/abroj/app/data', {'project_id': project.id})
        phase = next(p for p in detail['phases'] if p['id'] == result['id'])
        self.assertEqual((phase['duration'], phase['end']), (3, '2026-11-03'))

    def test_notification_endpoints_scope_and_read(self):
        engineer = self.env['res.users'].create({'name': 'Feed engineer', 'login': 'feed_engineer', 'password': 'feed_engineer', 'group_ids': [Command.set([self.env.ref('base.group_user').id, self.env.ref('project.group_project_user').id])]})
        project = self.env['project.project'].create({'name': 'Feed assigned', 'company_id': self.env.company.id, 'user_id': engineer.id, 'privacy_visibility': 'employees'})
        hidden = self.env['project.project'].create({'name': 'Feed hidden', 'company_id': self.env.company.id, 'privacy_visibility': 'employees'})
        self.env['ir.config_parameter'].sudo().set_param('abroj.notify_owner_ids', str(engineer.id))
        project._abroj_notify('visible')
        hidden._abroj_notify('hidden')
        self.authenticate('feed_engineer', 'feed_engineer')
        feed = self.rpc('/abroj/app/notifications', {})
        self.assertEqual([item['body'] for item in feed['items']], ['visible'])
        self.rpc('/abroj/app/notifications/read', {'message_id': feed['items'][0]['id']})
        self.assertEqual(self.rpc('/abroj/app/notifications', {})['count'], 0)

    def test_engineer_permission_endpoints(self):
        project = self.env['project.project'].create({'name': 'Engineer fixture', 'company_id': self.env.company.id, 'privacy_visibility': 'employees'})
        engineer = self.env['res.users'].create({'name': 'Engineer HTTP', 'login': 'engineer_http', 'password': 'engineer_http', 'group_ids': [Command.set([self.env.ref('base.group_user').id, self.env.ref('project.group_project_user').id])]})
        project.user_id = engineer
        self.authenticate('engineer_http', 'engineer_http')
        detail = self.rpc('/abroj/app/data', {'project_id': project.id})
        self.assertFalse(detail['can_edit_budget'])
        self.assertFalse(detail['can_close'])
        self.assertIn('error', self.rpc('/abroj/app/project/close-summary', {'project_id': project.id}))
        self.assertIn('error', self.rpc('/abroj/app/project/set-closed', {'project_id': project.id, 'closed': True}))
        result = self.rpc('/abroj/app/save', {'model': 'project.project', 'record_id': project.id, 'values': {'abroj_budget': 999}})
        self.assertIn('error', result)
        result = self.rpc('/abroj/app/save', {'model': 'project.project', 'record_id': project.id, 'values': {'abroj_budget_line_ids': [[0, 0, {'name': 'Forbidden', 'budget': 99}]]}})
        self.assertIn('error', result)
        self.assertEqual(project.abroj_budget, 0)
        result = self.rpc('/abroj/app/attachments', {'model': 'res.users', 'record_id': 1})
        self.assertIn('error', result)
        task = self.rpc('/abroj/app/save', {'model': 'project.task', 'values': {'name': 'Engineer task', 'project_id': project.id, 'x_abroj_progress': 30}})
        self.assertIn('id', task)
        import re
        token = re.search(r'name="csrf-token" content="([^"]+)', self.url_open('/abroj/app').text).group(1)
        uploaded = self.url_open('/abroj/app/upload', data={'csrf_token': token, 'model': 'project.task', 'record_id': str(task['id'])}, files={'file': ('voice.webm', b'voice bytes', 'audio/webm')})
        self.assertIn('id', uploaded.json())
        denied = self.url_open('/abroj/app/upload', data={'csrf_token': token, 'model': 'res.users', 'record_id': '1'}, files={'file': ('voice.webm', b'voice bytes', 'audio/webm')})
        self.assertEqual(denied.status_code, 403)

    def test_documents_create_and_workflow(self):
        partner = self.env['res.partner'].create({'name': 'Document partner'})
        Party = self.env['abroj.contracting.party']
        client = Party.create({'name': 'Document client', 'party_type': 'client'})
        project = self.env['project.project'].create({'name': 'Documents HTTP', 'company_id': self.env.company.id, 'abroj_client_party_id': client.id})
        self.authenticate('admin', 'admin')
        partner_count = self.env['res.partner'].search_count([])
        created = self.rpc('/abroj/app/party/create', {'project_id': project.id, 'name': 'Manual subcontractor', 'party_type': 'subcontractor', 'phone': '0500000000'})
        self.assertEqual(created['type'], 'subcontractor')
        self.assertNotIn('tags', created)
        self.assertFalse(self.env['abroj.contracting.party'].browse(created['id']).category_ids)
        again = self.rpc('/abroj/app/party/create', {'project_id': project.id, 'name': 'Manual subcontractor', 'party_type': 'subcontractor'})
        self.assertEqual(again['id'], created['id'])
        self.assertEqual(self.env['res.partner'].search_count([]), partner_count, 'manual parties must not create contacts')
        listing = self.rpc('/abroj/app/documents', {'project_id': project.id})
        listed = listing['parties']
        self.assertIn({'id': created['id'], 'name': 'Manual subcontractor', 'type': 'subcontractor', 'phone': '0500000000'}, listed)
        self.assertIn({'id': client.id, 'name': 'Document client', 'type': 'client', 'phone': ''}, listed)
        self.assertNotIn('party_tags', listing)
        sub_party = created['id']
        def save(kind, values):
            result = self.rpc('/abroj/app/document/save', {'project_id': project.id, 'kind': kind, 'values': values})
            self.assertIn('id', result, result)
            return result['id']
        self.assertIn('error', self.rpc('/abroj/app/document/save', {'project_id': project.id, 'kind': 'contract', 'values': {'partner_id': partner.id, 'agreed_amount': 100}}))
        contract = save('contract', {'party_id': sub_party, 'agreed_amount': 100})
        for kind in ('payment', 'receipt'):
            # Party is filled from the subcontract (payment) or the project client (receipt).
            voucher = save(kind, {'amount': 10, 'payment_purpose': 'advance', **({'subcontractor_id': contract} if kind == 'payment' else {})})
            self.assertEqual(self.env['abroj.contracting.voucher'].browse(voucher).party_id.id, sub_party if kind == 'payment' else client.id)
            docs = self.rpc('/abroj/app/documents', {'project_id': project.id})
            self.assertEqual(docs['records'][kind][0]['name'], '')
            result = self.rpc('/abroj/app/document/action', {'project_id': project.id, 'kind': kind, 'record_id': voucher, 'action': 'issue'})
            self.assertTrue(result.get('ok'), result)
        save('note', {'body': 'Test note'})
        save('invoice', {'number': 'INV', 'subcontractor_id': contract, 'amount': 10})
        save('cost', {'name': 'Cost', 'amount': 10})
        note = save('promissory', {'party_id': sub_party, 'amount': 25, 'issue_date': '2026-01-01', 'due_date': '2026-02-01'})
        self.assertTrue(self.rpc('/abroj/app/document/action', {'project_id': project.id, 'kind': 'promissory', 'record_id': note, 'action': 'issue'}).get('ok'))
        docs = self.rpc('/abroj/app/documents', {'project_id': project.id})
        self.assertEqual(docs['records']['promissory'][0]['state'], 'issued')
        self.assertNotIn('error', docs)

    def test_cost_and_promissory_party_pickers(self):
        Party = self.env['abroj.contracting.party']
        project = self.env['project.project'].create({'name': 'Party pickers', 'company_id': self.env.company.id})
        partner = self.env['res.partner'].create({'name': 'Legacy contact'})
        self.authenticate('admin', 'admin')
        partner_count = self.env['res.partner'].search_count([])
        supplier = self.rpc('/abroj/app/party/create', {'project_id': project.id, 'name': 'Picker supplier', 'party_type': 'supplier'})
        self.assertEqual(supplier['type'], 'supplier')
        citizen = self.rpc('/abroj/app/party/create', {'project_id': project.id, 'name': 'Picker citizen', 'party_type': 'citizen'})
        self.assertEqual(citizen['type'], 'citizen')
        self.assertIn('error', self.rpc('/abroj/app/party/create', {'project_id': project.id, 'name': 'Bad type', 'party_type': 'vendor'}))
        # Old cached PWA clients may still send tags; they are ignored, not required.
        legacy = self.rpc('/abroj/app/party/create', {'project_id': project.id, 'name': 'Legacy tags', 'party_type': 'client', 'category_ids': [1]})
        self.assertIn('id', legacy)
        self.assertEqual(self.env['res.partner'].search_count([]), partner_count, 'supplier parties must not create contacts')
        save = lambda kind, values: self.rpc('/abroj/app/document/save', {'project_id': project.id, 'kind': kind, 'values': values})
        cost = save('cost', {'name': 'Cement', 'amount': 50, 'party_id': supplier['id']})
        self.assertEqual(self.env['abroj.contracting.cost'].browse(cost['id']).party_id.id, supplier['id'])
        self.assertIn('id', save('cost', {'name': 'No supplier', 'amount': 5}))
        self.assertIn('error', save('cost', {'name': 'Contact supplier', 'amount': 5, 'partner_id': partner.id}))
        client = Party.create({'name': 'Picker client', 'party_type': 'client'})
        note = save('promissory', {'party_id': client.id, 'amount': 30, 'issue_date': '2026-01-01', 'due_date': '2026-03-01'})
        record = self.env['abroj.promissory.note'].browse(note['id'])
        self.assertEqual((record.party_id, record.party_type, record.partner_id.id), (client, 'client', False))
        self.assertIn('error', save('promissory', {'partner_id': partner.id, 'amount': 30, 'due_date': '2027-01-01'}))
        self.assertIn('error', save('promissory', {'amount': 30, 'due_date': '2027-01-01'}))
        docs = self.rpc('/abroj/app/documents', {'project_id': project.id})
        self.assertEqual(docs['records']['promissory'][0]['values']['party_id'], client.id)
        self.assertTrue(any(r['values'].get('party_id') == supplier['id'] for r in docs['records']['cost']))
        # Any party type is accepted by every picker: citizen as cost supplier and promissory party.
        self.assertIn('id', save('cost', {'name': 'Citizen cost', 'amount': 5, 'party_id': citizen['id']}))
        self.assertIn('id', save('promissory', {'party_id': citizen['id'], 'amount': 5, 'issue_date': '2026-01-01', 'due_date': '2026-03-01'}))
        types = {p['type'] for p in docs['parties']}
        self.assertLessEqual({'citizen', 'client', 'supplier'}, types)
        # Picker search (Arabic-normalized name or phone) and citizen as project client.
        citizen = Party.create({'name': 'أبو مسعود', 'party_type': 'citizen', 'phone': '0557654321'})
        found = self.rpc('/abroj/app/project/options', {'search': 'ابو مسعود'})['partners']
        self.assertIn({'id': citizen.id, 'name': 'أبو مسعود', 'type': 'citizen'}, found)
        self.assertIn(citizen.id, [p['id'] for p in self.rpc('/abroj/app/project/options', {'search': '7654321'})['partners']])
        result = self.rpc('/abroj/app/project/create', {'name': 'Citizen project', 'customer_id': citizen.id, 'manager_id': self.env.ref('base.user_admin').id})
        self.assertEqual(self.env['project.project'].browse(result['id']).abroj_client_party_id, citizen)
        source = (Path(__file__).resolve().parents[1] / 'static' / 'pwa' / 'js' / 'screens.js').read_text(encoding='utf-8')
        self.assertIn("const PARTY_TYPES=['citizen','client','subcontractor','supplier'];", source)
        self.assertIn('data-psearch', source)
        self.assertIn("replace(/[أإآٱا]/g,'ا').replace(/ة/g,'ه')", source)
        self.assertNotIn('party_tags', source)
        self.assertNotIn('.filter(x=>ptype', source, 'pickers must list all party types')

    def test_promissory_engineer_restriction(self):
        project = self.env['project.project'].create({'name': 'Promissory HTTP', 'company_id': self.env.company.id, 'privacy_visibility': 'employees'})
        partner = self.env['res.partner'].create({'name': 'Promissory partner'})
        engineer = self.env['res.users'].create({'name': 'Promissory engineer', 'login': 'promissory_engineer', 'password': 'promissory_engineer', 'group_ids': [Command.set([self.env.ref('base.group_user').id, self.env.ref('project.group_project_user').id])]})
        project.user_id = engineer
        self.authenticate('promissory_engineer', 'promissory_engineer')
        party = self.env['abroj.contracting.party'].create({'name': 'Promissory party', 'party_type': 'subcontractor'})
        result = self.rpc('/abroj/app/document/save', {'project_id': project.id, 'kind': 'promissory', 'values': {'party_id': party.id, 'amount': 10, 'due_date': '2027-01-01'}})
        self.assertIn('id', result)
        action = self.rpc('/abroj/app/document/action', {'project_id': project.id, 'kind': 'promissory', 'record_id': result['id'], 'action': 'issue'})
        self.assertIn('error', action)

    def test_voice_and_pdf_access(self):
        from unittest.mock import patch
        import re
        partner = self.env['res.partner'].create({'name': 'PDF partner'})
        project = self.env['project.project'].create({'name': 'PDF project', 'company_id': self.env.company.id, 'privacy_visibility': 'employees'})
        note = self.env['abroj.promissory.note'].create({'project_id': project.id, 'partner_id': partner.id, 'amount': 10, 'due_date': '2027-01-01'})
        self.authenticate('admin', 'admin')
        token = re.search(r'name="csrf-token" content="([^"]+)', self.url_open('/abroj/app').text).group(1)
        voice = self.url_open('/abroj/app/voice', data={'csrf_token': token, 'project_id': str(project.id), 'body': 'Voice'}, files={'file': ('voice.webm', b'voice bytes', 'audio/webm')})
        self.assertIn('id', voice.json())
        report_class = type(self.env['ir.actions.report'])
        with patch.object(report_class, '_render_qweb_pdf', return_value=(b'%PDF-1.4\n', 'pdf')):
            response = self.url_open('/abroj/app/pdf/promissory/%d' % note.id)
            self.assertEqual(response.status_code, 200)
            self.assertTrue(response.content.startswith(b'%PDF'))
        from odoo.exceptions import AccessError, UserError
        with patch.object(report_class, '_render_qweb_pdf', side_effect=UserError('wkhtmltopdf failed')):
            response = self.url_open('/abroj/app/pdf/promissory/%d' % note.id)
            self.assertEqual(response.status_code, 500)
            self.assertIn('wkhtmltopdf failed', response.text)
        with patch.object(report_class, '_render_qweb_pdf', side_effect=AccessError('denied')):
            response = self.url_open('/abroj/app/pdf/promissory/%d' % note.id)
            self.assertEqual(response.status_code, 403)
            self.assertNotIn('denied', response.text)
        private = self.env['project.project'].create({'name': 'Private PDF', 'company_id': self.env.company.id, 'privacy_visibility': 'followers'})
        hidden = self.env['abroj.promissory.note'].create({'project_id': private.id, 'partner_id': partner.id, 'amount': 10, 'due_date': '2027-01-01'})
        self.env['res.users'].create({'name': 'PDF engineer', 'login': 'pdf_engineer', 'password': 'pdf_engineer', 'group_ids': [Command.set([self.env.ref('base.group_user').id, self.env.ref('project.group_project_user').id])]})
        self.authenticate('pdf_engineer', 'pdf_engineer')
        self.assertEqual(self.url_open('/abroj/app/pdf/promissory/%d' % hidden.id).status_code, 403)

    def test_notification_recipients_for_document_endpoints(self):
        import re
        from unittest.mock import patch
        groups = [self.env.ref('base.group_user').id, self.env.ref('project.group_project_user').id]
        users = self.env['res.users'].create([
            {'name': 'Endpoint engineer', 'login': 'endpoint_engineer', 'group_ids': [Command.set(groups)]},
            {'name': 'Endpoint owner', 'login': 'endpoint_owner', 'group_ids': [Command.set(groups)]},
        ])
        self.env['ir.config_parameter'].sudo().set_param('abroj.notify_owner_ids', str(users[1].id))
        self.env['ir.config_parameter'].sudo().set_param('abroj.notify_accountant_ids', '[]')
        project = self.env['project.project'].create({'name': 'Endpoint notifications', 'user_id': users[0].id, 'company_id': self.env.company.id})
        task = self.env['project.task'].create({'name': 'Endpoint phase', 'project_id': project.id})
        partner = self.env['res.partner'].create({'name': 'Endpoint partner'})
        note = self.env['abroj.promissory.note'].create({'project_id': project.id, 'partner_id': partner.id, 'amount': 10, 'due_date': '2027-01-01'})
        self.authenticate('admin', 'admin')
        token = re.search(r'name="csrf-token" content="([^"]+)', self.url_open('/abroj/app').text).group(1)
        self.assertIn('id', self.rpc('/abroj/app/note', {'model': 'project.task', 'record_id': task.id, 'body': 'Progress'}))
        self.assertIn('id', self.url_open('/abroj/app/upload', data={'csrf_token': token, 'model': 'project.task', 'record_id': str(task.id)}, files={'file': ('site.jpg', b'photo', 'image/jpeg')}).json())
        self.assertIn('id', self.url_open('/abroj/app/voice', data={'csrf_token': token, 'project_id': str(project.id), 'body': 'Voice'}, files={'file': ('voice.webm', b'audio', 'audio/webm')}).json())
        with patch.object(type(self.env['ir.actions.report']), '_render_qweb_pdf', return_value=(b'%PDF-1.4', 'pdf')):
            self.assertEqual(self.url_open('/abroj/app/pdf/promissory/%d' % note.id).status_code, 200)
        messages = self.env['mail.message'].sudo().search([('model', '=', 'project.project'), ('res_id', '=', project.id), ('abroj_notification_category', '=', 'document')])
        for text in ('تمت إضافة ملاحظة', 'تم رفع ملف', 'تم رفع تسجيل صوتي', 'تم تصدير مستند PDF'):
            message = messages.filtered(lambda m: text in m.body)
            self.assertEqual(len(message), 1, text)
            recipients = self.env['mail.notification'].sudo().search([('mail_message_id', '=', message.id), ('notification_type', '=', 'inbox')]).mapped('res_partner_id')
            self.assertTrue(set(users.partner_id.ids) <= set(recipients.ids), text)

    def test_app_cost_item_serialization(self):
        project = self.env['project.project'].create({'name': 'Cost item HTTP'})
        other = self.env['project.project'].create({'name': 'Other HTTP'})
        Line = self.env['abroj.project.budget.line']
        line = Line.create({'project_id': project.id, 'name': 'Cost item'})
        foreign = Line.create({'project_id': other.id, 'name': 'Foreign'})
        party = self.env['abroj.contracting.party'].create({'name': 'Cost party', 'party_type': 'subcontractor'})
        self.authenticate('admin', 'admin')
        save = lambda kind, values, **kw: self.rpc('/abroj/app/document/save', dict(project_id=project.id, kind=kind, values=values, **kw))
        contract = save('contract', {'party_id': party.id, 'agreed_amount': 100, 'budget_line_id': line.id})['id']
        payment = save('payment', {'party_id': party.id, 'amount': 10, 'budget_line_id': line.id})['id']
        save('contract', {'budget_line_id': foreign.id}, record_id=contract)
        docs = self.rpc('/abroj/app/documents', {'project_id': project.id})
        self.assertIn({'id': line.id, 'name': line.name}, docs['budget_lines'])
        for kind, record_id in [('contract', contract), ('payment', payment)]:
            row = next(row for row in docs['records'][kind] if row['id'] == record_id)
            self.assertEqual((row['values']['budget_line_id'], row['budget_line_name']), (line.id, line.name))
        inherited = self.env['abroj.contracting.voucher'].create({'project_id': project.id, 'party_id': party.id, 'kind': 'payment', 'amount': 5, 'subcontractor_id': contract})
        from odoo.addons.abroj_contracting.models.contracting import FrozenDocument
        super(FrozenDocument, inherited).write({'abroj_budget_line_id': False})
        row = next(row for row in self.rpc('/abroj/app/documents', {'project_id': project.id})['records']['payment'] if row['id'] == inherited.id)
        self.assertEqual((row['values']['budget_line_id'], row['budget_line_name']), (line.id, line.name))
        category = self.rpc('/abroj/app/data', {'project_id': project.id})['categories'][0]
        self.assertIn('advance_paid', category)
        self.assertIn('total_spent', category)

    def test_app_contract_bill_actions(self):
        from odoo.addons.abroj_contracting.models.contracting import FrozenDocument
        project = self.env['project.project'].create({'name': 'Bill HTTP'})
        partner = self.env['res.partner'].create({'name': 'Bill supplier'})
        payable = self.env['account.account'].create({'name': 'HTTP payable', 'code': 'HTTPAY', 'account_type': 'liability_payable', 'reconcile': True})
        cash = self.env['account.account'].create({'name': 'HTTP cash', 'code': 'HTCASH', 'account_type': 'asset_cash'})
        expense = self.env['account.account'].create({'name': 'HTTP expense', 'code': 'HTEXPN', 'account_type': 'expense'})
        partner.property_account_payable_id = payable
        line = self.env['abroj.project.budget.line'].create({'project_id': project.id, 'name': 'Bill line', 'account_id': expense.id})
        plan = self.env['project.project']._abroj_project_analytic_plan()
        project.account_id = self.env['account.analytic.account'].create({'name': 'HTTP project', 'plan_id': plan.id})
        journal = self.env['account.journal'].create({'name': 'HTTP cash', 'code': 'HTC', 'type': 'cash', 'default_account_id': cash.id})
        journal.outbound_payment_method_line_ids.payment_account_id = cash
        self.env['account.journal'].create({'name': 'HTTP purchase', 'code': 'HTP', 'type': 'purchase'})
        contract = self.env['abroj.contracting.subcontractor'].create({'project_id': project.id, 'partner_id': partner.id, 'budget_line_id': line.id})
        voucher = self.env['abroj.contracting.voucher'].create({'project_id': project.id, 'partner_id': partner.id, 'kind': 'payment', 'payment_purpose': 'advance', 'subcontractor_id': contract.id, 'amount': 75})
        voucher.action_issue()
        payment = self.env['account.payment'].create({'payment_type': 'outbound', 'partner_type': 'supplier', 'partner_id': partner.id, 'amount': 75, 'date': fields.Date.today(), 'journal_id': journal.id, 'payment_method_line_id': journal.outbound_payment_method_line_ids[0].id, 'destination_account_id': payable.id})
        payment._generate_journal_entry()
        payment.action_post()
        super(FrozenDocument, voucher).write({'payment_id': payment.id})
        self.authenticate('admin', 'admin')
        params = {'project_id': project.id, 'kind': 'contract', 'record_id': contract.id}
        row = next(row for row in self.rpc('/abroj/app/documents', {'project_id': project.id})['records']['contract'] if row['id'] == contract.id)
        self.assertEqual(row['total_paid'], 75)
        self.assertIn('error', self.rpc('/abroj/app/document/action', dict(params, action='progress_bill', amount=0)))
        result = self.rpc('/abroj/app/document/action', dict(params, action='progress_bill', amount=20))
        bill = self.env['account.move'].browse(result['bill_id'])
        self.assertEqual((bill.state, result['bill_name'], result['contract_state']), ('posted', bill.name, 'open'))
        self.assertNotIn('AGENT:', bill.ref)
        result = self.rpc('/abroj/app/document/action', dict(params, action='end_contract'))
        self.assertEqual((self.env['account.move'].browse(result['bill_id']).amount_total, result['contract_state']), (75, 'closed'))
        group = self.env['res.groups'].create({'name': 'HTTP restricted contract'})
        user = self.env['res.users'].create({'name': 'HTTP restricted', 'login': 'http_restricted', 'password': 'http_restricted', 'group_ids': [Command.set([self.env.ref('base.group_user').id, self.env.ref('project.group_project_user').id, group.id])]})
        project.user_id = user
        self.env['ir.rule'].create({'name': 'Deny contract write HTTP', 'model_id': self.env['ir.model']._get_id('abroj.contracting.subcontractor'), 'domain_force': "[('id', '=', 0)]", 'groups': [Command.set(group.ids)], 'perm_read': False, 'perm_write': True, 'perm_create': False, 'perm_unlink': False})
        self.authenticate('http_restricted', 'http_restricted')
        self.assertIn('error', self.rpc('/abroj/app/document/action', dict(params, action='progress_bill', amount=1)))
