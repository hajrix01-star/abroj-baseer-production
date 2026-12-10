import json

from odoo.tests.common import HttpCase, tagged

from .test_split_settlement import SplitSettlementFixture


class SplitSettlementBrowserJourney(SplitSettlementFixture):
    def _check_entry(self, lang, width, label):
        self.env['res.lang']._activate_lang(lang)
        admin = self.env.ref('base.user_admin')
        admin.write({'lang': lang, 'password': admin.login})
        run, variable, fixed = self._variable_draft_run()
        action = self.env.ref('baseer_payroll.action_baseer_payroll_runs')
        fixture = json.dumps({
            'variable': variable.employee_id.name,
            'fixed': fixed.employee_id.name,
            'width': width,
            'label': label,
            'direction': 'rtl' if lang == 'ar_001' else 'ltr',
            'lang': lang,
        })
        script = r"""
        (async () => {
            const fixture = __FIXTURE__;
            const wait = async (predicate, description) => {
                const deadline = performance.now() + 15000;
                while (performance.now() < deadline) {
                    const result = predicate();
                    if (result) {
                        return result;
                    }
                    await new Promise(resolve => setTimeout(resolve, 50));
                }
                throw new Error('Monthly wage timeout: ' + description);
            };
            const rows = () => [...document.querySelectorAll(
                '.o_field_widget[name="slip_ids"] :is(.o_kanban_record, .o_data_row)'
            )];
            const employeeRow = name => rows().find(row => row.textContent.includes(name));
            const fieldName = 'baseer_monthly_wage_input';
            const mobile = fixture.width === 375;
            const row = await wait(() => employeeRow(fixture.variable), 'variable employee');
            const dialog = () => [...document.querySelectorAll('.o_dialog:not(.o_inactive_modal)')]
                .find(el => el.querySelector('.o_field_widget[name="' + fieldName + '"]'));
            if (innerWidth !== fixture.width || getComputedStyle(row).direction !== fixture.direction) {
                throw new Error('Unexpected payroll viewport or direction');
            }
            if (mobile) {
                row.click();
                const editor = await wait(dialog, 'mobile employee form');
                if (!editor.textContent.includes(fixture.label)) {
                    throw new Error('Missing translated monthly wage label');
                }
            } else {
                const header = [...document.querySelectorAll('th')].find(th =>
                    th.textContent.trim() === fixture.label);
                if (!header) {
                    throw new Error('Missing monthly wage column');
                }
                row.querySelector('td[name="' + fieldName + '"]').click();
            }
            const input = await wait(() => (mobile ? dialog() : employeeRow(fixture.variable))
                ?.querySelector('.o_field_widget[name="' + fieldName + '"] input'), 'wage input');
            const rect = input.getBoundingClientRect();
            if (rect.left < -1 || rect.right > innerWidth + 1) {
                throw new Error('Wage input extends outside the viewport');
            }
            input.focus();
            input.value = '1850';
            input.dispatchEvent(new Event('input', { bubbles: true }));
            input.dispatchEvent(new Event('change', { bubbles: true }));
            input.blur();
            if (mobile) {
                dialog().querySelector('button.o_form_button_save').click();
                await wait(() => !dialog(), 'mobile row saved');
            } else {
                document.querySelector('.o_form_view .oe_title h1').click();
            }
            const save = () => {
                const button = document.querySelector('button.o_form_button_save');
                return button?.getClientRects().length && getComputedStyle(button).visibility === 'visible' && button;
            };
            const saveRun = await wait(() => {
                const button = save();
                return button && !button.disabled && button;
            }, 'payroll save button');
            saveRun.click();
            await wait(() => !save(), 'payroll saved');
            await wait(() => /1[,.s٬]?850/.test(employeeRow(fixture.variable)?.textContent),
                'saved monthly gross on employee row');
            console.log('PAYROLL_VARIABLE_WAGE_UI_PASS ' + fixture.lang + ' ' + innerWidth);
            console.log('test successful');
        })().catch(error => { console.error(error); throw error; });
        """.replace('__FIXTURE__', fixture)
        self.browser_js(
            f'/odoo/action-{action.id}/{run.id}',
            script,
            ready='!!document.querySelector(\'button[name="action_approve"]\')',
            login=admin.login,
            timeout=90,
        )
        variable.invalidate_recordset()
        fixed.invalidate_recordset()
        self.assertEqual(variable.baseer_monthly_wage_input, 1850)
        self.assertEqual(variable.baseer_net, 1850)
        self.assertEqual(fixed.baseer_net, 1000)


    def _check_split(self, lang, width, add_label):
        self.env['res.lang']._activate_lang(lang)
        admin = self.env.ref('base.user_admin')
        admin.write({'lang': lang, 'password': admin.login})
        run = self._run()
        action = self.env.ref('baseer_payroll.action_baseer_payroll_runs')
        fixture = json.dumps({
            'primary': self.primary.name,
            'secondary': self.secondary.name,
            'third': self.third.name,
            'sameTreasury': self.same_treasury.name,
            'addLabel': add_label,
            'lang': lang,
            'direction': 'rtl' if lang == 'ar_001' else 'ltr',
            'width': width,
        })
        script = r"""
        (async () => {
            const fixture = __FIXTURE__;
            const visible = element => element && element.getClientRects().length;
            const waitFor = async (predicate, description) => {
                const deadline = performance.now() + 15000;
                while (performance.now() < deadline) {
                    const result = predicate();
                    if (result) {
                        return result;
                    }
                    await new Promise(resolve => setTimeout(resolve, 50));
                }
                throw new Error('Payroll payment timeout: ' + description);
            };
            const dialogs = () => [...document.querySelectorAll('.o_dialog:not(.o_inactive_modal)')];
            const payrollDialog = () => dialogs().find(el => el.querySelector('button[name="action_confirm"]'));
            const widget = (scope, name) => scope?.querySelector('.o_field_widget[name="' + name + '"]');
            const input = (scope, name) => widget(scope, name)?.querySelector('input');
            const chooseJournal = async (scope, journal, unavailable = []) => {
                const field = await waitFor(() => input(scope, 'journal_id'), 'journal input');
                let choices;
                if (field.readOnly) {
                    // Odoo opens a full-screen record picker on small screens.
                    field.click();
                    choices = () => [...document.querySelectorAll(
                        '.o_dialog:not(.o_inactive_modal) .o_select_create_dialog_content ' +
                        ':is(.o_data_row, .o_kanban_record)'
                    )].filter(visible);
                } else {
                    field.focus();
                    field.value = unavailable.length ? 'Split test' : journal;
                    field.dispatchEvent(new Event('input', { bubbles: true }));
                    choices = () => [...widget(scope, 'journal_id').querySelectorAll('[role="option"]')]
                        .filter(visible);
                }
                const item = await waitFor(() => choices().find(el => el.textContent.includes(journal) &&
                    !el.textContent.includes(fixture.sameTreasury)),
                    journal + ' available choice');
                for (const excluded of unavailable) {
                    if (choices().some(el => el.textContent.includes(excluded))) {
                        throw new Error('Previously used treasury remains selectable: ' + excluded);
                    }
                }
                item.click();
                await waitFor(() => input(scope, 'journal_id')?.value === journal, journal + ' selection');
            };
            const withinViewport = (element, description) => {
                const rect = element.getBoundingClientRect();
                if (rect.left < -1 || rect.right > innerWidth + 1) {
                    throw new Error(description + ' extends outside the viewport');
                }
            };
            const shownAmount = (scope, name, digit) => {
                const value = widget(scope, name)?.textContent.trim() || '';
                return new RegExp('(?:^|\\D)' + digit + '[,.\\s\\u066c]?000(?:\\D|$)').test(value);
            };
            if (innerWidth !== fixture.width) {
                throw new Error('Unexpected viewport width: ' + innerWidth);
            }
            document.querySelector('button[name="action_pay"]').click();
            const wizard = await waitFor(payrollDialog, 'settlement wizard');
            if (getComputedStyle(wizard).direction !== fixture.direction) {
                throw new Error('Unexpected direction: ' + getComputedStyle(wizard).direction);
            }
            const funding = () => widget(wizard, 'funding_line_ids');
            const addControl = () => [...(funding()?.querySelectorAll('button, a, .o-kanban-button-new') || [])]
                .find(el => visible(el) && el.textContent.trim() === fixture.addLabel);
            const enterFunding = async (journal, amount, excluded) => {
                const add = await waitFor(addControl, 'Add payment method control');
                withinViewport(add, 'Add payment method control');
                add.click();
                const editor = await waitFor(() => dialogs().find(el => el !== wizard && input(el, 'amount')),
                    'additional payment editor');
                await chooseJournal(editor, journal, excluded);
                await waitFor(() => input(editor, 'payment_method_line_id')?.value,
                    'default outbound payment method');
                const editorAmount = input(editor, 'amount');
                for (const control of [input(editor, 'journal_id'), input(editor, 'payment_method_line_id'), editorAmount]) {
                    withinViewport(control, 'Additional payment control');
                }
                editorAmount.focus();
                editorAmount.value = amount;
                editorAmount.dispatchEvent(new Event('input', { bubbles: true }));
                editorAmount.dispatchEvent(new Event('change', { bubbles: true }));
                editorAmount.blur();
                editor.querySelector('button.o_form_button_save').click();
                await waitFor(() => !editor.isConnected && funding().textContent.includes(journal),
                    journal + ' saved in payment sources');
            };
            await chooseJournal(wizard, fixture.primary);
            await waitFor(() => input(wizard, 'payment_method_line_id')?.value,
                'primary outbound payment method');
            await waitFor(() => shownAmount(wizard, 'amount_total', '3'), 'payment total of 3000');
            await enterFunding(fixture.secondary, '800', [fixture.primary, fixture.sameTreasury]);
            await enterFunding(fixture.third, '200', [fixture.primary, fixture.sameTreasury, fixture.secondary]);
            await waitFor(() => shownAmount(wizard, 'amount_primary', '2'), 'calculated first amount of 2000');
            if (!shownAmount(wizard, 'amount_total', '3')) {
                throw new Error('Dividing the payment changed the original total');
            }
            const rowView = await waitFor(() => widget(wizard, 'line_ids')?.querySelector(
                fixture.width === 375 ? '.o_kanban_record' : '.o_list_renderer .o_data_row'
            ), 'employee rows');
            const confirm = wizard.querySelector('button[name="action_confirm"]');
            for (const control of [input(wizard, 'journal_id'), funding(),
                widget(wizard, 'amount_primary'), widget(wizard, 'amount_total'), rowView, confirm]) {
                withinViewport(control, 'Payroll payment control');
            }
            await waitFor(() => visible(confirm) && !confirm.disabled, 'enabled confirmation');
            confirm.click();
            await waitFor(() => !payrollDialog() && !visible(document.querySelector('button[name="action_pay"]')),
                'return to the fully paid run');
            console.log('PAYROLL_SPLIT_UI_PASS ' + fixture.lang + ' ' + innerWidth);
            console.log('test successful');
        })().catch(error => { console.error(error); throw error; });
        """.replace('__FIXTURE__', fixture)
        self.browser_js(
            f'/odoo/action-{action.id}/{run.id}',
            script,
            ready='!!document.querySelector(\'button[name="action_pay"]\')',
            login=admin.login,
            timeout=100,
        )
        run.invalidate_recordset()
        self.assertEqual(run.baseer_payment_state, 'paid')
        self.assertEqual(run.baseer_residual, 0)
        payments = run.slip_ids._baseer_payments()
        self.assertEqual(len(payments), 3)
        self.assertEqual(
            {payment.journal_id.id: payment.amount for payment in payments},
            {self.primary.id: 2000, self.secondary.id: 800, self.third.id: 200},
        )


