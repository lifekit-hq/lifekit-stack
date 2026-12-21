#!/usr/bin/env bash
# scripts/identity/rehearse-logto-admin.sh — rehearse the Logto M2M bootstrap
# (logto-m2m-bootstrap.sh) and the admin script (logto-admin.py) end to end on
# a throwaway Logto, then tear it down. Never touches the live identity
# project: its own compose project (default `logto-rehearsal`) from
# rehearsal.compose.yml, its own database volume, loopback ports 13001/13002,
# the same Logto and Postgres images as compose/identity/docker-compose.yml.
#
# Run by hand from a checkout, as an account in the docker group. Prints one
# PASS/FAIL line per check and a summary; exit 0 when every check passed.
# The throwaway (containers, volume, network) is removed on every exit path,
# and the run fails if any output line carried a client secret.
#
# Env: REHEARSAL_PROJECT (default logto-rehearsal), REHEARSAL_PORT (13001),
# REHEARSAL_ADMIN_PORT (13002), KEEP=1 to leave the throwaway up for poking.

set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "${HERE}/../.." && pwd)"
LIVE_COMPOSE="${REPO}/compose/identity/docker-compose.yml"
REHEARSAL_COMPOSE="${HERE}/rehearsal.compose.yml"
PROJECT="${REHEARSAL_PROJECT:-logto-rehearsal}"
export REHEARSAL_PORT="${REHEARSAL_PORT:-13001}"
export REHEARSAL_ADMIN_PORT="${REHEARSAL_ADMIN_PORT:-13002}"

if [[ "${PROJECT}" == identity || "${REHEARSAL_PORT}" == 3001 || "${REHEARSAL_ADMIN_PORT}" == 3002 ]]; then
  echo "rehearse: refusing the live identity project or its ports" >&2
  exit 2
fi
if [[ -n "$(docker ps -aq --filter "label=com.docker.compose.project=${PROJECT}")" ]]; then
  echo "rehearse: compose project ${PROJECT} already has containers; another rehearsal running?" >&2
  exit 2
fi
for port in "${REHEARSAL_PORT}" "${REHEARSAL_ADMIN_PORT}"; do
  if ss -Hltn "sport = :${port}" | grep -q .; then
    echo "rehearse: port ${port} is in use" >&2
    exit 2
  fi
done

REHEARSAL_LOGTO_IMAGE="$(sed -nE 's/^[[:space:]]*image:[[:space:]]*(ghcr\.io\/logto-io\/logto:[^[:space:]]+).*/\1/p' "${LIVE_COMPOSE}" | head -1)"
REHEARSAL_POSTGRES_IMAGE="$(sed -nE 's/^[[:space:]]*image:[[:space:]]*(postgres:[^[:space:]]+).*/\1/p' "${LIVE_COMPOSE}" | head -1)"
REHEARSAL_DB_PASSWORD="$(openssl rand -hex 16)"
export REHEARSAL_LOGTO_IMAGE REHEARSAL_POSTGRES_IMAGE REHEARSAL_DB_PASSWORD

WORK="$(mktemp -d)"
LOG="${WORK}/transcript.log"
compose() { docker compose -p "${PROJECT}" -f "${REHEARSAL_COMPOSE}" "$@"; }

