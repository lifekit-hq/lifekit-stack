#!/bin/sh
# memory-vault-audit.sh - weekly vault audit. Run on the host by lifekit-vault-audit.timer
# (via run-vault-audit.py, MEMORY_VAULT=/srv/memory); until the OpenClaw cron
# `memory_vault_audit` is removed it also runs INSIDE the gateway container from the
# workspace mount, where MEMORY_VAULT is unset and the default below applies.
#
# Since 2026-12-15 the vault's three weekly steps run here in order: bin/rotate.sh --apply
# (rotation), bin/index.sh (index.md) and bin/report.sh --log (lint report: audits/latest.md
# and audits/findings.json, which the vault's own report.sh diffs against). bin/audit.sh is gone. This
# wrapper only locates the vault, runs the steps, and keeps the delivery-required guard so a
# silent no-op registers as a failure. Its stdout is the one-line summary; run-vault-audit.py
# delivers it.
set -eu

VAULT="${MEMORY_VAULT:-/home/node/memory}"
DATE=$(date -u +%F)
ERR=$(mktemp)
trap 'rm -f "$ERR"' EXIT

for step in rotate.sh index.sh report.sh; do
  [ -f "$VAULT/bin/$step" ] || {
    echo "AUDIT FAIL: $VAULT/bin/$step not found - is the vault mounted and up to date?"; exit 1; }
done

fail() { echo "AUDIT FAIL: bin/$1 errored: $(tail -1 "$ERR" 2>/dev/null)"; exit 1; }
sh "$VAULT/bin/rotate.sh" --apply >/dev/null 2>"$ERR" || fail rotate.sh
sh "$VAULT/bin/index.sh" >/dev/null 2>"$ERR" || fail index.sh
SUMMARY=$(sh "$VAULT/bin/report.sh" --log 2>"$ERR") || fail report.sh

# delivery-required guard: a fresh report for today must exist
REPORT="$VAULT/audits/latest.md"
if [ ! -s "$REPORT" ] || ! head -12 "$REPORT" | grep -q "Vault audit - $DATE"; then
  echo "AUDIT FAIL: no fresh report written for $DATE"; exit 1
fi

# committed + pushed by the host memory-sync.timer
echo "Vault $SUMMARY"
