#!/usr/bin/env bash
# scripts/identity/rehearse-m2m-bearer.sh - what oauth2-proxy asserts for a
# Logto machine-to-machine token (docs/m2m-bearer-spike.md). On a throwaway
# Logto (rehearsal.compose.yml) plus three oauth2-proxy instances in the edge's
# configuration (rehearsal-bearer.compose.yml), it mints client-credentials
# tokens for one test client, sends them through the proxies as bearers, and
# checks the identity headers each answers with, the per-route group check and
# the refusals: first with Logto's plain token, then with a custom JWT script
# that adds a `scopes` array and a service name. Never touches the live
# identity or edge projects: its own compose project, its own database volume,
# loopback ports only.
#
# Run by hand from a checkout, as an account in the docker group. Prints one
# PASS/FAIL line per check, the headers as observed, and a summary; exit 0
# when every check passed. The throwaway is removed on every exit path, and
# the run fails if any output line carried a client secret or a token.
#
# Env: REHEARSAL_PROJECT (default logto-bearer-rehearsal), REHEARSAL_PORT
# (13011), REHEARSAL_ADMIN_PORT (13012), REHEARSAL_PROXY_EDGE_PORT (14180),
# REHEARSAL_PROXY_SCOPE_PORT (14181), REHEARSAL_PROXY_SCOPES_PORT (14182),
# KEEP=1 to leave the throwaway up, and its work dir (mode 0700: the test
# client's id in client.id, its secret in client.secret, the minted tokens).

set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "${HERE}/../.." && pwd)"
LIVE_IDENTITY="${REPO}/compose/identity/docker-compose.yml"
LIVE_EDGE="${REPO}/compose/edge/docker-compose.yml"
PROJECT="${REHEARSAL_PROJECT:-logto-bearer-rehearsal}"
export REHEARSAL_PORT="${REHEARSAL_PORT:-13011}"
export REHEARSAL_ADMIN_PORT="${REHEARSAL_ADMIN_PORT:-13012}"
export REHEARSAL_PROXY_EDGE_PORT="${REHEARSAL_PROXY_EDGE_PORT:-14180}"
export REHEARSAL_PROXY_SCOPE_PORT="${REHEARSAL_PROXY_SCOPE_PORT:-14181}"
export REHEARSAL_PROXY_SCOPES_PORT="${REHEARSAL_PROXY_SCOPES_PORT:-14182}"
PORTS=("${REHEARSAL_PORT}" "${REHEARSAL_ADMIN_PORT}" "${REHEARSAL_PROXY_EDGE_PORT}"
  "${REHEARSAL_PROXY_SCOPE_PORT}" "${REHEARSAL_PROXY_SCOPES_PORT}")

if [[ "${PROJECT}" == identity || "${PROJECT}" == edge ]]; then
  echo "rehearse: refusing a live compose project name" >&2
  exit 2
fi
for port in "${PORTS[@]}"; do
  case "${port}" in 3001 | 3002 | 4180 | 1889[0-6])
    echo "rehearse: refusing a live port (${port})" >&2
    exit 2
    ;;
  esac
done
if [[ -n "$(docker ps -aq --filter "label=com.docker.compose.project=${PROJECT}")" ]]; then
  echo "rehearse: compose project ${PROJECT} already has containers; another rehearsal running?" >&2
  exit 2
fi
if docker volume ls -q | grep -qx "${PROJECT}_postgres_data"; then
  echo "rehearse: volume ${PROJECT}_postgres_data is left from an earlier run; remove it or set REHEARSAL_PROJECT" >&2
  exit 2
fi
for port in "${PORTS[@]}"; do
  if ss -Hltn "sport = :${port}" | grep -q .; then
    echo "rehearse: port ${port} is in use" >&2
    exit 2
  fi
done

