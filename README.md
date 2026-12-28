# Woow_podman_hc_watchdog

English | [繁體中文](README_zh-TW.md)

`podman-hc-watchdog` keeps rootless podman's **healthcheck timers** working. It is not a container:
one Python script and three systemd user units.

## The problem

Podman 4.9 creates and removes each container's healthcheck timer (`<64-hex id>.timer` and
`.service`) through the systemd user manager's private socket, `$XDG_RUNTIME_DIR/systemd/private`.
When something replaces that socket file while the manager keeps listening on the old, unlinked
one, podman gets `ECONNREFUSED`:

- new containers get no healthcheck timer, so they never report healthy or unhealthy;
- removed containers leave timers behind that fail every interval;
- `HealthOnFailure=kill` cannot restart a stuck container.

It happened twice on WOOWTECH hosts in November 2026. The cause found: `systemd-analyze --user
verify` (systemd 255) starts a test manager that binds `$XDG_RUNTIME_DIR/systemd/private` too,
replacing the live socket and leaving a dead one behind. Run it only with `XDG_RUNTIME_DIR`
pointing at an empty temporary directory, as quadlet-lib's `ql_dryrun` and this repo's
`tests/verify-units.sh` do. `systemctl --user daemon-reexec` makes the manager bind the socket
again without touching running services.

## What it does

Every 2 minutes (`podman-hc-watchdog.timer`) and as soon as the socket file changes
(`podman-hc-watchdog.path`):

1. **Socket.** Probe it (3 tries, 2 s apart). When it refuses: save who is running now under
   `~/.local/state/podman-hc-watchdog/incidents/<time>/` (private files, to find the culprit), then
   `systemctl --user daemon-reexec`, at most once per 30 s and 6 times an hour, and probe again.
2. **Timers.** With a working socket:
   - *orphan*: a healthcheck timer whose container is in no podman store and has no `conmon`:
     stop it and reset-failed its service. If more than half of them (and more than 10) look
     orphaned, the lookup is wrong, not the timers: nothing is touched.
   - *missing*: a running container with a healthcheck, up for 2 minutes, without an active
     timer: create it with podman's own `systemd-run` arguments and start it as podman does.
     `HealthOnFailure=kill` containers get one `podman healthcheck run` first.
   - *empty host*: podman lists no container and there is no healthcheck unit (a new device):
     nothing to heal, the run succeeds. Healthcheck units while podman lists no container at all
     are left alone and the run fails: such an empty list may come from a podman that looks at the
     wrong store. A podman that fails, or answers without any container id, fails the run too.

It reads only these `podman inspect` fields: id, state, start time, healthcheck command and
interval, on-failure action and name, never the environment (env-type secrets live there).

## Files

| Path | Installed as |
|---|---|
| `bin/podman-hc-watchdog` | `~/.local/bin/podman-hc-watchdog` |
| `systemd/podman-hc-watchdog.service` (oneshot), `.timer`, `.path` | `~/.config/systemd/user/` |
| `config/stores.example` | `~/.config/podman-hc-watchdog/stores` (created if missing) |

## Install

As the user whose rootless containers it should watch (Ubuntu 24.04, podman 4.9.3, systemd 255,
`/usr/bin/python3`):

```bash
git clone https://github.com/WOOWTECH/Woow_podman_hc_watchdog.git
cd Woow_podman_hc_watchdog
scripts/install.sh
```

It installs the files that differ (a replaced file is copied to
`~/.local/state/podman-hc-watchdog/backup/<time>/` first), enables and starts the timer and the
path unit, and ends with one `podman-hc-watchdog --dry-run` that reports and changes nothing.
An unchanged re-run writes nothing. Options: `--extra-store DIR`, `--no-start`, `--no-smoke`,
`--dry-run`, `--yes` (accepted, nothing asks).

### Extra stores

A timer counts as an orphan only when its container is in no store the watchdog knows. The
default store (`~/.local/share/containers/storage`) is always known. If containers also run from
another graph root (`podman --root DIR`, for example a lab or restore-test store), list it so its
healthcheck timers are not stopped:

```bash
scripts/install.sh --extra-store ~/lab/containers/storage
```

or edit `~/.config/podman-hc-watchdog/stores` (one path per line, `#` comments, `~` allowed).

## Operations

```bash
systemctl --user list-timers podman-hc-watchdog.timer
journalctl --user -u podman-hc-watchdog.service          # every run
cat ~/.local/state/podman-hc-watchdog/actions.log        # only what it changed
python3 -I ~/.local/bin/podman-hc-watchdog --dry-run     # report, change nothing
```

`status.json` in the state directory holds the last run's result.

## Uninstall

`scripts/uninstall.sh` stops and disables the timer and the path unit and deletes the units and
the script; `--purge` also deletes the state directory (incident captures, actions log, backups)
and `~/.config/podman-hc-watchdog`. Afterwards nothing repairs the healthcheck timers when the
socket is replaced.

## Tests

`tests/test_watchdog.py` runs the script against fake `podman`, `systemctl` and `systemd-run`
(`tests/fakecmd.py`) in a temporary HOME, runtime directory and `/proc`; `tests/test_install.py`
runs the installer and uninstaller in temporary directories; `tests/verify-units.sh` runs
`systemd-analyze --user verify` with a temporary `XDG_RUNTIME_DIR`. CI also runs shellcheck.
`tests/fresh-host-e2e.sh` (CI only, `.github/workflows/fresh-host.yml`; it uses sudo on the
throwaway runner) installs the package for real on a fresh runner with rootless podman and no
container, waits for the timer's first run, then checks that a missing timer is recreated and an
orphan is stopped.

## License

MIT, see [LICENSE](LICENSE).
