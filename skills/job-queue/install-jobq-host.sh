#!/usr/bin/env bash
# install-jobq-host.sh — put `jobq` on the host PATH (root). bootstrap-vps.sh
# calls it; on a live box run it alone:
#
#   sudo bash /srv/lifekit-stack/skills/job-queue/install-jobq-host.sh
#
# The command runs this checkout's jobq.py, so a deploy updates it, on the
# gateway's queue (/var/lib/lifekit/job-queue). The caller must be in the
# lifekit group. The verbs that start runs or read their output stay in the
# gateway: on the host a running job's process is not visible, so `next` would
# take it for dead and run it again.
#
# Env overrides (tests): INSTALL_ROOT (prefix of /usr/local/bin).
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BIN="${INSTALL_ROOT:-}/usr/local/bin/jobq"

if [[ $EUID -ne 0 && -z "${INSTALL_ROOT:-}" ]]; then
  echo "Must run as root (sudo)." >&2
  exit 1
fi

install -d "$(dirname "$BIN")"
cat > "$BIN.tmp" <<EOF
#!/bin/sh
# Installed by skills/job-queue/install-jobq-host.sh.
case "\${1:-}" in
  next | output | runner | launcher | launcher-status)
    echo "jobq: \$1 runs only in the gateway" >&2
    exit 2
    ;;
esac
export JOBQ_DIR="\${JOBQ_DIR:-/var/lib/lifekit/job-queue}"
exec python3 "$HERE/jobq.py" "\$@"
EOF
chmod 755 "$BIN.tmp"
mv -f "$BIN.tmp" "$BIN"
