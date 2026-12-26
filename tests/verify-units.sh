#!/usr/bin/env bash
# tests/verify-units.sh: systemd-analyze --user verify the three units, ALWAYS with XDG_RUNTIME_DIR set
# to an empty temporary directory. With the real one, systemd 255's test manager binds
# $XDG_RUNTIME_DIR/systemd/private and replaces the live manager's socket: the very failure the
# watchdog repairs. Any output counts as a failure.
set -euo pipefail
REPO=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)
rt=$(mktemp -d "${TMPDIR:-/tmp}/verify-rt.XXXXXX")
units=$(mktemp -d "${TMPDIR:-/tmp}/verify-units.XXXXXX")
trap 'rm -rf -- "$rt" "$units"' EXIT
cp -p "$REPO"/systemd/podman-hc-watchdog.service "$REPO"/systemd/podman-hc-watchdog.timer \
  "$REPO"/systemd/podman-hc-watchdog.path "$units/"
rc=0
out=$(XDG_RUNTIME_DIR=$rt SYSTEMD_UNIT_PATH="$units:" systemd-analyze --user verify --man=no --generators=no \
  "$units/podman-hc-watchdog.service" "$units/podman-hc-watchdog.timer" "$units/podman-hc-watchdog.path" 2>&1) || rc=$?
if ((rc != 0)) || [[ -n $out ]]; then
  printf '%s\n' "$out" >&2
  echo "FAIL systemd-analyze verify (rc=$rc)" >&2
  exit 1
fi
echo "ok   systemd-analyze --user verify: 3 units"
