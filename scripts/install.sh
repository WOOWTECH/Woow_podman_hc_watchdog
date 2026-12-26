#!/usr/bin/env bash
# scripts/install.sh: install or update podman-hc-watchdog for this user (systemd --user).
#
#   scripts/install.sh [--extra-store DIR]... [--no-start] [--no-smoke] [--dry-run] [--yes]
#
#   --extra-store DIR  list DIR in ~/.config/podman-hc-watchdog/stores: the graph root of another
#                      `podman --root DIR` whose containers' healthcheck timers are not orphans
#   --no-start         install the files and daemon-reload only; do not enable the timer and path
#   --no-smoke         skip the final `podman-hc-watchdog --dry-run`
#   --dry-run          report what would change; change nothing
#   --yes              nothing asks; accepted so release installers can pass it
#
# Installs ~/.local/bin/podman-hc-watchdog and podman-hc-watchdog.{service,timer,path} in
# ~/.config/systemd/user, then enables and starts the timer (every 2 minutes) and the path unit
# (when the private socket file changes). Unchanged files are left alone; a replaced file is
# copied to ~/.local/state/podman-hc-watchdog/backup/<time>/ first. The watchdog itself is a
# oneshot service: an update takes effect at its next run and stops nothing.
set -euo pipefail
REPO=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)
# Overrides for the tests (temporary directories, a fake systemctl); the defaults are the real paths.
BIN_DIR=${PODMAN_HC_WATCHDOG_BIN_DIR:-$HOME/.local/bin}
UNIT_DIR=${PODMAN_HC_WATCHDOG_UNIT_DIR:-$HOME/.config/systemd/user}
CONF_DIR=${PODMAN_HC_WATCHDOG_CONF_DIR:-$HOME/.config/podman-hc-watchdog}
STATE_DIR=${PODMAN_HC_WATCHDOG_STATE_DIR:-$HOME/.local/state/podman-hc-watchdog}
SYSTEMCTL=${PODMAN_HC_WATCHDOG_SYSTEMCTL:-systemctl}
PODMAN=${PODMAN_HC_WATCHDOG_PODMAN:-/usr/bin/podman}
PYTHON=/usr/bin/python3
NAME=podman-hc-watchdog
UNITS=("$NAME.service" "$NAME.timer" "$NAME.path")

info() { printf '%s: %s\n' "${0##*/}" "$*" >&2; }
die() { printf '%s: ERROR: %s\n' "${0##*/}" "$*" >&2; exit 1; }

dry=0 no_start=0 no_smoke=0
extra=()
while (($#)); do
  case $1 in
    --extra-store) extra+=("${2:?--extra-store needs a directory}"); shift ;;
    --no-start) no_start=1 ;;
    --no-smoke) no_smoke=1 ;;
    --dry-run) dry=1 ;;
    --yes) ;;
    -h | --help) sed -n '2,19p' "$0"; exit 0 ;;
    *) die "unknown option $1 (see --help)" ;;
  esac
  shift
done

# ---- 1. preflight --------------------------------------------------------------------------
[[ $(id -u) != 0 ]] || die "run this as the user whose rootless podman containers it should watch, not as root"
[[ -x $PYTHON ]] || die "$PYTHON not found (the units run the watchdog with it)"
[[ -x $PODMAN ]] || die "$PODMAN not found"
"$PYTHON" -I -c 'import ast, sys; ast.parse(open(sys.argv[1]).read())' "$REPO/bin/$NAME" || die "bin/$NAME does not parse"
if ((!dry)); then
  "$SYSTEMCTL" --user show-environment >/dev/null 2>&1 ||
    die "no systemd user manager reachable: log in as this user (ssh or console, not su), or export XDG_RUNTIME_DIR=/run/user/$(id -u)"
fi