image_of() { sed -nE "s#^[[:space:]]*image:[[:space:]]*($1[^[:space:]]+).*#\\1#p" "$2" | head -1; }
REHEARSAL_LOGTO_IMAGE="$(image_of 'ghcr\.io/logto-io/logto:' "${LIVE_IDENTITY}")"
REHEARSAL_POSTGRES_IMAGE="$(image_of 'postgres:' "${LIVE_IDENTITY}")"
REHEARSAL_OAUTH2_PROXY_IMAGE="$(image_of 'quay\.io/oauth2-proxy/oauth2-proxy:' "${LIVE_EDGE}")"
REHEARSAL_DB_PASSWORD="$(openssl rand -hex 16)"
REHEARSAL_COOKIE_SECRET="$(openssl rand -hex 16)"
# The M2M resource indicator: only an audience name, nothing resolves it.
REHEARSAL_RESOURCE="https://fleet.rehearsal.invalid/api"
# Placeholders until the gate app exists; the proxies start after that.
REHEARSAL_GATE_CLIENT_ID=pending
REHEARSAL_GATE_CLIENT_SECRET=pending
export REHEARSAL_LOGTO_IMAGE REHEARSAL_POSTGRES_IMAGE REHEARSAL_OAUTH2_PROXY_IMAGE REHEARSAL_DB_PASSWORD \
  REHEARSAL_COOKIE_SECRET REHEARSAL_RESOURCE REHEARSAL_GATE_CLIENT_ID REHEARSAL_GATE_CLIENT_SECRET

WORK="$(mktemp -d)"
LOG="${WORK}/transcript.log"
compose() {
  docker compose -p "${PROJECT}" -f "${HERE}/rehearsal.compose.yml" -f "${HERE}/rehearsal-bearer.compose.yml" "$@"
}

teardown() {
  local rc=$?
  if [[ "${KEEP:-0}" == 1 ]]; then
    echo "rehearse: KEEP=1, throwaway left up; tear down with the same env: docker compose -p ${PROJECT} down -v"
    echo "rehearse: KEEP=1, work dir kept (client.id, client.secret, tokens; remove it when done): ${WORK}"
    exit "${rc}"
  else
    compose down -v --remove-orphans >/dev/null 2>&1 || true
    if [[ -n "$(docker ps -aq --filter "label=com.docker.compose.project=${PROJECT}")" ]] \
      || docker volume ls -q | grep -qx "${PROJECT}_postgres_data"; then
      echo "rehearse: teardown left containers or the volume of ${PROJECT} behind" >&2
      rc=1
    else
      echo "rehearse: throwaway ${PROJECT} torn down (containers, volume, network)"
    fi
  fi
  rm -rf -- "${WORK}"
  exit "${rc}"
}
trap teardown EXIT