@tagged('post_install', '-at_install')
class PayrollSplitSettlementDesktop(SplitSettlementBrowserJourney, HttpCase):
    browser_size = '1440x900'

    def test_flexible_advance_updates_before_save(self):
        admin = self.env.ref('base.user_admin')
        admin.write({'lang': 'en_US', 'password': admin.login})
        run, slip = self._draft_with_advances()
        action = self.env.ref('baseer_payroll.action_baseer_payroll_runs')
        script = r"""
        (async () => {
            const wait = async (predicate, description) => {
                const deadline = performance.now() + 15000;
                while (performance.now() < deadline) {
                    const result = predicate();
                    if (result) return result;
                    await new Promise(resolve => setTimeout(resolve, 50));
                }
                throw new Error('Advance timeout: ' + description);
            };
            const grid = () => document.querySelector('.o_field_widget[name="slip_ids"]');
            const row = () => [...grid().querySelectorAll('.o_data_row')]
                .find(element => element.textContent.includes(__EMPLOYEE__));
            const cell = (scope, name) => scope?.querySelector('[name="' + name + '"]');
            const loan = cell(row(), 'baseer_loan_amount');
            const net = cell(row(), 'baseer_net');
            const footer = grid().querySelector('tfoot');
            if (!loan || !net || !footer) throw new Error('Missing payroll amounts or totals');
            const before = [loan.textContent, net.textContent, footer.textContent];
            cell(row(), 'baseer_legacy_repayment').click();
            const input = await wait(() => cell(row(), 'baseer_legacy_repayment')?.querySelector('input'), 'repayment input');
            input.value = '80';
            input.dispatchEvent(new Event('input', {bubbles: true}));
            input.dispatchEvent(new Event('change', {bubbles: true}));
            input.blur();
            document.querySelector('.o_form_view .oe_title h1').click();
            await wait(() => cell(row(), 'baseer_loan_amount')?.textContent !== before[0]
                && cell(row(), 'baseer_net')?.textContent !== before[1]
                && grid().querySelector('tfoot')?.textContent !== before[2], 'live row and totals');
            if (!/180/.test(cell(row(), 'baseer_loan_amount').textContent)
                || !/1[, ]?820/.test(cell(row(), 'baseer_net').textContent)) {
                throw new Error('Unexpected live loan or net');
            }
            const save = () => {
                const button = document.querySelector('button.o_form_button_save');
                return button?.getClientRects().length && getComputedStyle(button).visibility === 'visible' && button;
            };
            const saveButton = await wait(() => {
                const button = save();
                return button && !button.disabled && button;
            }, 'payroll save button');
            saveButton.click();
            await wait(() => !save(), 'payroll saved');
            await wait(() => /180/.test(cell(row(), 'baseer_loan_amount')?.textContent || '')
                && /1[, ]?820/.test(cell(row(), 'baseer_net')?.textContent || ''), 'saved loan and net');
            console.log('test successful');
        })().catch(error => { console.error(error); throw error; });
        """.replace('__EMPLOYEE__', json.dumps(slip.employee_id.name))
        self.browser_js(
            f'/odoo/action-{action.id}/{run.id}', script,
            ready="!!document.querySelector('button[name=\"action_approve\"]')",
            login=admin.login, timeout=90,
        )
        slip.invalidate_recordset()
        self.assertEqual((slip.baseer_legacy_repayment, slip.baseer_loan_amount), (80, 180))

    def test_monthly_wage_en(self):
        self._check_entry('en_US', 1440, 'Wage for this month')

    def test_split_payroll_en(self):
        self._check_split('en_US', 1440, 'Add payment method')


