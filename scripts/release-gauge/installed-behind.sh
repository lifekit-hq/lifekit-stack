#!/usr/bin/env bash
# scripts/release-gauge/installed-behind.sh [<deploy checkout>] - print every
# host component whose installed copy is behind main (issue 734). Read-only:
# it runs the host gauges' installed section (scripts/host-gauge/lifekit-gauges.sh
# --only installed) against the checkout into a temp directory, so the deploy
# log and the lifekit_installed.prom gauge always agree on what "behind" means
# (the install stamps in /var/lib/lifekit/installed/ against the paths each
# component owns in scripts/release-gauge/components.txt at origin/main).
#
# Output, one line per component behind main:
#   ✗ <component>: behind main since <UTC time> (installed <commit>)
# then one line naming every component with no usable stamp (never installed
# since stamps exist, or a stamp the checkout cannot resolve): those cannot be
# told current, so they are listed, never counted current.
#
# Exit 0 when every stamped component is current and none is unstamped, 1 when
# any is behind or unstamped, 2 when the drift read itself failed. It never
# installs anything. deploy.sh runs it as the deploy account twice: through
# deploy-install.sh, which then installs the `deploy` components it lists, and
# for the closing report, where every line left is a host step.
#
# Env: LIFEKIT_INSTALLED_DIR and RELEASE_STACK_REF, passed through to the collector.
# INSTALLED_STEPS_FILE (optional): also write, one JSON array, an entry per
# behind or unstamped component naming the exact installer command to run
# (issue 844): {"component", "why": "behind"|"unstamped", "kind": "host"|"deploy"|"unknown",
# "command"}. The installer is the script that stamps the component
# (`lib/install-stamp.sh <component>`); `deploy` is one listed in
# deploy-installs.txt, which needs no root and which the deploy installs itself
# (deploy-install.sh, issue 845); `host` is every other one, a root
# install-*.sh (or user-skills and yt-tunnel, run as the admin account) that an
# operator runs. The stdout report above is unchanged by it.
set -euo pipefail

here="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
repo="${1:-$(cd "$here/../.." && pwd)}"
stamps="${LIFEKIT_INSTALLED_DIR:-/var/lib/lifekit/installed}"

out="$(mktemp -d)"
trap 'rm -rf "$out"' EXIT
RELEASE_STACK_REPO="$repo" LIFEKIT_INSTALLED_DIR="$stamps" \
  bash "$here/../host-gauge/lifekit-gauges.sh" --only installed "$out" || {
  echo "installed drift: could not read the install stamps against $repo (output above)" >&2
  exit 2
}

declare -A since=()
behind=() unknown=()
while read -r name value; do
  case "$name" in
    lifekit_component_behind_since_seconds\{component=*)
      c="${name#*\"}"
      since["${c%%\"*}"]="$value"
      ;;
    lifekit_component_behind\{component=*)
      c="${name#*\"}"
      c="${c%%\"*}"
      case "$value" in
        1) behind+=("$c") ;;
        -1) unknown+=("$c") ;;
      esac
      ;;
  esac
done < <(grep -v '^#' "$out/lifekit_installed.prom")

# The installer script of a component, repo-relative: the one script that stamps it.
installer_of() {
  grep -rlE "lib/install-stamp\.sh\"? +\"?$1\"?([ ;)|&]|\$)" \
    "$repo/scripts" --include='*.sh' 2> /dev/null | grep -v '/scripts/lib/' | sort | head -n 1 \
    | sed "s#^$repo/##"
}

# The components the deploy installs itself (deploy-installs.txt, issue 845).
declare -A deploy_installs=()
while read -r c _; do
  [[ -n "$c" && "$c" != \#* ]] && deploy_installs["$c"]=1
done < <(cat "$repo/scripts/release-gauge/deploy-installs.txt" 2> /dev/null || true)

# The exact command for a component's installer. One the deploy installs is
# `bash <stack>/<installer>`, run as the deploy account. Every other one is a
# host step: a root install-*.sh, whose required variables (`${VAR:?...}`) are
# shown as placeholders, and fleet-publisher's FM_HOMES (read with a fallback,
# so not `:?`) likewise. user-skills and yt-tunnel install into the running
# account's own home (~/.claude, ~/.config/systemd/user), so they run as the
# admin account, never under sudo (which would install into /root).
installer_command() {
  local c="$1" rel stack="${LIFEKIT_STACK_DIR:-/srv/lifekit-stack}" env_words="" v
  rel="$(installer_of "$c")"
  [[ -n "$rel" ]] || {
    printf 'unknown\tno script stamps %s: see its docs/runbook.md section\n' "$c"
    return 0
  }
  if [[ -n "${deploy_installs[$c]:-}" ]]; then
    printf 'deploy\tbash %s/%s\n' "$stack" "$rel"
    return 0
  fi
  case "$c" in
    user-skills)
      printf 'host\tas the admin account: bash %s/%s\n' "$stack" "$rel"
      return 0
      ;;
    yt-tunnel)
      printf 'host\tas the admin account: YT_TUNNEL_HOST="<YT_TUNNEL_HOST>" bash %s/%s\n' "$stack" "$rel"
      return 0
      ;;
  esac
  while read -r v; do
    [[ -n "$v" ]] && env_words+=" $v=\"<$v>\""
  done < <(grep -oE '\$\{[A-Z][A-Z0-9_]*:\?' "$repo/$rel" | sed -E 's/^..//; s/:\?$//' | sort -u)
  [[ "$c" != fleet-publisher ]] || env_words=' FM_HOMES="<fleet home> [<fleet home> ...]"'
  printf 'host\tsudo%s bash %s/%s\n' "$env_words" "$stack" "$rel"
}

steps_json="[]"
if [[ -n "${INSTALLED_STEPS_FILE:-}" ]]; then
  rows=""
  for c in "${behind[@]}"; do rows+="$(printf 'behind\t%s\t%s' "$c" "$(installer_command "$c")")"$'\n'; done
  for c in "${unknown[@]}"; do rows+="$(printf 'unstamped\t%s\t%s' "$c" "$(installer_command "$c")")"$'\n'; done
  steps_json="$(printf '%s' "$rows" | python3 -c '
import json, sys
steps = []
for line in sys.stdin.read().splitlines():
    why, component, kind, command = line.split("\t", 3)
    steps.append({"component": component, "why": why, "kind": kind, "command": command})
print(json.dumps(steps))')"
  printf '%s\n' "$steps_json" > "$INSTALLED_STEPS_FILE"
fi

for c in "${behind[@]}"; do
  at="$(date -u -d "@${since[$c]:-0}" '+%Y-%m-%d %H:%M UTC')"
  commit="$(sed -nE 's/.*"commit": *"([0-9a-f]{12})[0-9a-f]*".*/\1/p' "$stamps/$c" 2> /dev/null | head -n 1)"
  echo "✗ $c: behind main since $at (installed ${commit:-?})"
done
if ((${#unknown[@]})); then
  echo "? ${#unknown[@]} component(s) without a usable install stamp, so not known to be current: ${unknown[*]}"
fi
((${#behind[@]} + ${#unknown[@]} == 0))
