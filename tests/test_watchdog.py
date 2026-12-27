"""bin/podman-hc-watchdog against fake podman/systemctl/systemd-run (tests/fakecmd.py).

Each test builds a temporary HOME, XDG_RUNTIME_DIR and /proc, a scenario (containers, healthcheck units),
runs the watchdog once and checks the commands it ran: orphan timers are stopped, timers of containers in
an extra store or with a conmon are left alone, missing timers are created with podman's own systemd-run
arguments, --dry-run changes nothing, and a refused socket is captured without a daemon-reexec loop.
An empty host (no container, no healthcheck unit) succeeds; a failing podman, or an answer without any id,
fails the run.
"""
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
import unittest

REPO = Path(__file__).resolve().parents[1]
BIN = REPO / 'bin/podman-hc-watchdog'
FAKE = REPO / 'tests/fakecmd.py'
COMMANDS = ('podman', 'systemctl', 'systemd-run', 'ps', 'ss', 'journalctl', 'loginctl')


def cid(n):
    return ('%x' % n).rjust(64, 'a')


def inspect_line(i, started, on_failure='none', interval='30s', name=None):
    return '\t'.join([i, 'true', str(int(started)), 'CMD-SHELL', interval, on_failure, name or 'c-' + i[-4:]])


class Watchdog(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        t = Path(self.tmp.name)
        self.home, self.run_dir, self.proc, self.fakebin = t / 'home', t / 'run', t / 'proc', t / 'bin'
        for d in (self.home, self.run_dir / 'systemd', self.proc, self.fakebin):
            d.mkdir(parents=True)
        for c in COMMANDS:
            w = self.fakebin / c
            w.write_text('#!/bin/sh\nexec %s -I %s %s "$@"\n' % (sys.executable, FAKE, c))
            w.chmod(0o755)
        self.calls_file, self.scenario_file = t / 'calls.jsonl', t / 'scenario.json'
        self.sock_path = self.run_dir / 'systemd/private'
        self.listener = None

    def tearDown(self):
        if self.listener:
            self.listener.close()
        self.tmp.cleanup()

    def listen(self):
        self.listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.listener.bind(str(self.sock_path))
        self.listener.listen(16)

    def run_watchdog(self, scenario, *args):
        self.scenario_file.write_text(json.dumps(scenario))
        self.calls_file.write_text('')
        env = dict(HOME=str(self.home), XDG_RUNTIME_DIR=str(self.run_dir), PATH='%s:/usr/bin:/bin' % self.fakebin,
                   FAKE_CALLS=str(self.calls_file), FAKE_SCENARIO=str(self.scenario_file),
                   PODMAN_HC_WATCHDOG_PODMAN=str(self.fakebin / 'podman'),
                   PODMAN_HC_WATCHDOG_SYSTEMCTL=str(self.fakebin / 'systemctl'),
                   PODMAN_HC_WATCHDOG_SYSTEMD_RUN=str(self.fakebin / 'systemd-run'),
                   PODMAN_HC_WATCHDOG_PROC=str(self.proc))
        p = subprocess.run([sys.executable, '-I', str(BIN), '--socket', str(self.sock_path), *args],
                           env=env, capture_output=True, text=True, timeout=120)
        calls = [json.loads(line) for line in self.calls_file.read_text().splitlines()]
        return p, calls

    def acting(self, calls):
        """The calls that change something."""
        out = []
        for name, args in calls:
            rest = [a for a in args if a != '--user']
            if name == 'systemd-run' or (name == 'systemctl' and rest[:1] and rest[0] in (
                    'stop', 'reset-failed', 'restart', 'daemon-reexec', '--job-mode=fail')):
                out.append([name, args])
            elif name == 'podman' and args[:2] == ['healthcheck', 'run']:
                out.append([name, args])
        return out

    @property
    def state(self):
        return self.home / '.local/state/podman-hc-watchdog'

    # ---- orphans -------------------------------------------------------------------------------
    def orphan_scenario(self):
        known, orphan = cid(1), cid(2)
        return known, orphan, dict(ps_a=[known], units=[
            '%s.timer loaded active waiting x' % known, '%s.service loaded inactive dead x' % known,
            '%s.timer loaded active waiting x' % orphan, '%s.service loaded failed failed x' % orphan])

    def test_orphan_timer_is_stopped(self):
        self.listen()
        known, orphan, sc = self.orphan_scenario()
        p, calls = self.run_watchdog(sc)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(self.acting(calls), [
            ['systemctl', ['--user', 'stop', orphan + '.timer']],
            ['systemctl', ['--user', 'reset-failed', orphan + '.service', orphan + '.timer']]])
        self.assertIn('orphans 1, missing 0', p.stdout)
        status = json.loads((self.state / 'status.json').read_text())
        self.assertEqual((status['socket'], status['orphans']), ('ok', 1))
        self.assertIn('stopped the orphan healthcheck units of %s' % orphan[:12], (self.state / 'actions.log').read_text())

    def test_container_in_an_extra_store_is_not_an_orphan(self):
        self.listen()
        known, orphan, sc = self.orphan_scenario()
        extra = self.home / 'lab/storage'
        (extra / 'overlay-containers').mkdir(parents=True)
        (extra / 'overlay-containers/containers.json').write_text(json.dumps([{'id': orphan}]))
        conf = self.home / '.config/podman-hc-watchdog'
        conf.mkdir(parents=True)
        (conf / 'stores').write_text('# extra stores\n\n~/lab/storage   # the lab\n')
        p, calls = self.run_watchdog(sc)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(self.acting(calls), [])
        self.assertIn('orphans 0', p.stdout)

    def test_volatile_container_of_the_default_store_is_not_an_orphan(self):
        self.listen()
        known, orphan, sc = self.orphan_scenario()
        d = self.home / '.local/share/containers/storage/overlay-containers'
        d.mkdir(parents=True)
        (d / 'volatile-containers.json').write_text(json.dumps([{'id': orphan}]))
        p, calls = self.run_watchdog(sc)
        self.assertEqual(self.acting(calls), [])

    def test_container_with_a_conmon_is_not_an_orphan(self):
        self.listen()
        known, orphan, sc = self.orphan_scenario()
        (self.proc / '4242').mkdir()
        (self.proc / '4242/cmdline').write_bytes(b'\0'.join([b'/usr/bin/conmon', b'--api-version', b'1', b'-c',
                                                             orphan.encode(), b'-u', orphan.encode(), b'']))
        p, calls = self.run_watchdog(sc)
        self.assertEqual(self.acting(calls), [])

    def test_without_an_extra_store_the_lab_container_is_an_orphan(self):
        # The same lab store as above, but not listed: the default is the normal store only.
        self.listen()
        known, orphan, sc = self.orphan_scenario()
        extra = self.home / 'lab/storage/overlay-containers'
        extra.mkdir(parents=True)
        (extra / 'containers.json').write_text(json.dumps([{'id': orphan}]))
        p, calls = self.run_watchdog(sc)
        self.assertEqual(len(self.acting(calls)), 2)

    def test_many_orphans_at_once_touch_nothing(self):
        self.listen()
        known = cid(1)
        units = ['%s.timer loaded active waiting x' % known]
        units += ['%s.timer loaded active waiting x' % cid(100 + i) for i in range(12)]
        p, calls = self.run_watchdog(dict(ps_a=[known], units=units))
        self.assertEqual(self.acting(calls), [])
        self.assertIn('not plausible', p.stdout)

    def test_no_container_listed_means_no_decision(self):
        self.listen()
        p, calls = self.run_watchdog(dict(ps_a=[], units=['%s.timer loaded active waiting x' % cid(2)]))
        self.assertEqual(p.returncode, 1)
        self.assertEqual(self.acting(calls), [])
        self.assertIn('listed no container', p.stdout)

    # ---- an empty host, a failing podman -----------------------------------------------------------
    def test_empty_host_is_healthy(self):
        # No container and no healthcheck unit (a new device, a test runner): nothing to heal, exit 0, in a
        # real run (the timer's) and in the --dry-run that install.sh ends with.
        self.listen()
        p, calls = self.run_watchdog(dict(ps_a=[], ps_running=[], units=[]))
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(self.acting(calls), [])
        self.assertIn('nothing to heal', p.stdout)
        self.assertIn('orphans 0, missing 0', p.stdout)
        status = json.loads((self.state / 'status.json').read_text())
        self.assertEqual((status['socket'], status.get('empty_host'), status.get('error')), ('ok', True, None))
        p, calls = self.run_watchdog(dict(ps_a=[], units=[]), '--dry-run')
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(self.acting(calls), [])
        self.assertIn('nothing to heal', p.stdout)

    def test_failing_podman_is_an_error(self):
        self.listen()
        known, orphan, sc = self.orphan_scenario()
        sc.update(ps_a_rc=125, ps_a_err='Error: cannot open the store')
        p, calls = self.run_watchdog(sc)
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertEqual(self.acting(calls), [])
        self.assertIn('error: podman ps -a: rc=125 Error: cannot open the store', p.stdout)
        self.assertIn('podman ps -a: rc=125', json.loads((self.state / 'status.json').read_text())['error'])
        # Without any healthcheck unit as well: an empty host is one where podman answers.
        p, calls = self.run_watchdog(dict(units=[], ps_a_rc=125), '--dry-run')
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertNotIn('nothing to heal', p.stdout)

    def test_an_answer_without_ids_is_an_error(self):
        self.listen()
        known, orphan, sc = self.orphan_scenario()
        sc['ps_a_raw'] = 'Error: the store is being migrated'
        p, calls = self.run_watchdog(sc)
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertEqual(self.acting(calls), [])
        self.assertIn('podman ps -a: no container id in its answer: Error: the store is being migrated', p.stdout)
        p, calls = self.run_watchdog(dict(ps_a=[cid(7)], ps_running_raw='garbage', units=[]))
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn('podman ps: no container id in its answer: garbage', p.stdout)

    # ---- missing timers --------------------------------------------------------------------------
    def missing_scenario(self, started, on_failure='none'):
        m = cid(7)
        return m, dict(ps_a=[m], ps_running=[m], units=[], manager_env='HOME=/x\nPATH=/usr/local/bin:/usr/bin\n',
                       inspect={m: inspect_line(m, started, on_failure, name='web')})

    def test_missing_timer_is_created(self):
        self.listen()
        m, sc = self.missing_scenario(time.time() - 3600)
        p, calls = self.run_watchdog(sc)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(self.acting(calls), [
            ['systemd-run', ['--property', 'LogLevelMax=notice', '--user', '--setenv=PATH=/usr/local/bin:/usr/bin',
                             '--unit', m, '--on-unit-inactive=30s', '--timer-property=AccuracySec=1s',
                             str(self.fakebin / 'podman'), 'healthcheck', 'run', m]],
            ['systemctl', ['--user', '--job-mode=fail', 'restart', m + '.service']]])
        self.assertIn('web: healthcheck timer created (every 30s)', (self.state / 'actions.log').read_text())

    def test_path_comes_from_the_timers_podman_made(self):
        self.listen()
        m, sc = self.missing_scenario(time.time() - 3600)
        other = cid(8)
        sc['ps_a'].append(other)
        sc['units'] = ['%s.timer loaded active waiting x' % other, '%s.service loaded inactive dead x' % other]
        sc['show_env'] = {other + '.service': 'PATH=/opt/podman/bin:/usr/bin'}
        p, calls = self.run_watchdog(sc)
        run = [a for n, a in self.acting(calls) if n == 'systemd-run']
        self.assertIn('--setenv=PATH=/opt/podman/bin:/usr/bin', run[0])

    def test_young_container_waits(self):
        self.listen()
        m, sc = self.missing_scenario(time.time() - 10)
        p, calls = self.run_watchdog(sc)
        self.assertEqual(self.acting(calls), [])
        self.assertIn('missing 0', p.stdout)

    def test_kill_policy_gets_one_check_first(self):
        self.listen()
        m, sc = self.missing_scenario(time.time() - 3600, on_failure='kill')
        p, calls = self.run_watchdog(sc)
        acting = self.acting(calls)
        self.assertEqual(acting[0], ['podman', ['healthcheck', 'run', m]])
        self.assertEqual(acting[1][0], 'systemd-run')

    def test_dry_run_changes_nothing(self):
        self.listen()
        known, orphan, sc = self.orphan_scenario()
        m = cid(7)
        sc['ps_a'].append(m)
        sc['ps_running'] = [m]
        sc['inspect'] = {m: inspect_line(m, time.time() - 3600, name='web')}
        p, calls = self.run_watchdog(sc, '--dry-run')
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(self.acting(calls), [])
        self.assertIn('dry-run: would stop orphan', p.stdout)
        self.assertIn('dry-run: would create the healthcheck timer of web', p.stdout)
        self.assertFalse((self.state / 'status.json').exists())
        self.assertFalse((self.state / 'actions.log').exists())

    # ---- the socket ------------------------------------------------------------------------------
    def test_refused_socket_is_captured_without_reexec(self):
        p, calls = self.run_watchdog(dict(ps_a=[cid(1)]), '--no-reexec')
        self.assertEqual(p.returncode, 1)
        self.assertEqual(self.acting(calls), [])
        self.assertIn('timers not reconciled', p.stdout)
        (incident,) = list((self.state / 'incidents').iterdir())
        self.assertIn('probe errors', (incident / 'summary.txt').read_text())
        self.assertEqual(oct(incident.stat().st_mode & 0o777), '0o700')

    def test_reexec_is_rate_limited(self):
        self.state.mkdir(parents=True)
        (self.state / 'reexec-times').write_text('%f\n' % (time.time() - 5))
        p, calls = self.run_watchdog(dict(ps_a=[cid(1)]))
        self.assertEqual(p.returncode, 1)
        self.assertEqual(self.acting(calls), [])
        self.assertIn('not re-executing now', p.stdout)


if __name__ == '__main__':
    unittest.main()
