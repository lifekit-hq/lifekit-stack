# Spike: oauth2-proxy and a Logto machine token (2026-12-08)

Issue 926, from the issue 790 secrets scout. The proposed cut has internal services call each other
with a Logto client-credentials token that the edge's oauth2-proxy verifies, in place of a bearer of
their own. oauth2-proxy's docs cover issuer and audience checks for a bearer JWT. They do not say
which identity it asserts for a machine token that has no email, and oauth2-proxy has no scope
check. This spike answers both on a throwaway Logto. No live service, token or config was changed.

Versions: Logto `1.44.0` and oauth2-proxy `v7.15.5`, the images `compose/identity/` and
`compose/edge/` pin. Result of the last run: 27 checks passed, 0 failed.

## Answers

| Question | Answer |
| --- | --- |
| Identity header for a machine token | `X-Auth-Request-User` = `X-Auth-Request-Email` = the token's `sub`, which for a client-credentials token is the Logto app id (an opaque 21-character id). It is never empty: Logto always sets `sub`, and oauth2-proxy copies the user into the email when the token has no email. With a Logto custom JWT script (below) and `--oidc-email-claim=preferred_username`, `X-Auth-Request-Email` becomes `service:<app name>`. That is the header and value form the OpenClaw gateway already reads (`trustedProxy.userHeader`, `service:prometheus`). |
| Per-route authorization | `allowed_groups=<scope>[,<scope>...]` on the check URL of each route's Traefik `forwardAuth` middleware. Both `/oauth2/auth` and the forward-auth root `/` that the edge already uses accept it. The list is any-of (seen by hand during the spike; not one of the script's checks). All-of would be two middlewares in a chain (not tested). This works only once the groups hold one entry per scope: Logto's `scope` claim is a single space-separated string, so a custom JWT `scopes` array is needed (details below). |
| Fallback | No fallback is needed for the identity, which is never empty. If the custom JWT script cannot be used, there are two options. **(a)** Without it: key the gateway's allowlist on the app id, and have each caller request one scope per token, which `scope` alone already supports. **(b)** A small verifier in front of the gateway, used as the forwardAuth target: it checks ES384 against Logto's JWKS, plus `iss`, `aud`, `exp` and the route's scope, and answers `X-Auth-Request-Email: service:<name>` from an app-id map kept in the repo. (b) is not built. |

## What was observed

The test client is an M2M app with role scopes `fleet:read` and `fleet:write` on resource
`https://fleet.rehearsal.invalid/api`. Its token's claims, as Logto ships it:

```json
{"aud": "https://fleet.rehearsal.invalid/api", "client_id": "<app id>", "exp": 1796735316,
 "iat": 1796731716, "iss": "https://logto-rehearsal.invalid:13011/oidc", "jti": "...",
 "scope": "fleet:read fleet:write", "sub": "<app id>"}
```

There is no `email`, `roles` or `groups` claim. The three proxies run with the edge's settings
(`compose/edge/docker-compose.yml`), plus `OAUTH2_PROXY_SKIP_JWT_BEARER_TOKENS=true` and
`OAUTH2_PROXY_OIDC_EXTRA_AUDIENCES=<resource>`. They differ only in where groups come from:

