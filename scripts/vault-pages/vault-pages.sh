#!/usr/bin/env bash
# vault-pages.sh sync|check|run|list - keep the copies of the vault pages Kit
# reads current, and compare them, as Kit sees them, with the vault
# (docs/runbook.md "Kit's vault pages").
#
# Kit's file tools are confined to its workspace (tools.fs.workspaceOnly), so the
# pages in pages.txt reach it as copies: the gateway mounts COPY_DIR read-only at
# Kit's workspace/vault-pages. A folder, not one bind per page: a single-file bind
# keeps the inode it saw, and the vault saves a page by rename (git, an editor),
# so Kit read the old text until the gateway was recreated.
#
#   sync   copy each page whose copy differs, by temp file and rename, so Kit
#          never reads half a page. Exit 1 when a page is missing from the vault
#          or could not be copied (Kit keeps its last copy), 2 when there is no
#          vault at all (a fresh host).
#   check  compare each page as Kit reads it inside the gateway with the vault.
#          Exit 1 when one differs and the vault page was saved GRACE seconds ago
#          or more (a save the next run copies is not stale yet), 2 when the
#          gateway is not running or there is no vault, so nothing was judged.
#   run    sync, check, then sync again: exit 1 when any found a fault, else 2
#          when one judged nothing, else 0. lifekit-vault-pages.service runs it
#          on every page save and every 5 minutes, and deploy-openclaw.sh on every deploy.
#   list   the pages, one vault-relative path per line.
#
# It prints page names and states, never page text: the deploy log is public.
#
# Env: LIFEKIT_LIFE_DIR (the vault, default /srv/memory), LIFEKIT_VAULT_PAGES_DIR
# (the copies, default /srv/openclaw/cache/kit-vault-pages), VAULT_PAGES_CONTAINER
# (default openclaw-openclaw-gateway-1), VAULT_PAGES_GRACE_SECONDS (default 60),
# DOCKER (default docker).
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VAULT="${LIFEKIT_LIFE_DIR:-/srv/memory}"
COPY_DIR="${LIFEKIT_VAULT_PAGES_DIR:-/srv/openclaw/cache/kit-vault-pages}"
CONTAINER="${VAULT_PAGES_CONTAINER:-openclaw-openclaw-gateway-1}"
GRACE="${VAULT_PAGES_GRACE_SECONDS:-60}"
DOCKER="${DOCKER:-docker}"
# Where the gateway mounts COPY_DIR (compose/openclaw/docker-compose.yml).
KIT_VIEW=/home/node/.openclaw/agents/kit/workspace/vault-pages

pages() {
  local all dup
  all="$(grep -v -e '^[[:space:]]*#' -e '^[[:space:]]*$' "$HERE/pages.txt")"
  dup="$(awk -F/ '{print $NF}' <<< "$all" | sort | uniq -d)"
  if [[ -n "$dup" ]]; then
    echo "vault-pages: pages.txt names one copy for two pages: $dup" >&2
    return 1
  fi
  printf '%s\n' "$all"
}

no_vault() {
  [[ -d "$VAULT" ]] && return 1
  echo "vault-pages: no vault at $VAULT, nothing to $1" >&2
}

sync_pages() {
  local list rc=0 page name tmp
  # Made even with no vault: Docker would create a missing bind source as root.
  mkdir -p "$COPY_DIR"
  no_vault copy && return 2
  list="$(pages)" || return 1
  while IFS= read -r page; do
    name="${page##*/}" tmp=""
    if [[ ! -f "$VAULT/$page" ]]; then
      echo "vault-pages: $page is missing from the vault; Kit keeps its last copy of $name" >&2
      rc=1
      continue
    fi
    cmp -s "$VAULT/$page" "$COPY_DIR/$name" && continue
    if tmp="$(mktemp "$COPY_DIR/.$name.XXXXXX")" && cat "$VAULT/$page" > "$tmp" &&
      chmod 0644 "$tmp" && mv -f "$tmp" "$COPY_DIR/$name"; then
      echo "vault-pages: copied $name"
    else
      rm -f "$tmp"
      echo "vault-pages: could not copy $page into $COPY_DIR; Kit keeps its last copy of $name" >&2
      rc=1
    fi
  done <<< "$list"
  return "$rc"
}

check_pages() {
  local list running seen page name want got saved now rc=0 stale=0 waiting=0 total=0
  local -a views=()
  no_vault check && return 2
  list="$(pages)" || return 1
  running="$("$DOCKER" inspect -f '{{.State.Running}}' "$CONTAINER" 2>/dev/null)" || running=""
  if [[ "$running" != true ]]; then
    echo "vault-pages: $CONTAINER is not running; Kit's view was not checked" >&2
    return 2
  fi
  while IFS= read -r page; do views+=("$KIT_VIEW/${page##*/}"); done <<< "$list"
  # The trailing line tells an exec that ran (sha256sum exits 1 when a copy is
  # missing, which reads as that page differing) from one that never started.
  seen="$("$DOCKER" exec "$CONTAINER" sh -c 'sha256sum -- "$@"; echo "exec-ran $?"' sh "${views[@]}" 2>/dev/null)" || true
  if ! grep -q '^exec-ran ' <<< "$seen"; then
    echo "vault-pages: could not read Kit's view inside $CONTAINER" >&2
    return 2
  fi
  now="$(date +%s)"
  while IFS= read -r page; do
    name="${page##*/}"
    total=$((total + 1))
    if [[ ! -f "$VAULT/$page" ]]; then
      echo "vault-pages: $page is missing from the vault" >&2
      stale=$((stale + 1))
      rc=1
      continue
    fi
    want="$(sha256sum < "$VAULT/$page")"
    want="${want%% *}"
    got="$(awk -v p="$KIT_VIEW/$name" '$2 == p {print $1}' <<< "$seen")"
    [[ "$got" == "$want" ]] && continue
    saved=$((now - $(stat -c %Y "$VAULT/$page")))
    if ((saved < GRACE)); then
      echo "vault-pages: $name was saved ${saved}s ago and Kit does not see it yet"
      waiting=$((waiting + 1))
      continue
    fi
    echo "vault-pages: Kit's $name differs from the vault page saved ${saved}s ago" >&2
    stale=$((stale + 1))
    rc=1
  done <<< "$list"
  echo "vault-pages: $((total - stale - waiting)) of $total pages current in Kit's view"
  return "$rc"
}

case "${1:-}" in
  sync) sync_pages ;;
  check) check_pages ;;
  run)
    s=0 c=0 again=0
    sync_pages || s=$?
    check_pages || c=$?
    # A save that lands while this run is going starts no second run, so copy
    # once more: what the check saw as not copied yet is copied now.
    sync_pages || again=$?
    if ((s == 1 || c == 1 || again == 1)); then exit 1; fi
    if ((s == 2 || c == 2)); then exit 2; fi
    ;;
  list) pages ;;
  *)
    echo "usage: $(basename "$0") sync|check|run|list" >&2
    exit 64
    ;;
esac
