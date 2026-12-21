#!/usr/bin/env bash
# scripts/lib/pin-host-key.sh <host> <known_hosts> - pin <host>'s ed25519 SSH
# host key in <known_hosts>, for a unit that connects with
# StrictHostKeyChecking=yes and that file as its UserKnownHostsFile.
#
# Only a scan that returned a key replaces the file: the scan is written beside
# it and renamed over it. A host that is off or unreachable leaves the pinned
# key as it was, so a re-run while it is off does not break the next connection
# once it is back. A scan redirected straight into the file emptied it instead.
#
# Exit 0 when a key is pinned afterwards (just scanned, or kept from before),
# 1 when the host did not answer and the file pins no key, 2 on usage.
# Run it as the account that owns <known_hosts> and its directory.
set -euo pipefail

if [[ $# -ne 2 || -z "$1" || -z "$2" ]]; then
  echo "usage: $(basename "$0") <host> <known_hosts>" >&2
  exit 2
fi
host="$1"
file="$2"
key_line='^[^#[:space:]]+ ssh-ed25519 [A-Za-z0-9+/]+=*$'

scan="$(mktemp "$file.XXXXXX")"
trap 'rm -f "$scan"' EXIT
if ssh-keyscan -T 10 -t ed25519 "$host" > "$scan" 2>/dev/null && grep -Eq "$key_line" "$scan"; then
  mv -f "$scan" "$file"
  echo "known_hosts: pinned the ed25519 key of $host in $file"
  exit 0
fi
if grep -Eqs "$key_line" "$file"; then
  echo "known_hosts: $host did not answer; kept the key already pinned in $file"
  exit 0
fi
echo "known_hosts: $host did not answer and $file pins no key" >&2
exit 1