# ---- 2. files ------------------------------------------------------------------------------
stamp=$(date +%Y%m%d-%H%M%S)
changed=() updated=()
# put <src> <dst> <mode>: install when the bytes differ; keep a copy of what it replaces
put() {
  local src=$1 dst=$2 mode=$3 tmp
  if [[ -f $dst ]] && cmp -s -- "$src" "$dst"; then
    if [[ $(stat -c %a -- "$dst") != "$mode" ]]; then
      if ((dry)); then info "[dry-run] would chmod $mode $dst"; else chmod "$mode" "$dst"; fi
    fi
    return 0
  fi
  changed+=("$dst")
  if ((dry)); then
    if [[ -e $dst ]]; then info "[dry-run] would update $dst"; else info "[dry-run] would install $dst"; fi
    return 0
  fi
  mkdir -p -- "${dst%/*}"
  if [[ -e $dst ]]; then
    updated+=("$dst")
    mkdir -p -- "$STATE_DIR/backup/$stamp"
    chmod 700 "$STATE_DIR" "$STATE_DIR/backup" "$STATE_DIR/backup/$stamp"
    cp -p -- "$dst" "$STATE_DIR/backup/$stamp/"
  fi
  tmp=$(mktemp "${dst%/*}/.${dst##*/}.XXXXXX")
  cp -- "$src" "$tmp"
  chmod "$mode" "$tmp"
  mv -f -- "$tmp" "$dst"
  info "installed $dst"
}

put "$REPO/bin/$NAME" "$BIN_DIR/$NAME" 755
for u in "${UNITS[@]}"; do put "$REPO/systemd/$u" "$UNIT_DIR/$u" 644; done

stores=$CONF_DIR/stores
if [[ ! -f $stores ]]; then
  if ((dry)); then
    info "[dry-run] would create $stores (no extra store)"
  else
    mkdir -p -- "$CONF_DIR"
    cp -- "$REPO/config/stores.example" "$stores"
    chmod 644 "$stores"
    info "created $stores (no extra store)"
  fi
fi
for d in "${extra[@]}"; do
  # shellcheck disable=SC2088 # a literal ~/ prefix: the watchdog expands it
  [[ $d == /* || $d == '~/'* ]] || die "--extra-store $d: give an absolute path (or ~/...)"
  [[ -d ${d/#\~/$HOME} ]] || info "note: $d does not exist (yet)"
  if [[ -f $stores ]] && grep -qxF -- "$d" "$stores"; then continue; fi
  if ((dry)); then info "[dry-run] would add $d to $stores"; continue; fi
  printf '%s\n' "$d" >>"$stores"
  info "added $d to $stores"
done

if ((dry)); then
  info "dry-run complete; nothing was changed${changed[*]:+ (would change: ${changed[*]})}"
  exit 0
fi

# ---- 3. units --------------------------------------------------------------------------------
unit_changed=0
for f in "${changed[@]}"; do [[ $f == "$UNIT_DIR"/* ]] && unit_changed=1; done
if ((unit_changed)); then "$SYSTEMCTL" --user daemon-reload; fi
if ((no_start)); then
  info "installed; not enabled (--no-start). Enable with: systemctl --user enable --now $NAME.timer $NAME.path"
  exit 0
fi
"$SYSTEMCTL" --user enable --now "$NAME.timer" "$NAME.path"
# An active timer or path unit keeps its old trigger until it is restarted.
for u in "$NAME.timer" "$NAME.path"; do
  for f in "${updated[@]}"; do
    if [[ $f == "$UNIT_DIR/$u" ]]; then "$SYSTEMCTL" --user restart "$u"; fi
  done
done
for u in "$NAME.timer" "$NAME.path"; do
  "$SYSTEMCTL" --user is-active --quiet "$u" || die "$u is not active (systemctl --user status $u)"
done

# ---- 4. smoke: one run that reports and changes nothing ----------------------------------------
if ((!no_smoke)); then
  "$PYTHON" -I "$BIN_DIR/$NAME" --dry-run || die "$NAME --dry-run failed (see above)"
fi
info "installed: $NAME.timer (every 2 minutes) and $NAME.path are active; log: journalctl --user -u $NAME.service"