@tagged('post_install', '-at_install')
class PayrollSplitSettlementMobile(SplitSettlementBrowserJourney, HttpCase):
    browser_size = '375x812'
    touch_enabled = True

    def test_employee_deduction_approves_without_optional_details(self):
        self.env['res.lang']._activate_lang('ar_001')
        admin = self.env.ref('base.user_admin')
        admin.write({'lang': 'ar_001', 'password': admin.login})
        employee = self.employees[1]
        action = self.env.ref('baseer_payroll.action_employee_deductions')
        script = r"""
        (async () => {
            const field = name => document.querySelector('.o_form_view .o_field_widget[name="' + name + '"]');
            const visible = element => element.getClientRects().length && getComputedStyle(element).visibility === 'visible';
            const wait = async (predicate, description) => {
                const deadline = performance.now() + 15000;
                while (performance.now() < deadline) {
                    const result = predicate();
                    if (result) return result;
                    await new Promise(resolve => setTimeout(resolve, 50));
                }
                const invalid = [...document.querySelectorAll('.o_field_invalid[name]')].map(node => node.getAttribute('name'));
                throw new Error('Employee deduction timeout: ' + description + '; invalid fields: ' + invalid.join(','));
            };
            const input = (element, value) => {
                element.focus();
                element.value = value;
                element.dispatchEvent(new Event('input', {bubbles: true}));
            };
            const employee = __EMPLOYEE__;
            const companyInput = await wait(() => field('employee_id')?.querySelector('input'), 'employee input');
            input(companyInput, employee);
            const employeeOption = await wait(() => [...document.querySelectorAll('.o-autocomplete--dropdown-menu .dropdown-item')]
                .find(node => visible(node) && node.textContent.trim() === employee), 'employee match');
            employeeOption.click();
            const reason = await wait(() => field('reason')?.querySelector('.o_select_menu_toggler'), 'reason dropdown');
            reason.click();
            const hygiene = await wait(() => [...document.querySelectorAll('.o_select_menu_item')]
                .find(node => visible(node) && node.textContent.trim() === 'النظافة الشخصية'), 'Arabic reason');
            hygiene.click();
            const amount = await wait(() => field('amount')?.querySelector('input'), 'amount input');
            input(amount, '100');
            amount.dispatchEvent(new Event('change', {bubbles: true}));
            amount.blur();
            const approve = await wait(() => document.querySelector('button[name="action_approve"]'), 'approve button');
            approve.click();
            await wait(() => /DED\/\d{4}\/\d+/.test(field('name')?.textContent || '')
                && ![...document.querySelectorAll('button[name="action_approve"]')].some(visible), 'generated reference and approved state');
            console.log('PAYROLL_EMPLOYEE_DEDUCTION_MOBILE_SAVE_PASS');
            console.log('test successful');
        })().catch(error => { console.error(error); throw error; });
        """.replace('__EMPLOYEE__', json.dumps(employee.name))
        self.browser_js(
            f'/odoo/action-{action.id}/new', script,
            ready='!!document.querySelector(\'.o_field_widget[name="employee_id"] input\')',
            login=admin.login, timeout=75,
        )
        saved = self.env['baseer.hr.deduction'].search([('employee_id', '=', employee.id)]).ensure_one()
        self.assertTrue(saved.name.startswith('DED/'))
        self.assertEqual((saved.reason, saved.amount, saved.state), ('hygiene', 100, 'approved'))
        self.assertFalse(saved.details)

    def test_monthly_wage_ar(self):
        self._check_entry('ar_001', 375, 'أجر هذا الشهر')

    def test_split_payroll_ar(self):
        self._check_split('ar_001', 375, 'إضافة طريقة دفع')
