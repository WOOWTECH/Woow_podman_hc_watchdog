#!/usr/bin/env bash
# tests/fresh-host-e2e.sh: the package for real on a fresh host with no container, as a new device is.
# CI only (.github/workflows/fresh-host.yml): it uses sudo on a throwaway GitHub-hosted runner. Never run
# it on a machine that matters.
#
# 1. Rootless podman under a systemd user manager (linger on), and no container or healthcheck unit.
# 2. scripts/install.sh with its own smoke (podman-hc-watchdog --dry-run): must pass on that empty host.
# 3. The timer's first real run (1 minute after the install): the service must succeed, log
#    "nothing to heal" and write status.json without an error.
# 4. The normal path, unchanged: a container with a healthcheck whose timer was stopped by hand gets it
#    back, and a healthcheck timer of no container is stopped as an orphan.
# One PASS/FAIL line per check; the exit status is 1 when any check failed.
set -uo pipefail
REPO=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)
NAME=podman-hc-watchdog
# busybox 1.37.0 (multi-arch index), by digest; mirror.gcr.io serves the same digest if docker.io refuses.
DIGEST=sha256:5b0da975d434fb4475a57a353c505122dffbe8b066b7414a3a4391e20bc41028
IMAGES=("docker.io/library/busybox@$DIGEST" "mirror.gcr.io/library/busybox@$DIGEST")
ORPHAN=deadbeef00000000000000000000000000000000000000000000000000c0ffee

fails=0
pass() { printf 'PASS %s\n' "$*"; }
fail() {
  printf 'FAIL %s\n' "$*"
  fails=$((fails + 1))
}
check() {
  local what=$1
  shift
  if "$@"; then pass "$what"; else fail "$what"; fi
}
section() { printf '\n== %s\n' "$*"; }
die() {
  printf 'FAIL %s\n' "$*"
  exit 1
}
prop() { systemctl --user show "$1" -p "$2" --value; }
timer_active() { [[ $(systemctl --user is-active "$1.timer" 2>/dev/null) == active ]]; }
timer_gone() { ! timer_active "$1"; }
wait_timer() {
  local _
  for _ in $(seq 1 30); do
    timer_active "$1" && return 0
    sleep 1
  done
  return 1
}
hc_units() {
  systemctl --user list-units --all --plain --no-legend --type=timer,service 2>/dev/null |
    awk '$1 ~ /^[0-9a-f]{64}(-startup)?\.(timer|service)$/ {print $1}'
}
healthy() {
  local _
  for _ in $(seq 1 30); do
    [[ $(podman inspect -f '{{.State.Health.Status}}' "$1") == healthy ]] && return 0
    sleep 2
  done
  return 1
}
service_journal() {
  sudo journalctl --no-pager -o cat "_UID=$uid" "_SYSTEMD_USER_UNIT=$NAME.service" 2>/dev/null ||
    journalctl --user -u "$NAME.service" --no-pager -o cat 2>&1
}
watchdog() { python3 -I "$HOME/.local/bin/$NAME" "$@" 2>&1; }

[[ ${GITHUB_ACTIONS:-} == true ]] || die 'CI only: this script uses sudo on a throwaway runner'

# ---- 1. a fresh rootless podman host -------------------------------------------------------------
section '1. fresh host'
user=$(id -un)
uid=$(id -u)
sudo apt-get update -qq >/dev/null
sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -qq podman uidmap dbus-user-session >/dev/null ||
  die 'apt-get install podman'
printf '%s; %s\n' "$(podman --version)" "$(systemctl --version | head -n1)"
sudo loginctl enable-linger "$user"
for _ in $(seq 1 60); do
  [[ -S /run/user/$uid/systemd/private ]] && break
  sleep 1
done
[[ -S /run/user/$uid/systemd/private ]] || die 'the user manager did not start'
export XDG_RUNTIME_DIR=/run/user/$uid
export DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/$uid/bus
state=''
for _ in $(seq 1 30); do
  state=$(systemctl --user is-system-running 2>/dev/null) && break
  [[ $state == degraded ]] && break
  sleep 1
done
printf 'user manager: %s\n' "$state"
systemctl --user start dbus.socket
if ! podman unshare true 2>/dev/null; then
  # Ubuntu 24.04 restricts unprivileged user namespaces through AppArmor on some kernels.
  sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0 >/dev/null
  podman unshare true || die 'rootless podman cannot create a user namespace'
fi
check 'no container on the host' test -z "$(podman ps -aq)"
check 'no healthcheck unit on the host' test -z "$(hc_units)"