passes=0
fails=0
pass() { echo "PASS  $*" | tee -a "${LOG}"; passes=$((passes + 1)); }
fail() { echo "FAIL  $*" | tee -a "${LOG}"; fails=$((fails + 1)); }
assert_eq() {
  if [[ "$2" == "$3" ]]; then pass "$1: $3"; else fail "$1: got $2, want $3"; fi
}
run() { "$@" 2>&1 | tee -a "${LOG}"; return "${PIPESTATUS[0]}"; }
admin() { run python3 "${HERE}/logto-admin.py" "$@"; }
# Management API calls as firstmate-ops, for what logto-admin.py has no
# command for. Args: app-id <name> | jwt-customizer <script>
mgmt() {
  python3 - "$@" <<'PY'
import importlib.util, os, sys
spec = importlib.util.spec_from_file_location("la", os.path.join(os.environ["HERE"], "logto-admin.py"))
la = importlib.util.module_from_spec(spec)
spec.loader.exec_module(la)
api = la.Api(os.environ["LOGTO_ENDPOINT"], os.environ["LOGTO_M2M_APP_ID"], os.environ["LOGTO_M2M_APP_SECRET"])
if sys.argv[1] == "app-id":
    print([a["id"] for a in api.list_all("/api/applications") if a["name"] == sys.argv[2]][0])
elif sys.argv[1] == "jwt-customizer":
    api.call("PUT", "/api/configs/jwt-customizer/client-credentials", {"script": sys.argv[2]})
PY
}
# Mint a client_credentials token into a new 0600 file; print the response
# fields and the JWT's claims, never the token.
# Args: <client id> <client secret file> <resource> <scope> <out file>
mint() {
  python3 - "$@" <<'PY'
import base64, importlib.util, json, os, sys
spec = importlib.util.spec_from_file_location("la", os.path.join(os.environ["HERE"], "logto-admin.py"))
la = importlib.util.module_from_spec(spec)
spec.loader.exec_module(la)
client_id, secret_file, resource, scope, out = sys.argv[1:]
api = la.Api(os.environ["LOGTO_ENDPOINT"], client_id, open(secret_file).read().strip())
info = api.token(resource=resource, scope=scope)
fd = os.open(out, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
os.write(fd, api._token.encode())
os.close(fd)
payload = api._token.split(".")[1]
claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
print("token response:", json.dumps(info, sort_keys=True))
print("token claims:  ", json.dumps(claims, sort_keys=True))
PY
}
remember_secret() {
  cat "$1" >>"${WORK}/secrets.pat"
  echo >>"${WORK}/secrets.pat"
}
# Send one request to a proxy with the bearer in <token file> (or "-" for
# none). Prints `<status> <X-Auth-Request-* headers, name=value;...>`.
probe() {
  local port="$1" path="$2" token_file="$3" code
  local auth=()
  if [[ "${token_file}" != - ]]; then
    # The bearer goes in a header file, not argv.
    (umask 077 && printf 'Authorization: Bearer %s\n' "$(cat "${token_file}")" >"${WORK}/auth.hdr")
    auth=(-H "@${WORK}/auth.hdr")
  fi
  code="$(curl -s -o /dev/null -D "${WORK}/probe.headers" -w '%{http_code}' "${auth[@]}" \
    -H 'X-Forwarded-Proto: https' -H 'X-Forwarded-Host: box.rehearsal.invalid' \
    "http://127.0.0.1:${port}${path}")"
  printf '%s %s\n' "${code}" "$(tr -d '\r' <"${WORK}/probe.headers" | grep -i '^x-auth-request-' \
    | grep -vi '^x-auth-request-access-token' | sed -E 's/^([^:]+):[[:space:]]*/\1=/' | sort | paste -sd ';' -)"
}
status_of() { probe "$@" | cut -d' ' -f1; }
# One header's value from a probe. Args: <header> <port> <path> <token file>
header_of() {
  local name="$1"
  shift
  probe "$@" | cut -d' ' -f2- | tr ';' '\n' | grep -i "^${name}=" | cut -d= -f2- || true
}
export HERE

echo "== throwaway ${PROJECT}: ${REHEARSAL_LOGTO_IMAGE}, ${REHEARSAL_POSTGRES_IMAGE}, ${REHEARSAL_OAUTH2_PROXY_IMAGE}"
compose up -d --wait --quiet-pull logto postgres 2>&1 | tail -2

export IDENTITY_PROJECT="${PROJECT}"
export LOGTO_ENDPOINT="http://127.0.0.1:${REHEARSAL_PORT}"
export LOGTO_ADMIN_LEDGER="${WORK}/ledger.jsonl"
ENVF="${WORK}/m2m.env"
run bash "${HERE}/logto-m2m-bootstrap.sh" apply --env-out "${ENVF}" >/dev/null
set -a
# shellcheck disable=SC1090
. "${ENVF}"
set +a
sed -n 's/^LOGTO_M2M_APP_SECRET=//p' "${ENVF}" >"${WORK}/secrets.pat"

echo "== Logto: the gate's OIDC client, and one M2M test client for ${REHEARSAL_RESOURCE}"
admin ensure-app "rehearsal gate" --redirect-uri https://box.rehearsal.invalid/oauth2/callback \
  --secret-file "${WORK}/gate.secret" >/dev/null
remember_secret "${WORK}/gate.secret"
admin ensure-resource "${REHEARSAL_RESOURCE}" --name "Fleet apps" \
  --scope fleet:read --scope fleet:write --scope fleet:admin >/dev/null
admin ensure-m2m-app rehearsal-client --resource "${REHEARSAL_RESOURCE}" \
  --scope fleet:read --scope fleet:write --secret-file "${WORK}/client.secret" >/dev/null
remember_secret "${WORK}/client.secret"
CLIENT_ID="$(mgmt app-id rehearsal-client)"
printf '%s\n' "${CLIENT_ID}" >"${WORK}/client.id"
REHEARSAL_GATE_CLIENT_ID="$(mgmt app-id "rehearsal gate")"
REHEARSAL_GATE_CLIENT_SECRET="$(cat "${WORK}/gate.secret")"
export REHEARSAL_GATE_CLIENT_ID REHEARSAL_GATE_CLIENT_SECRET
echo "test client id: ${CLIENT_ID}"
client_mint() { run mint "${CLIENT_ID}" "${WORK}/client.secret" "${REHEARSAL_RESOURCE}" "$1" "${WORK}/$2"; }

echo "== tokens, Logto as shipped (fleet:admin is a scope the client's role lacks)"
client_mint "fleet:read fleet:write" t.both
client_mint "fleet:read" t.read >/dev/null
client_mint "fleet:admin" t.none >/dev/null
# A token for another audience: the Management API's, held by firstmate-ops.
printf '%s' "${LOGTO_M2M_APP_SECRET}" >"${WORK}/ops.secret"
run mint "${LOGTO_M2M_APP_ID}" "${WORK}/ops.secret" "https://default.logto.app/api" all "${WORK}/t.mgmt" >/dev/null
# The same token with its signature's last character changed.
python3 -c 'import sys; t = open(sys.argv[1]).read(); print(t[:-1] + ("A" if t[-1] != "A" else "B"), end="")' \
  "${WORK}/t.both" >"${WORK}/t.forged"
for f in t.both t.read t.none t.mgmt t.forged; do remember_secret "${WORK}/${f}"; done

echo "== the proxies"
compose up -d --wait --quiet-pull proxy-edge proxy-scope proxy-scopes 2>&1 | tail -1
E="${REHEARSAL_PROXY_EDGE_PORT}"
S="${REHEARSAL_PROXY_SCOPE_PORT}"
A="${REHEARSAL_PROXY_SCOPES_PORT}"
for port in "${E}" "${S}" "${A}"; do
  for _ in $(seq 30); do
    curl -sf -o /dev/null "http://127.0.0.1:${port}/ping" && break
    sleep 1
  done
done

echo "== observed: status, then the X-Auth-Request-* headers (the access token header is not printed)"
for route in "/" "/oauth2/auth"; do
  echo "proxy-edge  ${route} bearer fleet:read+write -> $(probe "${E}" "${route}" "${WORK}/t.both")"
  echo "proxy-scope ${route} bearer fleet:read+write -> $(probe "${S}" "${route}" "${WORK}/t.both")"
done | tee -a "${LOG}"

echo "== the identity the proxy asserts"
assert_eq "X-Auth-Request-User is the client id (sub)" "$(header_of X-Auth-Request-User "${S}" / "${WORK}/t.both")" "${CLIENT_ID}"
assert_eq "X-Auth-Request-Email is the client id too (no email claim)" \
  "$(header_of X-Auth-Request-Email "${S}" / "${WORK}/t.both")" "${CLIENT_ID}"
assert_eq "X-Auth-Request-Groups is the scope claim as one string" \
  "$(header_of X-Auth-Request-Groups "${S}" / "${WORK}/t.both")" "fleet:read fleet:write"
assert_eq "the edge's own settings (groups from roles, allowed group admin) refuse the machine token" \
  "$(status_of "${E}" / "${WORK}/t.both")" 403

echo "== per-route authorization: allowed_groups=<scope> on the check URL, groups from \`scope\`"
assert_eq "fleet:read route, token holds only fleet:read" "$(status_of "${S}" "/oauth2/auth?allowed_groups=fleet:read" "${WORK}/t.read")" 202
assert_eq "fleet:write route, token holds only fleet:read" "$(status_of "${S}" "/oauth2/auth?allowed_groups=fleet:write" "${WORK}/t.read")" 403
assert_eq "fleet:read route, token holds fleet:read and fleet:write (one group, no match)" \
  "$(status_of "${S}" "/oauth2/auth?allowed_groups=fleet:read" "${WORK}/t.both")" 403
assert_eq "the forward-auth root honours it too: fleet:read route at /" "$(status_of "${S}" "/?allowed_groups=fleet:read" "${WORK}/t.read")" 202
assert_eq "the forward-auth root honours it too: fleet:write route at /" "$(status_of "${S}" "/?allowed_groups=fleet:write" "${WORK}/t.read")" 403
assert_eq "a token with no scope asserts no groups" \
  "$(header_of X-Auth-Request-Groups "${S}" /oauth2/auth "${WORK}/t.none")" ""
assert_eq "fleet:read route, token with no scope" "$(status_of "${S}" "/oauth2/auth?allowed_groups=fleet:read" "${WORK}/t.none")" 403
assert_eq "a route with no allowed_groups passes a token with no scope" "$(status_of "${S}" /oauth2/auth "${WORK}/t.none")" 202

echo "== refusals"
assert_eq "no bearer, API route" "$(status_of "${S}" /api/x -)" 401
assert_eq "no bearer, /oauth2/auth" "$(status_of "${S}" /oauth2/auth -)" 401
assert_eq "Management API token (audience not allowed)" "$(status_of "${S}" /oauth2/auth "${WORK}/t.mgmt")" 401
assert_eq "forged signature, /oauth2/auth" "$(status_of "${S}" /oauth2/auth "${WORK}/t.forged")" 401
assert_eq "forged signature, API route" "$(status_of "${S}" /api/x "${WORK}/t.forged")" 401

echo "== Logto custom JWT for client credentials: a scopes array and a service name"
# Runs inside Logto at each client-credentials grant; `context.application`
# is the client app.
mgmt jwt-customizer "const getCustomJwtClaims = async ({ token, context }) => ({
  scopes: String(token.scope || '').split(' ').filter(Boolean),
  preferred_username: 'service:' + context.application.name,
});"
client_mint "fleet:read fleet:write" t.custom
remember_secret "${WORK}/t.custom"
echo "proxy-scopes / bearer fleet:read+write -> $(probe "${A}" / "${WORK}/t.custom")" | tee -a "${LOG}"
assert_eq "groups from \`scopes\`: one group per scope" "$(header_of X-Auth-Request-Groups "${A}" / "${WORK}/t.custom")" "fleet:read,fleet:write"
assert_eq "X-Auth-Request-Preferred-Username is the service name" \
  "$(header_of X-Auth-Request-Preferred-Username "${A}" / "${WORK}/t.custom")" "service:rehearsal-client"
