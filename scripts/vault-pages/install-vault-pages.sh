#!/usr/bin/env bash
# install-vault-pages.sh [--check|--uninstall] - install the units that keep the
# copies of the vault pages Kit reads current (root). bootstrap-vps.sh calls it;
# on a live box, after a merge that changes a unit file here or pages.txt:
#
#   sudo bash /srv/lifekit-stack/scripts/vault-pages/install-vault-pages.sh
#
# lifekit-vault-pages.path starts lifekit-vault-pages.service when a page in
# pages.txt is saved, and lifekit-vault-pages.timer every 5 minutes; the service
# runs vault-pages.sh from this checkout (REPO_DIR) as LIFEKIT_USER. The install
# creates the copies folder for LIFEKIT_USER and runs the service once, so it
# fails, unstamped, when the first copy or check does.
#
# --check (the deploy, no root) reports whether the installed units are the ones
# this checkout renders and both triggers are enabled; exit 1 when not.
# --uninstall stops, disables and removes the three units and the install stamp.
# The copies stay: the gateway still mounts them until the change is reverted
# (docs/runbook.md "Kit's vault pages" has the undo). Tests set INSTALL_ROOT (a
# prefix for every installed path; such a run needs no root) and SYSTEMCTL.
set -euo pipefail

LIFEKIT_USER="${LIFEKIT_USER:-lifekit}"
INSTALL_ROOT="${INSTALL_ROOT:-}"
SYSTEMCTL="${SYSTEMCTL:-systemctl}"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="${REPO_DIR:-$(cd "$HERE/../.." && pwd)}"
VAULT="${LIFEKIT_LIFE_DIR:-/srv/memory}"
UNIT_DIR="$INSTALL_ROOT/etc/systemd/system"
# The service's ReadWritePaths= and the gateway's mount source name the same folder.
COPY_DIR="$INSTALL_ROOT/srv/openclaw/cache/kit-vault-pages"
STAMP="${LIFEKIT_INSTALLED_DIR:-$INSTALL_ROOT/var/lib/lifekit/installed}/vault-pages"
UNITS=(lifekit-vault-pages.service lifekit-vault-pages.path lifekit-vault-pages.timer)
TRIGGERS=(lifekit-vault-pages.path lifekit-vault-pages.timer)

render() {
  local watch
  case "$1" in
    *.service)
      sed -e "s|__LIFEKIT_USER__|${LIFEKIT_USER}|g" -e "s|__REPO_DIR__|${REPO_DIR}|g" "$HERE/$1"
      ;;
    *.path)
      watch="$(bash "$HERE/vault-pages.sh" list | sed "s|^|PathChanged=${VAULT}/|")"
      WATCH="$watch" awk '$0 == "__PATH_CHANGED__" {print ENVIRON["WATCH"]; next} {print}' "$HERE/$1"
      ;;
    *) cat "$HERE/$1" ;;
  esac
}

if [[ "${1:-}" == "--check" ]]; then
  mismatch=0
  for u in "${UNITS[@]}"; do
    if cmp -s <(render "$u") "$UNIT_DIR/$u"; then
      echo "  $UNIT_DIR/$u: matches"
    elif [[ -f "$UNIT_DIR/$u" ]]; then
      echo "  $UNIT_DIR/$u: present but not what this checkout renders"
      mismatch=1
    else
      echo "  $UNIT_DIR/$u: absent"
      mismatch=1
    fi
  done
  for t in "${TRIGGERS[@]}"; do
    state="$("$SYSTEMCTL" is-enabled "$t" 2>&1 || true)"
    echo "  $t: $state"
    [[ "$state" == "enabled" ]] || mismatch=1
  done
  exit "$mismatch"
fi

if [[ -z "$INSTALL_ROOT" && $EUID -ne 0 ]]; then
  echo "Must run as root (sudo)." >&2
  exit 1
fi

if [[ "${1:-}" == "--uninstall" ]]; then
  for t in "${TRIGGERS[@]}"; do
    if [[ -f "$UNIT_DIR/$t" ]]; then "$SYSTEMCTL" disable --now "$t"; fi
  done
  for u in "${UNITS[@]}"; do rm -f "$UNIT_DIR/$u"; done
  "$SYSTEMCTL" daemon-reload
  rm -f "$STAMP"
  echo "removed: ${UNITS[*]} (the copies in $COPY_DIR stay)"
  exit 0
fi

install -d -m 755 "$UNIT_DIR"
for u in "${UNITS[@]}"; do
  render "$u" > "$UNIT_DIR/$u.new"
  chmod 644 "$UNIT_DIR/$u.new"
  mv -f "$UNIT_DIR/$u.new" "$UNIT_DIR/$u"
done
owner=()
[[ -z "$INSTALL_ROOT" ]] && owner=(-o "$LIFEKIT_USER" -g "$LIFEKIT_USER")
# Its parent too: install -d would make a missing one root-owned.
install -d "${owner[@]}" -m 755 "${COPY_DIR%/*}" "$COPY_DIR"
"$SYSTEMCTL" daemon-reload
"$SYSTEMCTL" enable --now "${TRIGGERS[@]}"
"$SYSTEMCTL" start lifekit-vault-pages.service

# Record the installed commit (issue 689; the release gauge reads it).
bash "$HERE/../lib/install-stamp.sh" vault-pages
echo "installed: ${UNITS[*]} (on each page save and every 5 minutes)"
