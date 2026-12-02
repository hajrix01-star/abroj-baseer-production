import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import vm from 'node:vm';
import test from 'node:test';

test('agent status polls every 15 seconds and reschedules while hidden', async () => {
    class Navbar {}
    const timers = [];
    const document = { hidden: false };
    const sandbox = { Navbar, document, setTimeout: (fn, ms) => { timers.push({ fn, ms }); return timers.length; },
        clearTimeout() {}, patch: (target, extension) => Object.defineProperties(target, Object.getOwnPropertyDescriptors(extension)) };
    vm.createContext(sandbox);
    const source = readFileSync(new URL('../static/src/app/agent_status.js', import.meta.url), 'utf8')
        .replace(/^import .*;\r?\n/gm, '');
    vm.runInContext(source, sandbox);
    let calls = 0;
    const navbar = new Navbar();
    navbar.pos = { config: { id: 1, baseer_direct_print_enabled: true } };
    navbar.baseerAgentStatus = {};
    navbar.baseerOrm = { call: async () => { calls++; return { state: 'online' }; } };
    await navbar._baseerRefreshAgentStatus();
    assert.equal(calls, 1);
    assert.equal(timers.at(-1).ms, 15000);
    document.hidden = true;
    await timers.at(-1).fn();
    assert.equal(calls, 1);
    assert.equal(timers.at(-1).ms, 15000);
    document.hidden = false;
    await timers.at(-1).fn();
    assert.equal(calls, 2);
});