assert_eq "X-Auth-Request-User stays the client id" "$(header_of X-Auth-Request-User "${A}" / "${WORK}/t.custom")" "${CLIENT_ID}"
assert_eq "email claim preferred_username: X-Auth-Request-Email is the service name" \
  "$(header_of X-Auth-Request-Email "${A}" / "${WORK}/t.custom")" "service:rehearsal-client"
assert_eq "a token without the claim falls back to the client id in X-Auth-Request-Email" \
  "$(header_of X-Auth-Request-Email "${A}" / "${WORK}/t.read")" "${CLIENT_ID}"
assert_eq "fleet:read route, token holds fleet:read and fleet:write" \
  "$(status_of "${A}" "/oauth2/auth?allowed_groups=fleet:read" "${WORK}/t.custom")" 202
assert_eq "fleet:write route, same token" "$(status_of "${A}" "/oauth2/auth?allowed_groups=fleet:write" "${WORK}/t.custom")" 202
assert_eq "fleet:admin route, same token" "$(status_of "${A}" "/oauth2/auth?allowed_groups=fleet:admin" "${WORK}/t.custom")" 403
assert_eq "fleet:read route, a token minted before the script (no scopes claim)" \
  "$(status_of "${A}" "/oauth2/auth?allowed_groups=fleet:read" "${WORK}/t.read")" 403

echo "== secret scan"
grep -v '^$' "${WORK}/secrets.pat" >"${WORK}/secrets.nonempty"
if grep -qFf "${WORK}/secrets.nonempty" "${LOG}"; then
  fail "a client secret or a token appeared in the output"
else
  pass "no client secret or token in any output ($(wc -l <"${LOG}") lines scanned)"
fi

echo "== ${passes} passed, ${fails} failed"
[[ "${fails}" -eq 0 ]]
