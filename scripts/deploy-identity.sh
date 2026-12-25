#!/usr/bin/env bash
# scripts/deploy-identity.sh — the identity provider's deploy-time helpers,
# called by deploy.sh around `up` of compose project `identity`
# (compose/identity/, docs/runbook.md "Identity provider (Logto)").
#
#   endpoints  print IDENTITY_ENDPOINT=<url> and IDENTITY_ADMIN_ENDPOINT=<url>,
#              one per line, for deploy.sh to export. An explicit value (shell
#              env or ENV_FILE) wins for each; otherwise https://<tailnet
#              name>:3001 and :3002, the name read from `tailscale status
#              --json` (Self.DNSName). Prints nothing when a URL cannot be
#              decided: Logto must never boot with a guessed issuer. Exit 0.
#   check      report-only host facts: Tailscale Serve publishes 3001 and 3002
#              over HTTPS to the loopback ports and NOT through Funnel, and the
#              default tenant's sign-in mode is SignIn (no self-registration),
#              and Google still accepts what the Google connector sends:
#              its redirect URI and, with One Tap on, the sign-in page's
#              origin as a JavaScript origin. Exit 0 when all hold, 1 on
#              drift, each line on stdout says which. A Google answer that
#              cannot be read (no route out) is reported and does not fail.
#
# Exercised with stubbed `tailscale` and `curl` in
# scripts/tests/test_deploy_identity.py.

set -uo pipefail

ENV_FILE="${ENV_FILE:-}"
CORE_PORT=3001
ADMIN_PORT=3002

env_value() {
  local name="$1" value="${!1:-}"
  if [[ -z "${value}" && -n "${ENV_FILE}" && -f "${ENV_FILE}" ]]; then
    value="$(sed -nE "s/^[[:space:]]*${name}=[\"']?([^\"']*)[\"']?[[:space:]]*$/\1/p" "${ENV_FILE}" | head -1)"
  fi
  printf '%s' "${value}"
}

tailnet_name() {
  tailscale status --json 2>/dev/null | python3 -c '
import json, re, sys
try:
    name = json.load(sys.stdin)["Self"]["DNSName"].rstrip(".").lower()
except Exception:
    sys.exit()
if re.fullmatch(r"[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)+", name):
    print(name)
' 2>/dev/null || true
}

endpoints() {
  local core admin name=""
  core="$(env_value IDENTITY_ENDPOINT)"
  admin="$(env_value IDENTITY_ADMIN_ENDPOINT)"
  if [[ -z "${core}" || -z "${admin}" ]]; then
    name="$(tailnet_name)"
    if [[ -z "${name}" ]]; then
      echo "identity endpoints: tailnet name not derivable and IDENTITY_ENDPOINT / IDENTITY_ADMIN_ENDPOINT not both set" >&2
      return 0
    fi
    core="${core:-https://${name}:${CORE_PORT}}"
    admin="${admin:-https://${name}:${ADMIN_PORT}}"
  fi
  printf 'IDENTITY_ENDPOINT=%s\nIDENTITY_ADMIN_ENDPOINT=%s\n' "${core}" "${admin}"
}

# google_accepts <endpoint> <key=value>...: prints accepted, rejected or
# unreadable for one request to Google's auth endpoint. Google answers an
# unregistered redirect URI or JavaScript origin with a 302 to
# /signin/oauth/error and a registered one with a 302 to its sign-in page;
# no sign-in, no secret.
google_accepts() {
  local endpoint="$1" where kv
  shift
  local args=()
  for kv in "$@"; do args+=(--data-urlencode "${kv}"); done
  where="$(curl -s -o /dev/null --max-time 10 -w '%{redirect_url}' -G "${endpoint}" "${args[@]}" 2>/dev/null || true)"
  case "${where}" in
    "") echo unreadable ;;
    *"/signin/oauth/error"*) echo rejected ;;
    *) echo accepted ;;
  esac
}

