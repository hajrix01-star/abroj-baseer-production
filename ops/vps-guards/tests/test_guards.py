import importlib.machinery
import importlib.util
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

BIN = Path(__file__).resolve().parents[1] / 'bin'
def load(name):
    loader = importlib.machinery.SourceFileLoader(name.replace('-', '_'), str(BIN / name))
    spec = importlib.util.spec_from_loader(loader.name, loader); mod = importlib.util.module_from_spec(spec); loader.exec_module(mod); return mod
w = load('runaway-watchdog'); c = load('cpu-early-alert')

class WatchdogTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir=Path(__file__).parent); self.addCleanup(self.tmp.cleanup); self.root = Path(self.tmp.name)
        p = self.root/'42'; p.mkdir(); (p/'fd').mkdir(); (p/'fdinfo').mkdir()
        (p/'cgroup').write_text('0::/user.slice/session-7.scope\n'); (p/'cmdline').write_bytes(b'python3\0-\0'); (p/'io').write_text('write_bytes: 0\n')
        self.p = {'pid':42, 'ppid':1, 'comm':'python3', 'uid':0, 'start':1, 'ticks':0}
    def test_orphan_threshold_allowlist_and_rate_limit(self):
        state = {}; alerts = []
        for minute in range(12):
            self.p['ticks'] = minute * 60 * w.HZ
            state, alerts = w.evaluate(state, [self.p], 10000+minute*60, self.root, set())
            if minute == 10: self.assertEqual(len(alerts), 1)
        self.assertFalse(alerts)
        self.assertFalse(w.evaluate(state, [self.p], 10720, self.root, {'python3'})[1])
        (self.root/'42'/'cgroup').write_text('0::/system.slice/test.service\n')
        self.assertFalse(w.is_orphan(self.root, self.p))
    def test_kill_guards(self):
        self.assertEqual(w.config('/nonexistent')['AUTO_KILL_ORPHANS'], '0')
        with mock.patch.object(w.os, 'kill') as kill:
            self.assertTrue(w.safe_to_kill(self.root, self.p, 91, 30))
            self.assertFalse(w.safe_to_kill(self.root, self.p, 90, 30))
            self.assertFalse(w.safe_to_kill(self.root, self.p, 91, 29))
            self.assertFalse(w.safe_to_kill(self.root, dict(self.p, uid=1), 99, 31))
            (self.root/'42'/'io').write_text('write_bytes: 1000000\n')
            self.assertFalse(w.safe_to_kill(self.root, self.p, 99, 31))
            (self.root/'42'/'io').write_text('write_bytes: 0\n')
            (self.root/'42'/'fd'/'3').symlink_to('socket:[123]')
            self.assertFalse(w.safe_to_kill(self.root, self.p, 99, 31))
            kill.assert_not_called()
    def test_read_fake_proc_and_writable_descriptor(self):
        fields = ['S', '1'] + ['0'] * 9 + ['100', '20'] + ['0'] * 6 + ['7']
        (self.root/'42'/'stat').write_text('42 (python3) ' + ' '.join(fields))
        proc = w.read_process(self.root, 42)
        self.assertEqual((proc['ticks'], proc['start'], proc['ppid']), (120, 7, 1))
        (self.root/'42'/'fd'/'4').symlink_to('/dev/null')
        (self.root/'42'/'fdinfo'/'4').write_text('flags:\t01\n')
        self.assertFalse(w.safe_to_kill(self.root, self.p, 99, 31))
    def test_dry_run_never_signals(self):
        state = {'42:1': {'time': 10000, 'ticks': 0, 'duration': 1800, 'high': 1800, 'last_alert': 10000}}
        (self.root/'state.json').write_text(json.dumps(state))
        self.p['ticks'] = 60 * w.HZ
        with mock.patch.object(w, 'read_process', return_value=self.p), mock.patch.object(w.time, 'time', return_value=10060), mock.patch.object(w.os, 'kill') as kill, mock.patch('sys.argv', ['watchdog', '--once', '--dry-run', '--proc-root', str(self.root), '--state-dir', str(self.root), '--config', str(self.root/'config')]):
            (self.root/'config').write_text('AUTO_KILL_ORPHANS=1\n')
            w.main(); kill.assert_not_called()
        self.assertEqual(json.loads((self.root/'state.json').read_text()), state)
    def test_general_threshold(self):
        p = dict(self.p, ppid=2); state = {}
        for minute in range(16):
            p['ticks'] = minute*60*w.HZ
            state, alerts = w.evaluate(state, [p], 10000+minute*60, self.root, set())
        self.assertEqual(len(alerts), 1)

class CpuTests(unittest.TestCase):
    def test_thresholds_and_recovery(self):
        hist = []
        for t in range(0, 961, 120):
            hist, level = c.evaluate(hist, 10000+t, 1.6, 0, 0)
        self.assertEqual(level, 'WARN')
        self.assertEqual(c.evaluate([], 20000, 3, 0, 0)[1], 'CRIT')
        self.assertEqual(c.evaluate([], 20000, 0, 0, 60)[1], 'WARN')
        hist = []
        for t in range(0, 721, 120): hist, level = c.evaluate(hist, 20000+t, 0, 45, 0)
        self.assertEqual(level, 'CRIT')
        self.assertEqual(c.evaluate([], 30000, 0, 0, 0)[1], 'OK')
        self.assertEqual(c.evaluate([{'time':100, 'load':2, 'steal':80}], 1000, 2, 80, 0)[1], 'OK')
if __name__ == '__main__': unittest.main()
