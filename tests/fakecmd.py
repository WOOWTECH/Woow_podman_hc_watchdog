"""Stand-in for podman, systemctl, systemd-run, ps, ss, journalctl and loginctl in the tests.

Called as `fakecmd.py <name> <args...>` by small wrappers the tests write. It appends [name, args] to the
JSON-lines file $FAKE_CALLS and answers from the JSON scenario in $FAKE_SCENARIO:
  ps_a        ids `podman ps -a` lists            ps_running  ids `podman ps -q` lists
  ps_a_raw, ps_running_raw  print this text instead of the ids (an answer that is no id list)
  ps_a_rc     exit status of `podman ps -a` (it then prints ps_a_err on stderr)
  inspect     {id: "<the 7 tab-separated INSPECT fields>"}
  units       `systemctl list-units` lines ("NAME LOAD ACTIVE SUB DESCRIPTION")
  show_env    {unit: "PATH=..."}                  manager_env `systemctl show-environment` text
  healthcheck_rc  exit status of `podman healthcheck run`
Everything else succeeds silently.
"""
import json
import os
import sys

name, args = sys.argv[1], sys.argv[2:]
with open(os.environ['FAKE_CALLS'], 'a') as f:
    f.write(json.dumps([name, args]) + '\n')
with open(os.environ['FAKE_SCENARIO']) as f:
    sc = json.load(f)

if name == 'podman':
    if args[:2] == ['ps', '-a']:
        if sc.get('ps_a_rc'):
            print(sc.get('ps_a_err', 'Error: podman failed'), file=sys.stderr)
            sys.exit(sc['ps_a_rc'])
        print(sc['ps_a_raw'] if 'ps_a_raw' in sc else '\n'.join(sc.get('ps_a', [])))
    elif args[:2] == ['ps', '-q']:
        print(sc['ps_running_raw'] if 'ps_running_raw' in sc else '\n'.join(sc.get('ps_running', [])))
    elif args[:1] == ['inspect']:
        ids = [a for a in args if len(a) == 64]
        print('\n'.join(sc.get('inspect', {})[i] for i in ids if i in sc.get('inspect', {})))
    elif args[:2] == ['healthcheck', 'run']:
        sys.exit(sc.get('healthcheck_rc', 0))
elif name == 'systemctl':
    rest = [a for a in args if a != '--user']
    if rest[:1] == ['list-units']:
        print('\n'.join(sc.get('units', [])))
    elif rest[:1] == ['show'] and '--value' in rest:
        print(sc.get('show_env', {}).get(rest[-1], ''))
    elif rest[:1] == ['show-environment']:
        print(sc.get('manager_env', 'PATH=/usr/bin:/bin'))
sys.exit(0)
