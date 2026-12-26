"""scripts/install.sh and scripts/uninstall.sh in temporary directories, with a fake systemctl.

Fresh install, an unchanged re-run (nothing written, nothing restarted), an update (old copy kept, the
changed timer restarted), --extra-store, --dry-run, and uninstall with and without --purge.
"""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

REPO = Path(__file__).resolve().parents[1]
FAKE = REPO / 'tests/fakecmd.py'
NAME = 'podman-hc-watchdog'
UNITS = [NAME + '.service', NAME + '.timer', NAME + '.path']


class Install(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        t = Path(self.tmp.name)
        self.home, self.fakebin = t / 'home', t / 'fakebin'
        self.bin_dir, self.unit_dir = t / 'home/.local/bin', t / 'home/.config/systemd/user'
        self.conf_dir, self.state_dir = t / 'home/.config/' / NAME, t / 'home/.local/state/' / NAME
        self.home.mkdir()
        self.fakebin.mkdir()
        for c in ('systemctl', 'podman'):
            w = self.fakebin / c
            w.write_text('#!/bin/sh\nexec %s -I %s %s "$@"\n' % (sys.executable, FAKE, c))
            w.chmod(0o755)
        self.calls_file, self.scenario_file = t / 'calls.jsonl', t / 'scenario.json'
        self.scenario_file.write_text('{}')

    def tearDown(self):
        self.tmp.cleanup()

    def sh(self, script, *args):
        self.calls_file.write_text('')
        env = dict(os.environ, HOME=str(self.home), FAKE_CALLS=str(self.calls_file), FAKE_SCENARIO=str(self.scenario_file),
                   PODMAN_HC_WATCHDOG_BIN_DIR=str(self.bin_dir), PODMAN_HC_WATCHDOG_UNIT_DIR=str(self.unit_dir),
                   PODMAN_HC_WATCHDOG_CONF_DIR=str(self.conf_dir), PODMAN_HC_WATCHDOG_STATE_DIR=str(self.state_dir),
                   PODMAN_HC_WATCHDOG_SYSTEMCTL=str(self.fakebin / 'systemctl'),
                   PODMAN_HC_WATCHDOG_PODMAN=str(self.fakebin / 'podman'))
        p = subprocess.run(['bash', str(REPO / 'scripts' / script), *args], env=env, capture_output=True, text=True, timeout=60)
        calls = [json.loads(line)[1] for line in self.calls_file.read_text().splitlines()]
        return p, [c for c in calls if c[:2] != ['--user', 'show-environment'] and c[1:2] != ['is-active']]

    def install(self, *args):
        p, calls = self.sh('install.sh', '--no-smoke', *args)
        self.assertEqual(p.returncode, 0, p.stderr)
        return p, calls

    def test_fresh_install(self):
        p, calls = self.install()
        self.assertEqual((self.bin_dir / NAME).read_bytes(), (REPO / 'bin' / NAME).read_bytes())
        self.assertEqual(oct((self.bin_dir / NAME).stat().st_mode & 0o777), '0o755')
        for u in UNITS:
            self.assertEqual((self.unit_dir / u).read_bytes(), (REPO / 'systemd' / u).read_bytes())
            self.assertEqual(oct((self.unit_dir / u).stat().st_mode & 0o777), '0o644')
        self.assertEqual((self.conf_dir / 'stores').read_text(), (REPO / 'config/stores.example').read_text())
        self.assertEqual(calls, [['--user', 'daemon-reload'], ['--user', 'enable', '--now', NAME + '.timer', NAME + '.path']])
        self.assertFalse((self.state_dir / 'backup').exists())

    def test_unchanged_rerun_writes_and_restarts_nothing(self):
        self.install()
        before = {p: p.stat().st_mtime_ns for p in [self.bin_dir / NAME] + [self.unit_dir / u for u in UNITS]}
        p, calls = self.install()
        self.assertEqual(calls, [['--user', 'enable', '--now', NAME + '.timer', NAME + '.path']])
        self.assertEqual(before, {p: p.stat().st_mtime_ns for p in before})
        self.assertNotIn('installed ' + str(self.unit_dir), p.stderr)

    def test_update_keeps_the_old_copy_and_restarts_the_changed_timer(self):
        self.install()
        old = (self.unit_dir / (NAME + '.timer'))
        old.write_text(old.read_text().replace('OnUnitActiveSec=2min', 'OnUnitActiveSec=5min'))
        p, calls = self.install()
        self.assertEqual(calls, [['--user', 'daemon-reload'], ['--user', 'enable', '--now', NAME + '.timer', NAME + '.path'],
                                 ['--user', 'restart', NAME + '.timer']])
        (backup,) = list((self.state_dir / 'backup').iterdir())
        self.assertIn('OnUnitActiveSec=5min', (backup / (NAME + '.timer')).read_text())
        self.assertIn('OnUnitActiveSec=2min', old.read_text())

    def test_extra_store_is_listed_once(self):
        self.install('--extra-store', '~/lab/storage')
        self.install('--extra-store', '~/lab/storage', '--extra-store', '/srv/other/storage')
        lines = [l for l in (self.conf_dir / 'stores').read_text().splitlines() if l and not l.startswith('#')]
        self.assertEqual(lines, ['~/lab/storage', '/srv/other/storage'])
        p, _ = self.sh('install.sh', '--no-smoke', '--extra-store', 'relative/dir')
        self.assertNotEqual(p.returncode, 0)

    def test_dry_run_writes_nothing(self):
        p, calls = self.sh('install.sh', '--dry-run', '--extra-store', '/srv/x')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(calls, [])
        self.assertFalse(self.bin_dir.exists() or self.unit_dir.exists() or self.conf_dir.exists())
        self.assertIn('would install', p.stderr)

    def test_uninstall(self):
        self.install()
        (self.state_dir).mkdir(parents=True, exist_ok=True)
        p, calls = self.sh('uninstall.sh')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn(['--user', 'disable', '--now', NAME + '.timer', NAME + '.path'], calls)
        self.assertFalse((self.bin_dir / NAME).exists())
        self.assertEqual([u for u in UNITS if (self.unit_dir / u).exists()], [])
        self.assertTrue(self.conf_dir.exists() and self.state_dir.exists())
        p, calls = self.sh('uninstall.sh', '--purge')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertFalse(self.conf_dir.exists() or self.state_dir.exists())


if __name__ == '__main__':
    unittest.main()