# check_google <sign-in-exp json>: Logto's Google connector and One Tap run
# against one Google OAuth client, whose registration lives in Google Cloud
# and drifts from Logto's settings unseen (docs/runbook.md, first boot step 3).
check_google() {
  local info client connector one_tap name origin verdict rc=0
  name="$(tailscale status --json 2>/dev/null | python3 -c 'import json, sys; print(json.load(sys.stdin)["Self"]["DNSName"].rstrip("."))' 2>/dev/null || true)"
  info="$(printf '%s' "$1" | python3 -c '
import json, sys
exp = json.load(sys.stdin)
one = exp.get("googleOneTap") or {}
connector = next((c for c in exp.get("socialConnectors", []) if c.get("target") == "google"), {})
print(one.get("clientId", ""))
print(connector.get("id", ""))
print("on" if one.get("isEnabled") else "off")
' 2>/dev/null || true)"
  client="$(sed -n 1p <<<"${info}")"
  connector="$(sed -n 2p <<<"${info}")"
  one_tap="$(sed -n 3p <<<"${info}")"
  if [[ -z "${connector}" ]]; then
    echo "  google: no Google connector on the sign-in page"
    return 0
  fi
  if [[ -z "${client}" || -z "${name}" ]]; then
    echo "  google: client id or tailnet name not readable; redirect URI and origin not checked"
    return 0
  fi
  origin="https://${name}:${CORE_PORT}"
  verdict="$(google_accepts https://accounts.google.com/o/oauth2/v2/auth \
    "client_id=${client}" "redirect_uri=${origin}/callback/${connector}" \
    "response_type=code" "scope=openid")"
  case "${verdict}" in
    accepted) echo "  google: redirect URI ${origin}/callback/${connector} registered" ;;
    rejected) echo "  google: redirect URI ${origin}/callback/${connector} NOT registered; add it to the Google client's Authorized redirect URIs"; rc=1 ;;
    *) echo "  google: redirect URI not checked (Google unreachable)" ;;
  esac
  if [[ "${one_tap}" == on ]]; then
    verdict="$(google_accepts https://accounts.google.com/o/oauth2/auth \
      "client_id=${client}" "redirect_uri=storagerelay://https/${name}:${CORE_PORT}?id=auth1" \
      "response_type=permission id_token" "scope=openid email" "nonce=check")"
    case "${verdict}" in
      accepted) echo "  google: One Tap on, JavaScript origin ${origin} authorized" ;;
      rejected) echo "  google: One Tap is on but ${origin} is NOT an Authorized JavaScript origin (sign-in fails with origin_mismatch); add it to the Google client"; rc=1 ;;
      *) echo "  google: One Tap on, JavaScript origin not checked (Google unreachable)" ;;
    esac
  else
    echo "  google: One Tap off, no JavaScript origin needed"
  fi
  return "${rc}"
}

check() {
  local status=0 serve mode signin
  serve="$(tailscale serve status --json 2>/dev/null || true)"
  if ! printf '%s' "${serve}" | python3 -c '
import json, re, sys
ports = sys.argv[1:]
try:
    cfg = json.loads(sys.stdin.read() or "{}")
except Exception:
    print("  tailscale serve: status unreadable")
    sys.exit(1)
ok = True
for port in ports:
    tcp = cfg.get("TCP", {}).get(port, {})
    proxies = [
        h.get("Proxy", "")
        for key, web in cfg.get("Web", {}).items()
        if key.rpartition(":")[2] == port
        for h in web.get("Handlers", {}).values()
    ]
    funnel = any(v for k, v in cfg.get("AllowFunnel", {}).items() if k.rpartition(":")[2] == port)
    served = tcp.get("HTTPS") and any(
        re.fullmatch(r"https?://(127\.0\.0\.1|localhost):" + port + r"/?", p) for p in proxies
    )
    if funnel:
        print(f"  tailscale serve :{port}: FUNNEL IS ON (public); the identity ports are tailnet-only")
        ok = False
    elif served:
        print(f"  tailscale serve :{port}: https -> 127.0.0.1:{port}, tailnet-only")
    else:
        print(f"  tailscale serve :{port}: not published")
        ok = False
sys.exit(0 if ok else 1)
' "${CORE_PORT}" "${ADMIN_PORT}"; then
    status=1
  fi

  signin="$(curl -sf --max-time 10 "http://127.0.0.1:${CORE_PORT}/api/.well-known/sign-in-exp" 2>/dev/null || true)"
  mode="$(printf '%s' "${signin}" \
    | python3 -c 'import json, sys; print(json.load(sys.stdin).get("signInMode", ""))' 2>/dev/null || true)"
  case "${mode}" in
    SignIn) echo "  sign-in mode: SignIn (no self-registration)" ;;
    "") echo "  sign-in mode: unreadable (is logto up?)"; status=1 ;;
    *) echo "  sign-in mode: ${mode}, expected SignIn (anyone who reaches the sign-in page can register)"; status=1 ;;
  esac

  check_google "${signin}" || status=1
  return "${status}"
}

case "${1:-}" in
  endpoints) endpoints ;;
  check) check; exit $? ;;
  *) echo "usage: $0 <endpoints|check>" >&2; exit 2 ;;
esac