| Proxy | Groups claim | Bearer `fleet:read fleet:write` on `/` | `X-Auth-Request-*` answered |
| --- | --- | --- | --- |
| `proxy-edge` (the live edge's own: allowed group `admin`) | `roles` | 403 (`/oauth2/auth`: 401) | none |
| `proxy-scope` | `scope` | 202 | `User=<app id>`, `Email=<app id>`, `Groups=fleet:read fleet:write` |
| `proxy-scopes` + custom JWT | `scopes`, email claim `preferred_username` | 202 | `User=<app id>`, `Email=service:rehearsal-client`, `Preferred-Username=service:rehearsal-client`, `Groups=fleet:read,fleet:write` |

Per-route checks (a blank cell was not tested):

| Route asks (`allowed_groups=`) | Token holds | `proxy-scope` | `proxy-scopes` + custom JWT |
| --- | --- | --- | --- |
| `fleet:read` | `fleet:read` | 202 | 403 for a token minted before the script: no `scopes` claim, so it fails closed |
| `fleet:write` | `fleet:read` | 403 | |
| `fleet:read` | `fleet:read fleet:write` | **403**: one group, `"fleet:read fleet:write"` | 202 |
| `fleet:write` | `fleet:read fleet:write` | 403 | 202 |
| `fleet:admin` | `fleet:read fleet:write` | | 403 |
| `fleet:read` | no scope (the scope it asked for, `fleet:admin`, is not in its role) | 403 | |
| *(none)* | no scope | **202** | |

Refusals, all on `proxy-scope`:

- A request with no bearer gets 401, on an API route and on `/oauth2/auth`.
- A Management API token (audience `https://default.logto.app/api`, not in the allowed list) gets 401.
- The same token with a forged signature gets 401.

## What it means for the cut (issue 790)

- **The live edge instance cannot take machine tokens as configured.** Its global
  `allowed-group admin` comes from `roles`, and an M2M token has no `roles`, so the token is
  refused. Groups have one claim per instance, so a browser session (groups from `roles`) and a
  machine token (groups from `scopes`) cannot share one. The shape that works is a second
  oauth2-proxy, used only by machine routes on `openclaw-internal`-style entrypoints. Its settings:
  `skip-jwt-bearer-tokens`, `oidc-extra-audiences=<resource>`, groups claim `scopes`, email claim
  `preferred_username`, and no global allowed group.
- **Every machine route must carry `allowed_groups`.** A route without it admits any valid token for
  the audience, including one with no scope. oauth2-proxy fails open here, so this needs a check in
  the lint, not a convention.
- **Use `oidc-extra-audiences`, not `extra-jwt-issuers`.** `extra-jwt-issuers` runs discovery on the
  issuer URL at start. The edge's containers cannot reliably reach the tailnet issuer, as the
  comments in `compose/edge/docker-compose.yml` say. The main provider's verifier is already set up
  with Logto's in-network JWKS URL, and adding the resource as an extra audience was enough.
- **The custom JWT script** is the `client-credentials` entry of Logto's JWT customizer. Logto's
  open-source edition 1.44 runs it, and it changes nothing for browser sign-in:

  ```js
  const getCustomJwtClaims = async ({ token, context }) => ({
    scopes: String(token.scope || '').split(' ').filter(Boolean),
    preferred_username: 'service:' + context.application.name,
  });
  ```

  It is tenant-wide: every client-credentials token gets these claims, `firstmate-ops` tokens
  included, which is harmless. The identity it yields follows the app name. Logto does not require
  app names to be unique, and an admin can rename an app. `logto-admin.py ensure-m2m-app` keeps
  names unique by matching on the name. The app id in `X-Auth-Request-User` is the unambiguous
  identity if the name is ever in doubt.
- Revocation is unchanged from the runbook: a token stays valid until `exp`, at most an hour.

Not tested: how Logto behaves when the custom JWT script throws, and a browser sign-in through a
proxy that also has `skip-jwt-bearer-tokens` on. The cut does not need either, since the machine
instance is separate.

## Reproduce

From a checkout, as an account in the docker group (about two minutes; it removes everything it
started when it exits):

```bash
bash scripts/identity/rehearse-m2m-bearer.sh
```

The script uses its own compose project, `logto-bearer-rehearsal`, built from
`scripts/identity/rehearsal.compose.yml` and `scripts/identity/rehearsal-bearer.compose.yml`. It
listens on loopback ports 13011/13012 (Logto) and 14180-14182 (the proxies). It does the following:

1. Bootstraps `firstmate-ops` into the throwaway (`logto-m2m-bootstrap.sh`).
2. Creates the gate's OIDC app, the resource and the test M2M app (`logto-admin.py ensure-app`,
   `ensure-resource`, `ensure-m2m-app`).
3. Mints tokens, starts the proxies and runs every check above.
4. Installs the custom JWT script with `PUT /api/configs/jwt-customizer/client-credentials` and
   checks again.

It fails if a secret or a token reaches its output. The core of it by hand: run it with `KEEP=1`,
which leaves the throwaway up and keeps the work dir it prints (mode 0700, holding the test
client's `client.id` and `client.secret`); remove both when done.

```bash
# mint (the test client's id and secret from the kept work dir)
W=<work dir printed by the KEEP=1 run>
TOKEN="$(curl -s -u "$(cat "$W/client.id"):$(cat "$W/client.secret")" -d grant_type=client_credentials \
  --data-urlencode resource=https://fleet.rehearsal.invalid/api -d 'scope=fleet:read fleet:write' \
  http://127.0.0.1:13011/oidc/token | python3 -c 'import json,sys; print(json.load(sys.stdin)["access_token"])')"
# send it through a proxy; print the identity headers it answers with
curl -s -o /dev/null -D - -H "Authorization: Bearer $TOKEN" \
  'http://127.0.0.1:14182/oauth2/auth?allowed_groups=fleet:read' | grep -i '^x-auth-request-'
```
