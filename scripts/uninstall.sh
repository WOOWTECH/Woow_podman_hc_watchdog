#!/usr/bin/env bash
# scripts/uninstall.sh: remove podman-hc-watchdog for this user.
#
#   scripts/uninstall.sh [--purge] [--dry-run]
#
#   --purge    also delete ~/.local/state/podman-hc-watchdog (incident captures, actions log,
#              backups) and ~/.config/podman-hc-watchdog (the stores list)
#   --dry-run  report what would be removed
#
# Stops and disables the timer and the path unit, then deletes the three units and
# ~/.local/bin/podman-hc-watchdog. Afterwards nothing repairs the healthcheck timers when the
# private systemd socket is replaced.
set -euo pipefail
BIN_DIR=${PODMAN_HC_WATCHDOG_BIN_DIR:-$HOME/.local/bin}
UNIT_DIR=${PODMAN_HC_WATCHDOG_UNIT_DIR:-$HOME/.config/systemd/user}
CONF_DIR=${PODMAN_HC_WATCHDOG_CONF_DIR:-$HOME/.config/podman-hc-watchdog}
STATE_DIR=${PODMAN_HC_WATCHDOG_STATE_DIR:-$HOME/.local/state/podman-hc-watchdog}
SYSTEMCTL=${PODMAN_HC_WATCHDOG_SYSTEMCTL:-systemctl}
NAME=podman-hc-watchdog

info() { printf '%s: %s\n' "${0##*/}" "$*" >&2; }
die() { printf '%s: ERROR: %s\n' "${0##*/}" "$*" >&2; exit 1; }

purge=0 dry=0
while (($#)); do
  case $1 in
    --purge) purge=1 ;;
    --dry-run) dry=1 ;;
    -h | --help) sed -n '2,13p' "$0"; exit 0 ;;
    *) die "unknown option $1 (see --help)" ;;
  esac
  shift
done
[[ $(id -u) != 0 ]] || die "run this as the user it was installed for, not as root"

files=("$UNIT_DIR/$NAME.timer" "$UNIT_DIR/$NAME.path" "$UNIT_DIR/$NAME.service" "$BIN_DIR/$NAME")
dirs=()
((purge)) && dirs=("$STATE_DIR" "$CONF_DIR")
if ((dry)); then
  info "[dry-run] would stop and disable $NAME.timer $NAME.path, and delete: ${files[*]} ${dirs[*]}"
  exit 0
fi
"$SYSTEMCTL" --user disable --now "$NAME.timer" "$NAME.path" 2>/dev/null || true
"$SYSTEMCTL" --user stop "$NAME.service" 2>/dev/null || true
for f in "${files[@]}"; do
  if [[ -e $f ]]; then rm -f -- "$f" && info "deleted $f"; fi
done
for d in "${dirs[@]}"; do
  case $d in */podman-hc-watchdog) ;; *) die "refusing to delete $d (not a podman-hc-watchdog directory)" ;; esac
  if [[ -d $d ]]; then rm -rf -- "$d" && info "deleted $d"; fi
done
"$SYSTEMCTL" --user daemon-reload
"$SYSTEMCTL" --user reset-failed "$NAME.service" 2>/dev/null || true
if ((purge)); then
  info "removed, with its state and settings"
else
  info "removed; kept $STATE_DIR and $CONF_DIR (--purge deletes them)"
fi
