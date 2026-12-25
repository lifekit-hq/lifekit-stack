#!/usr/bin/env bash
# install-funnel.sh - make the node's public Tailscale Funnel exactly
# compose/edge/funnel.json, in one write (docs/runbook.md "Public Funnel").
# Root, on every change to the declaration; re-running converges:
#
#   sudo bash /srv/lifekit-stack/scripts/funnel/install-funnel.sh
#
# The declared ports get the declared paths and Funnel on, Funnel goes off
# everywhere else, and every tailnet-only port stays as it was. One LocalAPI
# write with If-Match replaces the whole config, so no path is dropped and
# Funnel is never off along the way (scripts/funnel/funnel.py). Before a write
# the live config is saved, root-only, under /var/lib/lifekit/funnel/; the
# apply prints the undo:
#
#   sudo bash /srv/lifekit-stack/scripts/funnel/install-funnel.sh --restore <saved file>
#
# Read-only, any account (the deploy runs --check on every deploy):
#   --check   exit 0 when the live Funnel is the declaration, 1 when it differs
#             (each difference on stdout), 2 when either cannot be read
#   --print   what an apply would write, without writing
#
# Env: FUNNEL_DECLARATION (default compose/edge/funnel.json in this checkout),
# FUNNEL_BACKUP_DIR (default /var/lib/lifekit/funnel), TAILSCALED_SOCKET.
# Tests set INSTALL_ROOT, which skips the root check.

set -euo pipefail

REPO_DIR="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../.." && pwd)"
DECLARATION="${FUNNEL_DECLARATION:-${REPO_DIR}/compose/edge/funnel.json}"
BACKUP_DIR="${FUNNEL_BACKUP_DIR:-${INSTALL_ROOT:-}/var/lib/lifekit/funnel}"
FUNNEL=(python3 "${REPO_DIR}/scripts/funnel/funnel.py")

die() { echo "install-funnel: $*" >&2; exit 2; }
need_root() { [[ -n "${INSTALL_ROOT:-}" || $EUID -eq 0 ]] || die "must run as root (sudo): tailscaled takes a path handler from root only"; }

case "${1-}" in
  --check) exec "${FUNNEL[@]}" check --declaration "${DECLARATION}" ;;
  --print) exec "${FUNNEL[@]}" plan --declaration "${DECLARATION}" ;;
  --restore)
    [[ $# -eq 2 ]] || die "usage: sudo $0 --restore <saved serve config>"
    need_root
    exec "${FUNNEL[@]}" restore "$2" --declaration "${DECLARATION}"
    ;;
  "")
    need_root
    "${FUNNEL[@]}" apply --declaration "${DECLARATION}" --backup-dir "${BACKUP_DIR}"
    # An edited copy (FUNNEL_DECLARATION, the runbook's pause at once) is not
    # this checkout's declaration, so it must not mark the component current.
    if [[ "${DECLARATION}" -ef "${REPO_DIR}/compose/edge/funnel.json" ]]; then
      bash "${REPO_DIR}/scripts/lib/install-stamp.sh" funnel
    else
      echo "install-funnel: applied ${DECLARATION}, not this checkout's declaration; funnel is not stamped"
    fi
    ;;
  *) die "usage: sudo $0 [--check | --print | --restore <saved serve config>]" ;;
esac