teardown() {
  local rc=$?
  if [[ "${KEEP:-0}" == 1 ]]; then
    echo "rehearse: KEEP=1, throwaway left up: docker compose -p ${PROJECT} -f ${REHEARSAL_COMPOSE} down -v"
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
pass() { echo "PASS  $*"; passes=$((passes + 1)); }
fail() { echo "FAIL  $*"; fails=$((fails + 1)); }
assert_eq() {
  if [[ "$2" == "$3" ]]; then pass "$1: $3"; else fail "$1: got $2, want $3"; fi
}
# Run a tool under test: its output goes to the screen and the transcript the
# secret scan reads.
run() { "$@" 2>&1 | tee -a "${LOG}"; return "${PIPESTATUS[0]}"; }
expect_ok() {
  local what="$1"
  shift
  if run "$@"; then pass "${what}"; else fail "${what}"; fi
}
expect_fail() {
  local what="$1"
  shift
  if run "$@"; then fail "${what} (it succeeded)"; else pass "${what}"; fi
}
sql() { docker exec -i "$(compose ps -q postgres)" psql -X -q -At -U logto -d logto -c "$1"; }
admin() { run python3 "${HERE}/logto-admin.py" "$@"; }
# A read through the Management API, for assertions: prints one compact line.
api_get() {
  python3 - "$1" "$2" <<'PY'
import importlib.util, json, os, sys
spec = importlib.util.spec_from_file_location("la", os.path.join(os.environ["HERE"], "logto-admin.py"))
la = importlib.util.module_from_spec(spec)
spec.loader.exec_module(la)
api = la.Api(os.environ["LOGTO_ENDPOINT"], os.environ["LOGTO_M2M_APP_ID"], os.environ["LOGTO_M2M_APP_SECRET"])
path, expr = sys.argv[1], sys.argv[2]
if expr == "create-user":
    _, _, out = api.call("POST", path, {"username": "rehearsal_owner", "primaryEmail": "owner@rehearsal.invalid"})
    print(out["id"])
else:
    # these two are not paged lists: connectors is a plain list, sign-in-exp an object
    if path in ("/api/connectors", "/api/sign-in-exp"):
        items = api.call("GET", path)[2]
    else:
        items = api.list_all(path)
    print(json.dumps(eval(expr, {"items": items}), sort_keys=True))
PY
}
export HERE

echo "== throwaway ${PROJECT}: ${REHEARSAL_LOGTO_IMAGE} + ${REHEARSAL_POSTGRES_IMAGE}, ports ${REHEARSAL_PORT}/${REHEARSAL_ADMIN_PORT}"
compose up -d --wait --quiet-pull 2>&1 | tail -2
live_version="$(docker exec "$(compose ps -q logto)" node -p "require('./packages/core/package.json').version")"
echo "logto version in the throwaway: ${live_version}"

export IDENTITY_PROJECT="${PROJECT}"
export LOGTO_ENDPOINT="http://127.0.0.1:${REHEARSAL_PORT}"
export LOGTO_ADMIN_LEDGER="${WORK}/ledger.jsonl"
BOOT="${HERE}/logto-m2m-bootstrap.sh"
ENVF="${WORK}/m2m.env"
count_rows() {
  sql "select (select count(*) from applications where tenant_id='default' and name='firstmate-ops')
       || '/' || (select count(*) from application_secrets s join applications a on a.id = s.application_id
                   where a.tenant_id='default' and a.name='firstmate-ops')
       || '/' || (select count(*) from applications_roles ar join applications a on a.id = ar.application_id
                   where a.tenant_id='default' and a.name='firstmate-ops')"
}

echo "== bootstrap"
run bash "${BOOT}" status
expect_ok "bootstrap apply (first: inserts app, secret, role grant)" bash "${BOOT}" apply --env-out "${ENVF}"
assert_eq "rows app/secret/grant after apply" "$(count_rows)" 1/1/1
assert_eq "env-out file mode" "$(stat -c %a "${ENVF}")" 600
expect_ok "bootstrap apply (second: no change)" bash "${BOOT}" apply
assert_eq "rows app/secret/grant after re-apply (unchanged)" "$(count_rows)" 1/1/1
expect_fail "apply refuses to overwrite an existing env-out file" bash "${BOOT}" apply --env-out "${ENVF}"
expect_ok "bootstrap status" bash "${BOOT}" status

set -a
# shellcheck disable=SC1090
. "${ENVF}"
set +a
sed -n 's/^LOGTO_M2M_APP_SECRET=//p' "${ENVF}" >"${WORK}/secrets.pat"

echo "== admin script, on the live-inserted app (Logto not restarted)"
expect_ok "token-check (client_credentials, scope all, over loopback http)" admin token-check
expect_ok "ensure-role admin (creates)" admin ensure-role admin --description "lifekit admin"
expect_ok "ensure-role admin (exists)" admin ensure-role admin
owner="$(api_get /api/users create-user)"
echo "throwaway test user ${owner}"
expect_ok "assign-role by email (assigns)" admin assign-role owner@rehearsal.invalid admin
expect_ok "assign-role by username (already has it)" admin assign-role rehearsal_owner admin
assert_eq "owner's roles" "$(api_get "/api/users/${owner}/roles" '[r["name"] for r in items]')" '["admin"]'

rehearsal_password="$(openssl rand -hex 12)Aa1!"
echo "${rehearsal_password}" >>"${WORK}/secrets.pat"
set_password() { LOGTO_USER_PASSWORD="${rehearsal_password}" admin set-password "$@"; }
expect_fail "set-password without LOGTO_USER_PASSWORD" admin set-password rehearsal_owner
expect_ok "set-password (sets, then Logto's verify endpoint confirms)" set_password rehearsal_owner
assert_eq "owner has a password" "$(api_get /api/users '[u["hasPassword"] for u in items if u["id"] == "'"${owner}"'"]')" '[true]'
assert_eq "ledger entry for set-password holds ids only, no undo" \
  "$(python3 -c 'import json,sys; e=[json.loads(l) for l in open(sys.argv[1])][-1]; print(e["action"], sorted(e), e["user"])' "${LOGTO_ADMIN_LEDGER}")" \
  "set-password ['action', 'at', 'n', 'user'] {'id': '${owner}'}"
if grep -qF "${rehearsal_password}" "${LOGTO_ADMIN_LEDGER}"; then fail "the password is in the ledger"; else pass "the password is not in the ledger"; fi

expect_ok "ensure-app Grafana (creates, no URIs, as the console left it)" admin ensure-app Grafana
expect_ok "set-redirects Grafana (patches)" admin set-redirects Grafana \
  --redirect-uri https://box.invalid:3000/login/generic_oauth --post-logout-uri https://box.invalid:3000/login
expect_ok "set-redirects Grafana (already set)" admin set-redirects Grafana \
  --redirect-uri https://box.invalid:3000/login/generic_oauth --post-logout-uri https://box.invalid:3000/login
assert_eq "Grafana URIs as patched" \
  "$(api_get /api/applications '[a["oidcClientMetadata"] for a in items if a["name"] == "Grafana"]')" \
  '[{"postLogoutRedirectUris": ["https://box.invalid:3000/login"], "redirectUris": ["https://box.invalid:3000/login/generic_oauth"]}]'

expect_ok "ensure-app gate (creates with URIs, writes secret file)" admin ensure-app "lifekit sign-in gate" \
  --redirect-uri https://box.invalid:18790/oauth2/callback --redirect-uri https://box.invalid:18791/oauth2/callback \
  --post-logout-uri https://box.invalid:18790/ --post-logout-uri https://box.invalid:18791/ \
  --secret-file "${WORK}/gate.secret"
assert_eq "gate secret file mode" "$(stat -c %a "${WORK}/gate.secret")" 600
assert_eq "gate secret file holds a 32-char secret" "$(wc -c <"${WORK}/gate.secret")" 32
cat "${WORK}/gate.secret" >>"${WORK}/secrets.pat"
echo >>"${WORK}/secrets.pat"
expect_ok "ensure-app gate (exists, URIs already set)" admin ensure-app "lifekit sign-in gate" \
  --redirect-uri https://box.invalid:18790/oauth2/callback --redirect-uri https://box.invalid:18791/oauth2/callback \
  --post-logout-uri https://box.invalid:18790/ --post-logout-uri https://box.invalid:18791/
expect_fail "ensure-app refuses to overwrite the secret file" admin ensure-app "lifekit sign-in gate" --secret-file "${WORK}/gate.secret"
expect_fail "ensure-app refuses a name held by a non-Traditional app" admin ensure-app firstmate-ops

echo "== email connector (SMTP host smtp.invalid: nothing leaves the throwaway)"
smtp_password="abcdefghijklmnop"
echo "${smtp_password}" >>"${WORK}/secrets.pat"
smtp() { LOGTO_ADMIN_TEST_ONLY_SMTP_HOST=smtp.invalid LOGTO_SMTP_PASSWORD="abcd efgh ijkl mnop" admin set-email-connector --user rehearsal@example.invalid "$@"; }
expect_fail "email sign-in before the connector exists (Logto refuses)" admin set-sign-in-exp \
  --sign-in-identifiers email username --code-sign-in-identifiers email
expect_fail "send-test-email with no connector" admin send-test-email owner@rehearsal.invalid
expect_ok "set-email-connector (creates)" smtp
expect_ok "set-email-connector (already set)" smtp
expect_ok "set-email-connector (updates the sender)" smtp --from-name "Sign in"
assert_eq "connector id and sender as stored" \
  "$(api_get /api/connectors '[[c["connectorId"], c["config"]["fromEmail"]] for c in items]')" \
  '[["simple-mail-transfer-protocol", "Sign in <rehearsal@example.invalid>"]]'
expect_ok "email-code sign-in (with the connector in place)" admin set-sign-in-exp \
  --sign-in-identifiers email username --code-sign-in-identifiers email
assert_eq "sign-in methods as stored" \
  "$(api_get /api/sign-in-exp '[[m["identifier"], m["password"], m["verificationCode"]] for m in items["signIn"]["methods"]]')" \
  '[["email", true, true], ["username", true, false]]'
expect_fail "send-test-email (the SMTP host does not exist, so the send fails after the route accepted it)" \
  admin send-test-email owner@rehearsal.invalid

echo "== people (scripts/people/people.py, same app and ledger)"
people() { run python3 "${HERE}/../people/people.py" "$@"; }
expect_fail "people invite refuses an unknown right (no write)" people invite friend@rehearsal.invalid \
  --right backstage --right nope --host box.invalid
assert_eq "no user created by the refused invite" \
  "$(api_get /api/users '[u["primaryEmail"] for u in items if u["primaryEmail"] == "friend@rehearsal.invalid"]')" '[]'
expect_ok "people invite (creates user and role, assigns)" people invite Friend@Rehearsal.invalid \
  --right backstage --host box.invalid
expect_ok "people invite (second time: no change)" people invite friend@rehearsal.invalid \
  --right backstage --host box.invalid
friend="$(api_get /api/users '[u["id"] for u in items if u["primaryEmail"] == "friend@rehearsal.invalid"][0]' | tr -d '"')"
assert_eq "friend's roles" "$(api_get "/api/users/${friend}/roles" '[r["name"] for r in items]')" '["backstage"]'
assert_eq "friend has no username or password" \
  "$(api_get /api/users '[[u["username"], u.get("hasPassword")] for u in items if u["id"] == "'"${friend}"'"]')" '[[null, false]]'
expect_ok "people status (the friend)" people status friend@rehearsal.invalid
expect_ok "people status (everyone; the owner holds only admin)" people status

echo "== fleet identity (resource, scopes, M2M app; scripts/identity/fleet-agent.sh runs these)"
FLEET_RES="https://fleet.rehearsal.invalid/api"
fleet_scopes=(--scope fleet:read --scope fleet:recategorise)
ledger_lines() { wc -l <"${LOGTO_ADMIN_LEDGER}"; }
expect_ok "ensure-resource (creates resource and three scopes)" admin ensure-resource "${FLEET_RES}" \
  --name "Fleet apps" --scope fleet:read --scope fleet:recategorise --scope fleet:ungranted
expect_ok "ensure-m2m-app (creates app, role and grant; writes secret file)" admin ensure-m2m-app fleet-agent \
  --resource "${FLEET_RES}" "${fleet_scopes[@]}" --secret-file "${WORK}/fleet.secret"
assert_eq "fleet secret file mode" "$(stat -c %a "${WORK}/fleet.secret")" 600
cat "${WORK}/fleet.secret" >>"${WORK}/secrets.pat"
echo >>"${WORK}/secrets.pat"
lines_before="$(ledger_lines)"
expect_ok "ensure-m2m-app (again: no change)" admin ensure-m2m-app fleet-agent \
  --resource "${FLEET_RES}" "${fleet_scopes[@]}"
assert_eq "ledger lines unchanged by the re-run" "$(ledger_lines)" "${lines_before}"
fleet_role="$(api_get /api/roles '[r["id"] for r in items if r["name"] == "fleet-agent"][0]' | tr -d '"')"
assert_eq "fleet-agent role scopes as stored" "$(api_get "/api/roles/${fleet_role}/scopes" 'sorted(s["name"] for s in items)')" \
  '["fleet:read", "fleet:recategorise"]'
fleet_app="$(api_get /api/applications '[a["id"] for a in items if a["name"] == "fleet-agent"][0]' | tr -d '"')"
fleet_token() { LOGTO_M2M_APP_ID="${fleet_app}" LOGTO_M2M_APP_SECRET="$(cat "${WORK}/fleet.secret")" \
  admin token-check --resource "${FLEET_RES}" "$@"; }
expect_ok "fleet-agent gets a token for its scopes" fleet_token --scope fleet:read --scope fleet:recategorise
assert_eq "a scope the role lacks is not granted" \
  "$(fleet_token --scope fleet:ungranted | sed -n 's/^token ok: \(scope [^,]*\),.*/\1/p')" "scope (none)"
expect_ok "app-status (roles, scopes, secret count; no value)" admin app-status fleet-agent
expect_ok "rotate-secret (new secret to a file, old deleted)" admin rotate-secret fleet-agent \
  --secret-file "${WORK}/fleet.secret.new"
cat "${WORK}/fleet.secret.new" >>"${WORK}/secrets.pat"
echo >>"${WORK}/secrets.pat"
expect_fail "the old secret no longer gets a token" fleet_token --scope fleet:read
mv -f "${WORK}/fleet.secret.new" "${WORK}/fleet.secret"
expect_ok "the new secret gets a token" fleet_token --scope fleet:read
expect_ok "revoke-app (role taken away)" admin revoke-app fleet-agent
assert_eq "revoked: Logto still issues a token, but with no scope" \
  "$(fleet_token --scope fleet:read | sed -n 's/^token ok: \(scope [^,]*\),.*/\1/p')" "scope (none)"
expect_ok "revoke-app again (already revoked)" admin revoke-app fleet-agent
expect_ok "undo the revocation (role back)" admin undo
assert_eq "restored: the scope is back" \
  "$(fleet_token --scope fleet:read | sed -n 's/^token ok: \(scope [^,]*\),.*/\1/p')" "scope fleet:read"
expect_ok "revoke-app --delete (no undo)" admin revoke-app fleet-agent --delete
expect_fail "deleted: no token at all" fleet_token --scope fleet:read

echo "== ledger, then undo every change in reverse"
admin ledger
while python3 "${HERE}/logto-admin.py" ledger | python3 -c '
import json, sys
es = [json.loads(l) for l in sys.stdin]
done = {e["of"] for e in es if e["action"] == "undo"}
sys.exit(0 if any("undo" in e and e["n"] not in done for e in es) else 1)'; do
  run python3 "${HERE}/logto-admin.py" undo || { fail "undo"; break; }
done
expect_fail "undo with nothing left" admin undo
assert_eq "apps after undo (Grafana and gate deleted)" "$(api_get /api/applications '[a["name"] for a in items]')" '["firstmate-ops"]'
assert_eq "connectors after undo (email connector deleted)" "$(api_get /api/connectors '[c["connectorId"] for c in items]')" '[]'
assert_eq "M2M roles and API resources after undo (fleet identity gone)" \
  "$(api_get /api/roles '[r["name"] for r in items if r["type"] == "MachineToMachine" and r["name"] == "fleet-agent"]')$(api_get /api/resources '[r["indicator"] for r in items if "rehearsal.invalid" in r["indicator"]]')" '[][]'
assert_eq "User roles after undo" "$(api_get /api/roles '[r["name"] for r in items if r["type"] == "User"]')" '[]'

echo "== removal"
held_token_ok=0
token_file="${WORK}/held.token"
python3 - "${token_file}" <<'PY'
import importlib.util, os, sys
spec = importlib.util.spec_from_file_location("la", os.path.join(os.environ["HERE"], "logto-admin.py"))
la = importlib.util.module_from_spec(spec)
spec.loader.exec_module(la)
api = la.Api(os.environ["LOGTO_ENDPOINT"], os.environ["LOGTO_M2M_APP_ID"], os.environ["LOGTO_M2M_APP_SECRET"])
api.token()
fd = os.open(sys.argv[1], os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
os.write(fd, api._token.encode())
PY
expect_ok "bootstrap remove" bash "${BOOT}" remove
assert_eq "rows app/secret/grant after remove" "$(count_rows)" 0/0/0
expect_fail "token-check after remove (no new token)" admin token-check
expect_ok "bootstrap remove again (nothing to remove)" bash "${BOOT}" remove
expect_ok "bootstrap status (absent)" bash "${BOOT}" status
if [[ "$(curl -s -o /dev/null -w '%{http_code}' -H @<(printf 'Authorization: Bearer %s\n' "$(cat "${token_file}")") \
  "${LOGTO_ENDPOINT}/api/applications")" == 200 ]]; then
  held_token_ok=1
fi
echo "INFO  a token issued before remove still answers: $([[ ${held_token_ok} == 1 ]] && echo "yes (valid until it expires, <= 1h)" || echo no)"

echo "== secret scan"
if grep -qFf "${WORK}/secrets.pat" "${LOG}"; then
  fail "a client secret appeared in the output"
else
  pass "no client secret in any output ($(wc -l <"${LOG}") lines scanned)"
fi

echo "== ${passes} passed, ${fails} failed"
[[ "${fails}" -eq 0 ]]