# ---- 2. install.sh and its own smoke ---------------------------------------------------------------
section '2. scripts/install.sh (with its smoke: podman-hc-watchdog --dry-run)'
out=$(bash "$REPO/scripts/install.sh" 2>&1)
rc=$?
printf '%s\n' "$out"
check 'install.sh exits 0 on the empty host' test "$rc" -eq 0
check 'its smoke reports an empty host: nothing to heal' grep -q 'nothing to heal' <<<"$out"
check "$NAME.timer is active" systemctl --user is-active --quiet "$NAME.timer"
check "$NAME.path is active" systemctl --user is-active --quiet "$NAME.path"

# ---- 3. the timer's first real run -------------------------------------------------------------------
section "3. the first run started by $NAME.timer (OnActiveSec=1min)"
ran=0
for _ in $(seq 1 60); do
  if [[ $(prop "$NAME.timer" LastTriggerUSecMonotonic) != 0 && $(prop "$NAME.service" ExecMainExitTimestampMonotonic) != 0 &&
    $(prop "$NAME.service" ActiveState) != activating ]]; then
    ran=1
    break
  fi
  sleep 5
done
systemctl --user show "$NAME.timer" -p LastTriggerUSec --no-pager
systemctl --user show "$NAME.service" -p Result -p ExecMainStatus -p ActiveState -p ExecMainExitTimestamp --no-pager
check 'the timer started the service and the run finished within 5 minutes' test "$ran" -eq 1
check 'the timer run succeeded (Result=success)' test "$(prop "$NAME.service" Result)" = success
check 'the timer run exited 0' test "$(prop "$NAME.service" ExecMainStatus)" = 0
check "$NAME.service is not failed" test "$(systemctl --user is-failed "$NAME.service")" != failed
journal=''
for _ in 1 2 3 4 5; do
  journal=$(service_journal)
  grep -q 'nothing to heal' <<<"$journal" && break
  sleep 2
done
printf '%s\n' "$journal"
check 'the timer run logged: nothing to heal' grep -q 'nothing to heal' <<<"$journal"
status=$HOME/.local/state/$NAME/status.json
[[ -f $status ]] && cat "$status"
check 'status.json: socket ok, empty host, no error' python3 -I -c '
import json, sys
s = json.load(open(sys.argv[1]))
sys.exit(0 if s.get("socket") == "ok" and s.get("empty_host") is True and "error" not in s else 1)' "$status"

# ---- 4. the normal path: a missing timer and an orphan -----------------------------------------------
section '4. a container with a healthcheck, then a missing timer and an orphan'
pulled=''
for ref in "${IMAGES[@]}"; do
  for _ in 1 2 3; do
    if podman pull -q "$ref" >/dev/null; then
      pulled=$ref
      break 2
    fi
    sleep 5
  done
done
[[ -n $pulled ]] || die 'could not pull busybox by digest'
podman run -d --name hc-e2e --network none --health-cmd true --health-interval 10s "$pulled" sleep 3600 >/dev/null ||
  die 'podman run hc-e2e'
cid=$(podman inspect -f '{{.Id}}' hc-e2e)
check 'podman made the healthcheck timer of the container' wait_timer "$cid"
check 'the container turns healthy' healthy hc-e2e

out=$(watchdog)
rc=$?
printf '%s\n' "$out"
check 'a run with one healthy container exits 0' test "$rc" -eq 0
check 'it counts 1 container and 1 timer, nothing to repair' \
  grep -q '1 running containers with a healthcheck, 1 healthcheck timers; orphans 0, missing 0' <<<"$out"

systemctl --user stop "$cid.timer"
check 'the timer is gone after a stop by hand' timer_gone "$cid"
sleep 2
# A healthcheck that is running at that moment makes the watchdog wait for its next run ("busy").
for _ in 1 2 3; do
  out=$(watchdog --min-age 0)
  rc=$?
  printf '%s\n' "$out"
  grep -q 'is busy' <<<"$out" || break
  sleep 3
done
check 'the healing run exits 0' test "$rc" -eq 0
check 'it recreated the missing timer' grep -q 'hc-e2e: healthcheck timer created' <<<"$out"
check 'the container has an active healthcheck timer again' wait_timer "$cid"

systemd-run --user --quiet --unit "$ORPHAN" --on-unit-inactive=1h /bin/true || fail 'systemd-run of an orphan timer'
check 'a healthcheck timer of no container exists' timer_active "$ORPHAN"
out=$(watchdog)
rc=$?
printf '%s\n' "$out"
check 'the orphan run exits 0' test "$rc" -eq 0
check 'it stopped the orphan' grep -q "stopped the orphan healthcheck units of ${ORPHAN:0:12}" <<<"$out"
check 'the orphan timer is gone' timer_gone "$ORPHAN"
check 'the container timer is still active' timer_active "$cid"
podman rm -f -t 0 hc-e2e >/dev/null || echo 'cleanup: podman rm -f failed (not a check)'

section 'result'
if ((fails)); then
  printf 'FAILED: %d check(s)\n' "$fails"
  exit 1
fi
echo 'all checks passed'
