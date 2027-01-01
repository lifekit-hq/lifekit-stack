# Secrets: inventory and boundaries

**Infinitary Secrets on lifekit-vps is the one store.** It holds the master
copy of every value in the two SOPS files below, the values of the operator
files that still have a consumer, and the crew's age key. The two SOPS files
are the copy that compose and the OpenClaw gateway read. Nobody edits them
toward a new value by hand: a value is replaced in Infinitary Secrets and then
written into its file by an approved publish run, which ships as a pull
request, merged once CI is green
([runbook, "Replacing a value"](./secrets-runbook.md#replacing-a-value)).
Where another page still says `edit.sh`, `set-secret.sh` without a flag or
`sudo bash scripts/secrets/render-stack-env.sh`, that is the owner's key-file path:
the crew uses "Replacing a value" and move 2 of "The four moves" instead, and a
value written by key file is then brought into Infinitary Secrets under the same name.
Removing a name from a file is likewise the owner's key-file step: `--publish`
refuses an empty value, so the owner unsets it by key file and then forgets the
stored value in Infinitary Secrets.

Every secret the stack uses is listed here, by name, with the boundary it
lives in, who consumes it, who owns it, how often it rotates and when it last
did. `scripts/tests/test_secrets.py` holds this page and the encrypted files
to each other on every PR: a name in a file that is not on this page fails
CI, and so does a row here with no entry in its file. The same test reads
every compose file, and a secret-shaped `${NAME}` there with no row on this
page fails CI too. **No secret exists that is not in this inventory.**

There is no vault server and no store built here: Infinitary Secrets holds the
master values, and SOPS with age (the same pair finance-sentry uses on this
box) holds the copy the services read.

## What an approval protects

A crew run gets a value only as an environment variable of one program, after
the owner approves that run on an enrolled device. lifekit-vps has no screen,
so it offers no Always allow: a task asks for one press ("Only this time", or
"Allow for this task" for that task's later runs of the same program with the
same secrets). After a restart the owner also unlocks the keyring once, from
Settings, Secrets.

**The approval is a record, not a lock.** The crew's account on lifekit-vps has
passwordless sudo, so a shell there can read the rendered env files, the gateway's age
key and any key file left on disk without asking. While the keyring is
unlocked, a program running as that account can also read Infinitary's root
key from GNOME Keyring and with it every stored value. The approval decides
what Infinitary hands out and writes down who used what; it does not stop a
process that goes around Infinitary.

## Two files, two keys

| File | Boundary | Recipients | Who decrypts | Holds |
| --- | --- | --- | --- | --- |
| `secrets/lifekit.env.sops` | **master** | captain + crew | the crew, inside an approved run that receives the crew key as `SOPS_AGE_KEY`; the captain, with their own key (offline copy in KeePassXC); the box only during bootstrap or a render, through one of those keys | every compose-interpolated secret and setting; parked secrets |
| `secrets/lifekit-gateway.env.sops` | **gateway** | captain + crew + gateway | the OpenClaw gateway's exec resolver, with `/srv/lifekit-secrets/gateway/lifekit-gateway.agekey` (lifekit, 0400); either operator, to edit | only what OpenClaw resolves through a SecretRef and nothing else uses |

Least privilege between the files is structural: the gateway key is a
recipient of the gateway file only, so a compromised gateway (or an
exec-capable agent inside it, which runs as the same uid and can read what
the gateway reads) reaches the five bot tokens in the gateway file (only the enabled
accounts' are held in memory), and nothing from the master file. The operator keys never sit on
a service account.

The operator set is {captain, crew}: both are recipients of both
files, and the gateway key is the one identity that is in the gateway file
and never in master (`test_sops_yaml_boundaries` holds this). The crew key is
the age key first minted for firstmate on 2026-10-05; it kept its recipient
when it moved into Infinitary Secrets, so nothing was re-keyed. It exists so
the crew never borrows the captain's key, and it is revoked on its own
(secrets runbook, "crew age key").

Both files are dotenv: key names are plaintext, values are encrypted, and
git history is the change log (one rotation, one commit). Recipients are in
`.sops.yaml`.

**How each boundary reaches its consumer**

- **master -> compose.** `scripts/secrets/render-stack-env.sh` decrypts
  the master file into one env file per reader,
  `/srv/lifekit-secrets/env/<name>.env` (root:lifekit 0640): one per compose
  project (`compose`, the platform; `openclaw`; `identity`; `edge`; `wger`;
  `learn-mcp`; `memory-mcp`; `reminder-bot`) and `offbox-backup` for the
  off-box backup's host timers. `scripts/secrets/env-files.txt` routes each
  key to the files of the readers that read it, and
  `scripts/tests/test_env_files.py` holds that routing to every compose file's
  interpolations, so a project's file holds its own keys and no other
  project's. `PARKED_*` and `GITHUB_APP_PRIVATE_KEY` are never written. Each
  deploy passes its project's file as `--env-file`
  (`scripts/lib/deploy-common.sh`); compose interpolates the names the
  services reference and passes nothing else. The files are outside every
  container mount and outside the OpenClaw state dir. (Until 2026-09-19 the
  env file was `/srv/openclaw/config/.env`, which the gateway also loaded as
  its global dotenv - every secret was readable from inside any exec-capable
  agent. Until the per-project split it was one shared
  `/srv/lifekit-secrets/stack.env` that every project read; no reader opens it
  now, and the render removes any copy it finds.)
- **gateway -> OpenClaw.** `compose/openclaw-gateway/platform.patch.json`
  registers an exec SecretRef provider `sops`
  (`/opt/lifekit-secrets/sops-resolver.py`, in the image) and points each
  enabled Telegram account's `botToken` at it. A disabled account carries no
  ref (runbook, "Telegram bot tokens: enabled accounts only"). The resolver speaks OpenClaw's exec
  protocol (ids in on stdin, JSON values out on stdout), runs the image's
  pinned `sops` once per request against the file mounted read-only from this
  checkout, with the gateway key mounted read-only from
  `/srv/lifekit-secrets/gateway/`. The file holds no Console key: `api` mode
  (runbook, "OpenClaw auth mode") needs a new `ANTHROPIC_API_KEY` first, and
  `scripts/openclaw-auth/auth-mode.sh api` then points each agent's
  `anthropic:api-key` auth profile at it (`anthropic-api-key`, a ref in each
  agent's auth store on the box, not in the patch). The deploy's platform-patch dry run
  resolves those refs (`--allow-exec`) before writing anything, and
  `openclaw secrets reload` after every deploy picks up rotated values.

## The logins the agents use

| Login | Examples | Where it lives | Renewed by |
| --- | --- | --- | --- |
| The owner's site sign-ins | websites the agents browse as the owner | the agents' Chrome profile (`openclaw`) under Kit's own user in the owner's PC's WSL; not on lifekit-vps and not in any store | the owner, by signing in there |
| Grants that renew themselves | the two Google Workspace refresh tokens, the Drive uploader's rclone grant, the Codex OAuth profile, Infinitary's own Claude sign-in | with the program that holds them (see "Not in these files"); they rotate on use, so no store can keep a current copy | the owner's consent or sign-in again, when one stops working |
| Tokens and keys | `CLAUDE_OAUTH_TOKEN`, the bot tokens, MCP bearers, `WGER_API_TOKEN`, the GitHub App key | Infinitary Secrets, copied into the two SOPS files | a replace in Infinitary Secrets, a publish run, a merged pull request |
| The owner's passwords, card numbers and one-time codes | a bank or mail password, a payment card, an SMS or authenticator code | never given to the agents and never in the store | the owner types them where they are needed |

The last row is about the owner's own accounts. Service passwords the stack
mints for itself are ordinary secrets, and the fleet's own Google account has
its password and authenticator seed parked in the master file
(`PARKED_FLEET_GOOGLE_*`).

## Naming

One convention across both files: `<CONSUMER>_<PURPOSE>` in upper snake
case (`KIT_BOT_TOKEN`, `FINANCE_SENTRY_MCP_TOKEN`). An exec SecretRef id
may not contain an underscore, so the gateway file's keys are referenced in
lower-kebab form: `kit-bot-token` names `KIT_BOT_TOKEN`; the resolver maps one
to the other and nothing else. A secret with no consumer carries the
`PARKED_` prefix, stays in the master file, is never rendered, and is either
given a consumer or deleted at its next review.

## Inventory: secrets

Owner is who can mint a replacement. Rotation is the cadence plus the
trigger; the rows below that sat agent-readable before 2026-09-19 (report
`guard-6-gaps-secrets`, section 3.1) point to the runbook's "Rotation on
migration" paragraph, which records that debt as accepted rather than
carrying a pending trigger here. Last rotated is the date of the last known
new value; "not recorded" is exactly that, and the first rotation after
this inventory sets it.

### gateway - `secrets/lifekit-gateway.env.sops`

| Name | Boundary | Class | Consumers | Owner | Rotation | Last rotated | File |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `KIT_BOT_TOKEN` | gateway | telegram-bot | openclaw-gateway, Telegram account `default` (Kit). Was `TELEGRAM_BOT_TOKEN`. | captain (BotFather) | on exposure; migration debt accepted (runbook: Rotation on migration) | not recorded | `secrets/lifekit-gateway.env.sops` |
| `CAREER_BOT_TOKEN` | gateway | telegram-bot | openclaw-gateway, Telegram account `career`. Was `FABLE_BOT_TOKEN`: the `fable` account is gone, `career` replaced it on the live roster (re-derived at PR time, not carried over from the original design). The account is disabled, so the platform patch drops its ref and the value stays in the file unread. | captain (BotFather) | on exposure; migration debt accepted (runbook: Rotation on migration) | not recorded | `secrets/lifekit-gateway.env.sops` |
| `FINANCE_BOT_TOKEN` | gateway | telegram-bot | openclaw-gateway, Telegram account `finance`. | captain (BotFather) | on exposure; migration debt accepted (runbook: Rotation on migration) | not recorded | `secrets/lifekit-gateway.env.sops` |
| `LEARNING_BOT_TOKEN` | gateway | telegram-bot | openclaw-gateway, Telegram account `reading` (learnclaw's own bot, enabled for the daily LeetCode problem, #594). | captain (BotFather) | on exposure; migration debt accepted (runbook: Rotation on migration) | not recorded | `secrets/lifekit-gateway.env.sops` |
| `SOCIAL_BOT_TOKEN` | gateway | telegram-bot | openclaw-gateway, Telegram account `social`. Literal copies in two `openclaw.json` backups from 2026-07 - purged by the runbook. The account is disabled, so the platform patch drops its ref and the value stays in the file unread. | captain (BotFather) | on exposure; migration debt accepted (runbook: Rotation on migration) | not recorded | `secrets/lifekit-gateway.env.sops` |
| `WGER_API_TOKEN` | gateway | api-token | openclaw-gateway, through SecretRef id `wger-api-token`: the `workout-log` skill's `apiKey` (`skills.entries.workout-log.apiKey` in `platform.patch.json`), which OpenClaw hands to the skill's run as `WGER_API_TOKEN` (`primaryEnv`) so `wger.py` can send `Authorization: Token <token>` to wger. Kit's token for the wger owner account; no pair outside the gateway. | crew (`manage.py drf_create_token` in `wger-web-1`, runbook "Kit and wger") | on exposure, or when wger answers 401 or 403 (revoked) | 2026-11-23 (created) | `secrets/lifekit-gateway.env.sops` |
| `CLAUDE_OAUTH_TOKEN` | gateway | api-token | openclaw-gateway, through SecretRef id `claude-oauth-token`: the gateway's Claude Code (the `claude-cli` runtime) runs on it, set as `CLAUDE_CODE_OAUTH_TOKEN` for the Claude Code process only by `claude-token-wrapper.py`, and it is a SecretRef target for the `anthropic:setup-token` profile (secrets runbook, "Claude service token"); NOT an OpenClaw fallback (OpenClaw's own client must not present a subscription token, runbook "OpenClaw auth mode"); devclaw reads it too once it resumes. A one-year setup-token from `claude setup-token`. | captain (`claude setup-token`) | yearly, before it expires: the `setup-token-expiring` alert fires 30 days ahead. Expires 2027-09-30. | 2026-09-30 (created) | `secrets/lifekit-gateway.env.sops` |

### master - `secrets/lifekit.env.sops`

| Name | Boundary | Class | Consumers | Owner | Rotation | Last rotated | File |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `OPENCLAW_GATEWAY_TOKEN` | master | api-token | openclaw-gateway (`gateway.auth.token`, env ref) and openclaw-cli in token mode; edge `traefik`, which matches it as the bearer of OpenClaw's service clients on its internal entrypoint (`compose/edge/traefik/openclaw.yml`, read once at start: restart traefik after a rotation); prometheus (compose secret `openclaw_gateway_token`, scraped through the edge), `scripts/deploy.sh`. In trusted-proxy mode the gateway no longer accepts it (runbook "OpenClaw behind the sign-in gate"). Pairs: lifekit-dashboard `/srv/dashboard/.env`, finance-sentry `docker/.env.sops` (`OPENCLAW_GATEWAY_TOKEN`, presented to `openclaw-edge:18893`). | captain (`openssl rand -hex 32`) | on exposure; yearly review | not recorded | `secrets/lifekit.env.sops` |
| `OPENCLAW_GATEWAY_PASSWORD` | master | admin-password | openclaw-gateway and openclaw-cli in trusted-proxy mode only (`gateway.auth.password`, `${OPENCLAW_GATEWAY_PASSWORD}` env template; compose overlay `compose/openclaw/trusted-proxy.yml`). The gateway accepts it from local-direct callers only (loopback, no forwarded headers): the in-container CLI and the deploy's `exec` calls. No pair: nothing off the gateway holds it. | crew (`openssl rand -hex 32` straight into `sops set`) | on exposure; a change needs a gateway recreate | 2026-10-19 (created) | `secrets/lifekit.env.sops` |
| `OPENCLAW_HOOK_TOKEN` | master | api-token | openclaw-gateway (`hooks.token`, env ref); finance-sentry presents it as the hook caller. | captain (`openssl rand -hex 32`) | on exposure; yearly review; the token is shared per gateway, so finance-sentry's pair changes with it | 2026-09-18 (created) | `secrets/lifekit.env.sops` |
| `OPENCLAW_HOOK_PATH` | master | api-token | openclaw-gateway (`hooks.path`, env ref); finance-sentry calls it. A non-guessable path is a credential. | captain | with `OPENCLAW_HOOK_TOKEN` | 2026-09-18 (created) | `secrets/lifekit.env.sops` |
| `KIT_BROWSER_CDP_TOKEN` | master | api-token | kit-browser (`OPENCLAW_BROWSER_CDP_AUTH_TOKEN`: its CDP relay answers 401 without it, as the Bearer or the Basic password) and openclaw-gateway (`KIT_BROWSER_CDP_TOKEN`, expanded by the env template in the `signed-in` browser profile's `cdpUrl` in `platform.patch.json`; `cdpUrl` is a plain string in OpenClaw's schema, so it takes no SecretRef object). Both read the one env file, so the value is master. No pair outside the OpenClaw project. | crew (`openssl rand -hex 32` in a `bring`, then the publish run) | on exposure; a change recreates the gateway and kit-browser (the deploy does, the env changes) | 2026-12-30 | `secrets/lifekit.env.sops` |
| `KIT_BROWSER_VNC_PASSWORD` | master | api-token | kit-browser (`OPENCLAW_BROWSER_VNC_PASSWORD`: its x11vnc screen-sharing server asks for it, VNC password auth, and does not start without it) and openclaw-gateway (`KIT_BROWSER_VNC_PASSWORD`, mounted as a compose secret at `/run/secrets/kit-browser-vnc-password`, the file `desktop.host.passwordFile` in `platform.patch.json` names). Both read the one env file, so the value is master. VNC password auth keeps only the first 8 characters, so the value is 8 hex characters. No pair outside the OpenClaw project. | crew (`openssl rand -hex 4` in a `bring`, then the publish run) | on exposure; a change recreates kit-browser (the deploy does, the env changes); the gateway needs `up -d --force-recreate openclaw-gateway` after the render, since its secret file keeps the old value until then | 2026-12-31 | `secrets/lifekit.env.sops` |
| `DEVCLAW_BOT_TOKEN` | master | telegram-bot | grafana (alert contact point), notify-relay. Two consumers outside the gateway, so master, not gateway. | captain (BotFather) | on exposure; migration debt accepted (runbook: Rotation on migration) | not recorded | `secrets/lifekit.env.sops` |
| `REMINDER_BOT_TOKEN` | master | telegram-bot | reminder-bot (`BOT_TOKEN`), compose project `reminder-bot`; `scripts/deploy-project.sh` brings the project up only when it is set. | captain (BotFather) | on exposure | 2026-10-29 (created) | `secrets/lifekit.env.sops` |
| `FINANCE_SENTRY_MCP_TOKEN` | master | mcp-bearer | openclaw-gateway (`mcp.servers.finance-sentry.headers`, env template). A finance-sentry service token (its `auth.McpServiceTokens` row, label `openclaw-ledger`), not a generated string; the MCP host checks its jti on every request. No code reads finance-sentry's `docker/.env.sops` `MCP_TOKEN`. | captain | on exposure; yearly (the token lasts 365 days) | 2026-12-17 (rotated; the leaked token from 2026-07-05 revoked) | `secrets/lifekit.env.sops` |
| `LEARN_MCP_TOKEN` | master | mcp-bearer | learn-mcp (the study coach's claude.ai connector, `compose/learn-mcp/`): every request must carry it as `Authorization: Bearer`, compared in constant time. The owner holds the one other copy, in the claude.ai connector's request header, read once from the owner-only file `scripts/learn-mcp/token.sh` writes. Empty until that script is first run; while it is empty the deploy leaves the project down. | captain (`bash scripts/learn-mcp/token.sh`; docs/runbook.md "learn-mcp (the study coach's connector)") | on exposure; the same command rotates | not yet set | `secrets/lifekit.env.sops` |
| `MEMORY_MCP_TOKEN` | master | mcp-bearer | memory-mcp (the chat apps' connector, `compose/memory-mcp/`): every request must carry it as `Authorization: Bearer`, compared in constant time. The other copies are the owner's in Secrets, the copy the `memory-vault` Infinitary entry was given (Infinitary's own store for its program), and each chat app's connector header once it is added (docs/runbook.md "memory-mcp (the chat apps' connector)"). The deploy leaves the project down while it is empty. | crew (the publish run in docs/secrets-runbook.md "Replacing a value"; a new value is one run) | on exposure; the same run rotates | 2026-12-24 | `secrets/lifekit.env.sops` |
| `BUGSINK_SECRET_KEY` | master | api-token | bugsink (`compose/bugsink/`, rendered into its env file), which signs its sessions with it. At least 50 random characters; changing it signs everyone out and nothing else. `deploy-project.sh bugsink` leaves the project down while it is empty. | crew (`openssl rand -hex 32` in a `bring`, then the publish run) | on exposure | 2026-12-29 | `secrets/lifekit.env.sops` |
| `BUGSINK_CREATE_SUPERUSER` | master | admin-password | bugsink: its first and only account, `<email>:<password>`, created on first start; read at every start and ignored once the account exists, so a later password change is made in Bugsink. | crew (generated in a `bring`, then the publish run) | on exposure; in Bugsink's own account page | 2026-12-29 | `secrets/lifekit.env.sops` |
| `ERRORS_CANARY_DSN` | master | api-token | bugsink (the error door's daily canary, `compose/bugsink/`, rendered into its env file): the DSN of the Bugsink project `canary`. A DSN's key only authorizes sending events to its project. Empty turns the canary off. | crew (`scripts/errors/add-project.sh canary` run through a `bring`, then the publish run) | with the project: recreate it in Bugsink and run `scripts/errors/add-project.sh canary` again | 2026-12-29 | `secrets/lifekit.env.sops` |
| `GOOGLE_OAUTH_CLIENT_ID` | master | oauth-client | google-workspace-mcp | captain (Google Cloud console) | on exposure | not recorded | `secrets/lifekit.env.sops` |
| `GOOGLE_OAUTH_CLIENT_SECRET` | master | oauth-client | google-workspace-mcp (re-issue the refresh token with `scripts/google-mcp-bootstrap.sh` if the client changes) | captain (Google Cloud console) | on exposure | not recorded | `secrets/lifekit.env.sops` |
| `FLEET_GOOGLE_OAUTH_CLIENT_ID` | master | oauth-client | google-workspace-mcp-fleet (`GOOGLE_OAUTH_CLIENT_ID`, compose project `openclaw`): a new sign-in, and the expiry watch's refresh test of its grant. Minted in the fleet account's own Cloud project, not Kit's (`docs/google-mcp-setup.md`, "The fleet connector"); the same client the stored grant was issued to. | captain (the fleet's Google Cloud console) | on exposure; a new id also needs a new refresh token, `scripts/google-mcp-bootstrap.sh fleet` (secrets runbook, oauth-client) | 2026-12-20 (stored) | `secrets/lifekit.env.sops` |
| `FLEET_GOOGLE_OAUTH_CLIENT_SECRET` | master | oauth-client | google-workspace-mcp-fleet (`GOOGLE_OAUTH_CLIENT_SECRET`); the pair of the row above. | captain (the fleet's Google Cloud console) | on exposure, in the fleet project's console (secrets runbook, oauth-client) | 2026-12-20 (stored) | `secrets/lifekit.env.sops` |
| `PARKED_FLEET_GOOGLE_PASSWORD` | master | parked | the fleet's Google account password (rotated 2026-11-12). No compose service or host unit reads it: the fleet reads it from this file with its operator key when it signs in to its own account, so it is parked and never rendered into an env file. | fleet | on exposure, or when the fleet account is re-keyed (set it in the fleet Chrome profile first, then here) | 2026-11-12 | `secrets/lifekit.env.sops` |
| `PARKED_FLEET_GOOGLE_TOTP_SECRET` | master | parked | the base32 seed of the fleet Google account's authenticator (2-Step Verification), set 2026-11-12. Same reader and same reason as the password: parked, never rendered. | fleet | with the password | 2026-11-12 | `secrets/lifekit.env.sops` |
| `GRAFANA_ADMIN_PASSWORD` | master | admin-password | grafana (first boot only - later changes need `grafana cli admin reset-admin-password`), `scripts/deploy.sh` provisioning reloads | captain | on exposure | not recorded | `secrets/lifekit.env.sops` |
| `PARKED_BINANCE_API_KEY` | master | parked | none since 2026-07-11 (the Binance MCP was dropped). Was `BINANCE_API_KEY` in the gateway env. Not revoked: the captain rotates it at Binance later. | captain (Binance) | captain's call | not recorded | `secrets/lifekit.env.sops` |
| `PARKED_BINANCE_API_SECRET` | master | parked | none; pair of the key above | captain (Binance) | captain's call | not recorded | `secrets/lifekit.env.sops` |
| `LIFEKIT_EXTERNAL_HEARTBEAT_URL` | master | heartbeat-url | grafana (compose env `HEARTBEAT_URL`; external dead-man heartbeat ping, provisions/deletes the watchdog rule, `docs/runbook.md` "External heartbeat"), `scripts/deploy.sh` (reads it to log enabled/disabled). The URL itself is the credential: anyone who has it can ping (and so silence) the watchdog. | captain | on exposure; migration debt accepted (runbook: Rotation on migration) | not recorded | `secrets/lifekit.env.sops` |
| `LOGTO_DB_PASSWORD` | master | db-password | identity `postgres` (`POSTGRES_PASSWORD`, set on the first boot of an empty volume only) and `logto` (`DB_URL`), compose project `identity`; `scripts/deploy.sh` brings the project up only when it is set. A change after first boot also needs `ALTER ROLE logto PASSWORD ...` inside the database (`docs/runbook.md` "Identity provider (Logto)"). | captain (`openssl rand -hex 32`) | on exposure | not recorded | `secrets/lifekit.env.sops` |
| `GRAFANA_OIDC_CLIENT_SECRET` | master | oauth-client | grafana (`GF_AUTH_GENERIC_OAUTH_CLIENT_SECRET`), the Logto application `Grafana`. | captain (Logto, `logto-admin.py`) | on exposure | 2026-10-05 (created) | `secrets/lifekit.env.sops` |
| `EDGE_OIDC_CLIENT_SECRET` | master | oauth-client | edge `oauth2-proxy` (`OAUTH2_PROXY_CLIENT_SECRET`), the Logto application `lifekit sign-in gate`. | captain (Logto, `logto-admin.py`) | on exposure | 2026-10-05 (created) | `secrets/lifekit.env.sops` |
| `PARKED_LOGTO_SMTP_APP_PASSWORD` | master | parked | the Logto email connector (SMTP over smtp.gmail.com): `logto-admin.py set-email-connector` reads it through `LOGTO_SMTP_PASSWORD` and Logto keeps its own copy in its database (`docs/runbook.md` "Email sign-in (Gmail SMTP)"). The same app password is the sender for `scripts/people/people.py invite --send` / `--resend`, copied into the people tool's own SOPS file as `PEOPLE_SMTP_PASSWORD` (`docs/runbook.md` "Sending the invite email"). No compose service interpolates it, and the `PARKED_` prefix keeps the render from writing it to any env file. Empty until the captain sets it; an empty value makes the command refuse. | captain (Google Account > Security > App passwords) | on exposure; revoke the app password in the Google Account | not recorded | `secrets/lifekit.env.sops` |
| `EDGE_COOKIE_SECRET` | master | cookie-secret | edge `oauth2-proxy` (`OAUTH2_PROXY_COOKIE_SECRET`): encrypts and signs the sign-in gate's session cookie. | captain (`openssl rand -hex 16`) | on exposure; a change signs everyone out | 2026-10-05 (created) | `secrets/lifekit.env.sops` |
| `RELAY_EDGE_PROOF` | master | edge-proof | edge `traefik` (`X-Lifekit-Edge-Proof`, the header its dashboard router adds, `compose/edge/traefik/dynamic.yml`). Pair: lifekit-dashboard `/srv/dashboard/.env` `RELAY_EDGE_PROOF`, which its relay endpoint checks so a request that skipped the edge is refused. | captain (`openssl rand -hex 32`) | on exposure | 2026-10-07 (created) | `secrets/lifekit.env.sops` |
| `OFFBOX_BACKUP_R2_ACCESS_KEY_ID` | master | storage-key | the off-box backup host timers (`scripts/offbox-backup/`, `docs/runbook.md` "Off-box backup (R2)"), read from `env/offbox-backup.env` on each run into rclone's environment. Shared on purpose with finance-sentry's off-box backup (captain's call, 2026-10-14): pair finance-sentry `docker/.env.sops` `BACKUP_R2_ACCESS_KEY`, same bucket; this job writes only under `lifekit/`, finance-sentry only under `daily/` and `weekly/`. | captain (Cloudflare dashboard, R2 API tokens) | on exposure; a rotation changes both repos (secrets runbook, storage-key) | 2026-10-14 (copied from finance-sentry) | `secrets/lifekit.env.sops` |
| `OFFBOX_BACKUP_R2_SECRET_ACCESS_KEY` | master | storage-key | as `OFFBOX_BACKUP_R2_ACCESS_KEY_ID`; pair finance-sentry `docker/.env.sops` `BACKUP_R2_SECRET_KEY`. | captain (Cloudflare dashboard, R2 API tokens) | with `OFFBOX_BACKUP_R2_ACCESS_KEY_ID` | 2026-10-14 (copied from finance-sentry) | `secrets/lifekit.env.sops` |
| `OFFBOX_BACKUP_AGE_IDENTITY` | master | age-identity | the monthly off-box restore check, which decrypts with it; every set is also encrypted to the captain key, so losing it loses nothing. Public half `age1yahpxyfqdee0kl82d7yq892wvlynmjumrkr47evgzn62j8wznqks2gqnpl`, read from the identity at run time. | crew (`age-keygen` straight into `sops set`) | on exposure (secrets runbook, age-identity) | 2026-10-14 (created) | `secrets/lifekit.env.sops` |
| `WGER_SECRET_KEY` | master | signing-key | wger `web` (`SECRET_KEY`, Django's signing key), compose project `wger`; `scripts/deploy-project.sh` brings the project up only when it and `WGER_DB_PASSWORD` are set. Machine-generated, shared with no outside party. | crew (`openssl rand -hex 32`) | on exposure; a change signs every wger session out | 2026-11-23 (created) | `secrets/lifekit.env.sops` |
| `WGER_DB_PASSWORD` | master | db-password | wger `db` (`POSTGRES_PASSWORD`, set on the first boot of an empty volume only) and `web` (`DJANGO_DB_PASSWORD`), compose project `wger`. Machine-generated, shared with no outside party. A change after first boot also needs `ALTER ROLE ... PASSWORD ...` inside the database. | crew (`openssl rand -hex 32`) | on exposure | 2026-11-23 (created) | `secrets/lifekit.env.sops` |
| `WGER_JWT_PRIVATE_KEY` | master | signing-key | wger `web` (`JWT_PRIVATE_KEY`), compose project `wger`: the RS256 private key (a single-line base64url JWK) that signs the mobile app's token login (allauth headless JWT). `scripts/check-wger-compose.py` fails the deploy while it or its public half is empty. Machine-generated as a pair with `manage.py generate-jwt-keys`, shared with no outside party. | crew (`generate-jwt-keys`, runbook "Workout manager (wger)") | on exposure; rotate with `WGER_JWT_PUBLIC_KEY`, a change signs the app out | 2026-11-23 (created) | `secrets/lifekit.env.sops` |
| `WGER_JWT_PUBLIC_KEY` | master | signing-key | wger `web` (`JWT_PUBLIC_KEY`), compose project `wger`: the public half of the pair above, which verifies the app's tokens. Same generation, owner and rotation: always replaced together with the private key. | crew (same command) | with `WGER_JWT_PRIVATE_KEY` | 2026-11-23 (created) | `secrets/lifekit.env.sops` |
| `WGER_POWERSYNC_STORAGE_PASSWORD` | master | db-password | wger `web` and `powersync` (`PS_STORAGE_PG_URI`), compose project `wger`: the password of the `powersync_storage` Postgres role that holds the PowerSync service's sync-bucket storage in wger's database. `web` creates the role and sets this password on every start (wger's `setup-powersync-storage`), so a change needs only a redeploy. `scripts/check-wger-compose.py` fails the deploy while it is empty. Machine-generated, shared with no outside party. | crew (`openssl rand -hex 32`) | on exposure | 2026-11-25 (created) | `secrets/lifekit.env.sops` |
| `GITHUB_APP_PRIVATE_KEY` | master | api-key | the box-side GitHub App minting step only: `scripts/github-app/install-github-app-mint.sh` decrypts it with the operator's age key and installs it root-only (0600) at `/srv/lifekit-secrets/github-app/app-key.pem`; `lifekit-github-app-mint.service` signs with it every 15 minutes to write one downscoped installation-token file per consumer. `render-stack-env.sh` drops it, so it never reaches an env file or a container. The OpenClaw gateway's only GitHub credential is the minted `gateway` token (read-only, `lifekit-stack`), bind-mounted read-only; no personal `gh` login is mounted into it. Not the release App key (`RELEASE_APP_PRIVATE_KEY`). Base64 of the PEM on one line (issue 934). | captain (org owner of lifekit-hq, the App's owner) | on exposure or at a human departure: generate a new key in the App's settings, set it, re-run the installer, delete the old key in GitHub (runbook "GitHub App tokens", rotate and revoke) | 2026-12-16 | `secrets/lifekit.env.sops` |

### Outside the two files, or not set yet

Secrets a consumer in this repo reads that neither file holds: some live in
an operator's own SOPS file or in a key directory on the box, the rest have
a slot in the master file and no value yet, so the render leaves their
compose `${NAME}` empty. Holder is who holds the value and reads it. When a
name lands in one of the two files, its row moves to that file's table above
(the test fails until it does).

| Name | Kind | Holder | Path | Rotation |
| --- | --- | --- | --- | --- |
| `PEOPLE_SERVE_SECRET` | api-token | not set: people-serve (compose profile `people`, off) and the lifekit-dashboard, which sends it as `X-People-Secret` (`docs/runbook.md` "People serve"). | slot in `secrets/lifekit.env.sops`, rendered into the platform's env file (`env/compose.env`) people-serve reads; the dashboard's own env | on exposure; both copies change together |
| `PEOPLE_SMTP_PASSWORD` | app-password | the people tool (`scripts/people/mailer.py`, `people.py invite --send`), read through `sops exec-env` from the people tool's SOPS file; people-serve too once it is on. The same app password as `PARKED_LOGTO_SMTP_APP_PASSWORD`. | `<people>.sops` (operator's; see "Not in these files") | with `PARKED_LOGTO_SMTP_APP_PASSWORD` (secrets runbook, parked) |
| `LOGTO_M2M_APP_ID` | oauth-client | the operator's Logto Management API client: `scripts/identity/logto-admin.py`, `fleet-agent.sh` and `people.py` read it from the environment through `sops exec-env`; people-serve reads `${LOGTO_M2M_APP_ID}` from the platform's env file, where it is not set while the service is off. | Infinitary Secrets, and its copy `~/.config/firstmate/logto-m2m.env.sops` on the admin account (see "Not in these files"), or `<people>.sops` for the people tool | on exposure: delete the M2M app in Logto (every token stops) and create a new one (`scripts/identity/logto-m2m-bootstrap.sh apply`, `docs/runbook.md` "Logto admin through the Management API") |
| `LOGTO_M2M_APP_SECRET` | oauth-client | as `LOGTO_M2M_APP_ID`, its pair. | as `LOGTO_M2M_APP_ID` | with `LOGTO_M2M_APP_ID` |
| `TAILSCALE_OAUTH_CLIENT_ID` | oauth-client | the people tool (`scripts/people/tailnet.py`: `sync`, `status`, `revoke`, the policy half of `invite`), read through `sops exec-env` from the people tool's SOPS file; people-serve too once it is on. Scopes `policy_file`, `users:read`, `devices:core:read`. | `<people>.sops` | on exposure: generate a new OAuth client in the Tailscale admin console (Settings > OAuth clients) and delete the old one; it does not expire (`docs/runbook.md` "People: the tailnet half") |
| `TAILSCALE_OAUTH_CLIENT_SECRET` | oauth-client | as `TAILSCALE_OAUTH_CLIENT_ID`, its pair. | `<people>.sops` | with `TAILSCALE_OAUTH_CLIENT_ID` |
| `TAILSCALE_USER_TOKEN` | api-token | the people tool, to create a tailnet invite (an OAuth client cannot). Optional and short-lived: it carries its user's full power, so it is in place only for an invite. | `<people>.sops` | expires by design (the shortest expiry that covers the invite); `people.py status --notify` warns 14 days ahead; remove it when no invite is pending |
| `TELEGRAM_BOT_TOKEN` | telegram-bot | none: the retired name of `KIT_BOT_TOKEN` (the one-time split of the legacy env renamed it into the gateway file). grafana and notify-relay still fall back to `${TELEGRAM_BOT_TOKEN:-}` when `DEVCLAW_BOT_TOKEN` is empty; the master file holds no such key, so it renders empty. | none | none: never set it; the Kit bot token lives in the gateway file only |
| `LEARN_MCP_ERRORS_DSN` | master | api-token | learn-mcp (its error reporter, `compose/errors-report/`, rendered into `learn-mcp.env`): the DSN of the Bugsink project `learn-mcp`. A DSN's key only authorizes sending events to its project. Empty turns the reporter off. | crew (`scripts/errors/add-project.sh learn-mcp` run through a `bring`, then the publish run) | on exposure: recreate the Bugsink project and run `scripts/errors/add-project.sh learn-mcp` again | 2026-12-29 | `secrets/lifekit.env.sops` |
| `MEMORY_MCP_ERRORS_DSN` | master | api-token | memory-mcp (its error reporter, `compose/errors-report/`, rendered into `memory-mcp.env`): the DSN of the Bugsink project `memory-mcp`. A DSN's key only authorizes sending events to its project. Empty turns the reporter off. | crew (`scripts/errors/add-project.sh memory-mcp` run through a `bring`, then the publish run) | on exposure: recreate the Bugsink project and run `scripts/errors/add-project.sh memory-mcp` again | 2026-12-29 | `secrets/lifekit.env.sops` |
| `CONTAINER_EXPORTER_ERRORS_DSN` | master | api-token | compose (container-exporter, `compose/errors-report/`, rendered into `compose.env`): the DSN of the Bugsink project `container-exporter`. A DSN's key only authorizes sending events to its project. Empty turns the reporter off. | crew (`scripts/errors/add-project.sh container-exporter` run through a `bring`, then the publish run) | on exposure: recreate the Bugsink project and run `scripts/errors/add-project.sh container-exporter` again | 2026-12-29 | `secrets/lifekit.env.sops` |
| `NOTIFY_RELAY_ERRORS_DSN` | master | api-token | compose (notify-relay, `compose/notify-relay/report.js`, rendered into `compose.env`): the DSN of the Bugsink project `notify-relay`. A DSN's key only authorizes sending events to its project. Empty turns the reporter off. | crew (`scripts/errors/add-project.sh notify-relay` run through a `bring`, then the publish run) | on exposure: recreate the Bugsink project and run `scripts/errors/add-project.sh notify-relay` again | 2026-12-29 | `secrets/lifekit.env.sops` |
| `learnharness-sync` key | ssh-key | lifekit, for `learnharness-sync.service`'s read-only pull from the PC; the PC's `authorized_keys` line pins it to `rrsync -ro` from the tailnet or loopback (Windows' Tailscale serve forward into WSL). | `/srv/lifekit-secrets/learnharness-sync/id_ed25519` (dir 0700, with a pinned `known_hosts`) | per box, re-mintable: delete the key and the PC's line, re-run `scripts/learnharness-sync/install-learnharness-sync.sh` (it mints a key only when none exists) |
| `devclaw-relay` key | ssh-key | devclaw, once it files through Kit's relay: mounted where devclaw runs, authorized with `command="/usr/local/libexec/kit-relay devclaw"` and `from="172.16.0.0/12"`. Minted only then. | `/srv/lifekit-secrets/devclaw-relay/` (the `errors-relay` key's steps with this directory, `scripts/errors-relay/install-errors-relay.sh`) | per box, re-mintable: delete its `authorized_keys` line and the key, re-run those steps |
| `openclaw-sso-rollback.json` | config-snapshot | `scripts/openclaw-sso.sh`: the cutover saves the pre-cutover `gateway.auth`, `gateway.trustedProxies`, `gateway.controlUi.allowedOrigins` and Serve's `:18789` target there, and `rollback` restores and deletes it. Kept as a secret because it holds the old `gateway.auth`. | `/srv/lifekit-secrets/openclaw-sso-rollback.json` (0600, beside the env file; `OPENCLAW_SSO_ROLLBACK_FILE` overrides) | none of its own: one per cutover, gone after a rollback (`docs/runbook.md` "OpenClaw behind the sign-in gate") |

## Inventory: settings carried in the master file

Not secrets, but personal or box-specific (`docs/PRIVATE.md`), so they ride
in the same encrypted file and the same rendered env rather than in git.
`.env.example` documents each one. The test only checks that a name in the
file appears in one of the two inventory tables.

| Name | Boundary | Class | What |
| --- | --- | --- | --- |
| `OPENCLAW_CONFIG_DIR` | master | setting | host path of the OpenClaw state dir |
| `OPENCLAW_WORKSPACE_DIR` | master | setting | host path of the workspace |
| `OPENCLAW_AUTH_PROFILE_SECRET_DIR` | master | setting | host path of the auth-profile key dir |
| `LIFEKIT_LIFE_DIR` | master | setting | host path of the vault |
| `LIFEKIT_STATE_DIR_HOST` | master | setting | host path of runtime state |
| `LIFEKIT_SECRETS_DIR` | master | setting | host path of the secrets dir (default `/srv/lifekit-secrets`) |
| `LIFEKIT_CLAUDE_HOME` | master | setting | host path of the gateway's Claude Code home (`~/.claude`); it holds no login since 2026-12-20, the token comes from the wrapper |
| `LIFEKIT_CLAUDE_JSON` | master | setting | host path of `.claude.json` |
| `LIFEKIT_GITCONFIG` | master | setting | host path of the gitconfig |
| `OPENCLAW_GATEWAY_PORT` | master | setting | loopback port |
| `OPENCLAW_GATEWAY_BIND` | master | setting | bind mode |
| `OPENCLAW_ALLOW_INSECURE_PRIVATE_WS` | master | setting | CLI/gateway plaintext-WS switch |
| `OPENCLAW_TZ` | master | setting | timezone |
| `OPENCLAW_FINANCE_CHAT` | master | setting | Telegram chat id the finance agent delivers to (personal id) |
| `LIFEKIT_TELEGRAM_CHAT` | master | setting | orchestrator/alert chat id (personal id) |
| `DEVCLAW_CHAT` | master | setting | devclaw alert chat id (personal id) |
| `TELEGRAM_OWNER_USER_ID` | master | setting | the owner's Telegram user id (personal id) |
| `USER_GOOGLE_EMAIL` | master | setting | the Google account of the workspace MCP (personal) |
| `FLEET_GOOGLE_EMAIL` | master | setting | the fleet's Google account, the second workspace MCP connector's identity (non-secret, but a real address) |
| `WORKSPACE_MCP_TOOLS` | master | setting | google-workspace-mcp tool list; no longer read (the tool surface is compose literals), safe to delete |
| `GRAFANA_ADMIN_USER` | master | setting | Grafana admin login name |
| `GRAFANA_ROOT_URL` | master | setting | Grafana public root URL (tailnet name) |
| `IDENTITY_ENDPOINT` | master | setting | Logto's public URL, the issuer base (tailnet name); optional, deploy derives it |
| `IDENTITY_ADMIN_ENDPOINT` | master | setting | Logto admin console URL (tailnet name); optional, deploy derives it |
| `GRAFANA_OIDC_ENABLED` | master | setting | `true` turns on Grafana's sign-in through Logto; unset is off |
| `GRAFANA_OIDC_ONLY` | master | setting | `true` hides Grafana's password form (needs the three around it); unset is off |
| `GRAFANA_OIDC_CLIENT_ID` | master | setting | client id of the Logto application for Grafana |
| `EDGE_OIDC_CLIENT_ID` | master | setting | client id of the Logto application for the tailnet sign-in gate (edge `oauth2-proxy`); `scripts/deploy.sh` brings compose project `edge` up only when all three `EDGE_*` are set |
| `OFFBOX_BACKUP_R2_ENDPOINT` | master | setting | off-box backup: the R2 account's S3 endpoint (`https://<account id>.r2.cloudflarestorage.com`; carries the account id); the same as finance-sentry `BACKUP_R2_ENDPOINT` |
| `OFFBOX_BACKUP_R2_BUCKET` | master | setting | off-box backup: the R2 bucket its sets go to, under `lifekit/`; finance-sentry's bucket, shared (`BACKUP_R2_BUCKET` there) |
| `GRAFANA_PORT` | master | setting | loopback port |
| `PROMETHEUS_PORT` | master | setting | loopback port |
| `LOKI_PORT` | master | setting | loopback port |
| `LIFEKIT_GRAFANA_VOLUME` | master | setting | external volume name |
| `LIFEKIT_PROMETHEUS_VOLUME` | master | setting | external volume name |
| `LIFEKIT_LOKI_VOLUME` | master | setting | external volume name |
| `LIFEKIT_TEMPO_VOLUME` | master | setting | volume name |
| `LIFEKIT_OTEL_FILELOG_VOLUME` | master | setting | volume name |
| `DOCKER_GID` | master | setting | docker socket group id |
| `LIFEKIT_DASHBOARD_PORT` | master | setting | dashboard loopback port |
| `LIFEKIT_DASHBOARD_DIR` | master | setting | dashboard checkout path |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | master | setting | optional OTLP endpoint |
| `OTEL_SERVICE_NAME` | master | setting | optional OTLP service name |
| `OPENCLAW_IMAGE` | master | setting | no consumer found in this repo (live env only) |
| `LIFEKIT_WAKE_INTERVAL_SECONDS` | master | setting | no consumer found in this repo (live env only) |
| `LIFEKIT_LOG_LEVEL` | master | setting | no consumer found in this repo (live env only) |
| `NODE_OPTIONS` | master | setting | no consumer found in this repo (live env only) |
| `LIFEKIT_DOCKER_GID` | master | setting | no consumer found in this repo (live env only) |
| `LIFEKIT_DEVCLAW_WORKSPACES` | master | setting | no consumer found in this repo (live env only) |
| `DEVCLAW_GOAL_GRILL` | master | setting | no consumer found in this repo (live env only) |
| `DEVCLAW_RELAY_POLL` | master | setting | no consumer found in this repo (live env only) |
| `DEVCLAW_GOAL_AUTOMERGE` | master | setting | no consumer found in this repo (live env only) |
| `DEVCLAW_NOTIFY_ALTITUDE` | master | setting | no consumer found in this repo (live env only) |
| `DEVCLAW_SELF_ISSUE_MIN_CYCLES` | master | setting | no consumer found in this repo (live env only) |

## Not in these files, and why

| Credential | Why not | Recovery |
| --- | --- | --- |
| The age private keys | they are the roots and are in neither file; the captain key is on the admin account and in KeePassXC, the gateway key is minted per box (`scripts/secrets/init-gateway-key.sh`) and whether it has a KeePassXC copy is not verified (`docs/secrets-runbook.md` "Accepted debt" names the check), the crew key is kept in Infinitary Secrets and has no other copy | KeePassXC; a lost crew key is re-minted and re-keyed with the captain key |
| The `firstmate-ops` Logto Management API client (`~/.config/firstmate/logto-m2m.env.sops` on the admin account) | operator tooling, not a stack consumer: the values are kept in Infinitary Secrets, and the file is the SOPS copy its scripts read, encrypted to crew + captain and kept out of every git repo. Logto already stores each app secret in its own database (and the nightly identity dump), so the file adds no reader | delete the M2M app in Logto (every token stops), create a new one |
| The fleet's Logto client (`~/.config/firstmate/fleet-agent.env.sops` on the admin account) | machine-only, like the row above: kept in Infinitary Secrets, with a SOPS dotenv copy encrypted to the same recipients, kept out of every git repo. Its one consumer is the fleet on this host; the apps it calls validate the token and hold no secret. Logto keeps the app secret in its own database, so the file adds no reader | `scripts/identity/fleet-agent.sh rotate` (the old secret stops at once), or `revoke --delete` then `issue` (`docs/runbook.md` "Fleet identity (fleet-agent)") |
| The people tool's SOPS file (`<people>.sops`, the operator's; the repo names no path) | operator tooling, not a stack consumer: a SOPS dotenv that `sops exec-env` hands to `scripts/people/people.py`, kept out of every git repo; on lifekit-vps its Tailscale client is also kept in Infinitary Secrets. It holds the `LOGTO_M2M_*`, `TAILSCALE_*` and `PEOPLE_SMTP_*` rows of "Outside the two files" above | each value per its row above; the file itself is re-created from those sources |
| The Codex OAuth profile, the two Google Workspace MCP refresh tokens (Kit's, in `/srv/google-workspace-mcp/credentials`, and the fleet's, in `/srv/google-workspace-mcp-fleet/credentials`) | OAuth refresh material rotates on use; OpenClaw excludes OAuth profiles from SecretRefs | interactive login; `scripts/google-mcp-bootstrap.sh` (`fleet` for the fleet's) |
| Document door Drive uploader config (`/srv/lifekit-secrets/doc-door-drive/rclone.conf`) | OAuth refresh material that rclone rotates on use, written by the operator's one-time consent and never by a deploy; the consent holds the `drive.file` scope only, so the token reaches just the files that client created | redo the consent (`docs/runbook.md` "Report copies in Drive (rclone)") |
| Tailscale node state and auth keys | node identity is per machine; a stored auth key is a standing join credential. Key expiry for `lifekit-vps` is disabled in the admin console instead. | single-use key at rebuild |
| GitHub Actions runner registrations | re-mintable, per registration | fresh registration token |
| OpenClaw internal material (`config-journal-fingerprint.key`, device and pairing records, session SQLite) | runtime-minted state | the nightly off-box backup (`docs/runbook.md` "Off-box backup (R2)") |
| ghcr job logins | job-scoped, must not persist (`scripts/deploy.sh` uses a private empty docker config) | none needed |
| SSH host keys | regenerating is acceptable | update `known_hosts` |
| Kit relay SSH key (`/srv/lifekit-secrets/kit-relay`) | per box, re-mintable; the forced command and `from=` limit it to the relay's verbs (Infinitary Inbox notes and receipts) | re-run the key steps in `docs/runbook.md`, "Kit's relay to Infinitary" |
| Dashboard relay SSH key (`/srv/lifekit-secrets/dashboard-relay`) | per box, re-mintable; same forced command as Kit's key, run as sender `dashboard` (`dash-` ids, own rate bucket); `from=` limits it to the box | re-run the dashboard-sender steps in `docs/runbook.md`, "Kit's relay to Infinitary" |
| Error door relay SSH key (`/srv/lifekit-secrets/errors-relay`) | per box, re-mintable; same forced command as Kit's key, run as sender `errors` (`err-` ids, own rate bucket); `from=` limits it to the box | delete its `authorized_keys` line and the key, re-run `scripts/errors-relay/install-errors-relay.sh` (`docs/runbook.md`, "Error tracker and its door") |
| Gateway relay SSH key (`/srv/lifekit-secrets/oc-relay`) | per box, re-mintable; same forced command as Kit's key, run as sender `openclaw` (`oc-` ids, own rate bucket); `from=` limits it to the box | the installer keeps an existing key, so delete the old key's `authorized_keys` line and `id_ed25519*` in that directory, then re-run `scripts/oc-relay/install-oc-relay.sh` (`docs/runbook.md`, "openclaw sender") |
| The Anthropic Console key (`ANTHROPIC_API_KEY`) | removed from the gateway file with every agent's `anthropic:api-key` profile: it answered 401 from 2026-11-14 and the agents run on the subscription runtime (`docs/runbook.md` "OpenClaw auth mode") | a new key from the Anthropic Console, "Replacing a value" (`--publish gateway --add`) and its inventory row back, then `auth-mode.sh api` |
| The release GitHub App private key (`RELEASE_APP_PRIVATE_KEY`) | lives in GitHub, re-mintable | app settings |
| finance-sentry's values | their one home is finance-sentry's `docker/.env.sops`, same operator keys (captain and firstmate), governed by that repo's own `.sops.yaml` | that repo; a new value is written by this repo's `set-secret.sh --publish --repo` ([runbook, "Replacing a value"](./secrets-runbook.md#replacing-a-value)) |
| devclaw's delivery secrets (`CLAUDE_CODE_OAUTH_TOKEN`, `GH_TOKEN`, `NODE_AUTH_TOKEN`) | GitHub Actions secrets of the devclaw repo; its deploy writes them | `gh secret set` in that repo |
| lifekit-dashboard's env (`/srv/dashboard/.env`) | that repo's deploy owns it; it carries a pair of `OPENCLAW_GATEWAY_TOKEN` and of `RELAY_EDGE_PROOF` | that repo |
| XUI (`/etc/xui/.env`) | not lifekit; ruled out 2026-09-16. xui stopped on lifekit-vps 2026-12-24; its env file was removed from the host on 2026-12-25, and an owner-only copy is kept in the backup folder | its own backup |
| The admin account's own tool logins (`gh`; its Claude Code login is retired and no longer read) | personal operator tooling | re-login |

## Boundary rule, for the next secret

A new secret is kept in Infinitary Secrets first and added to its file by a
publish run with `--add` (runbook, "Replacing a value"). Which file:

1. Does exactly one consumer use it, is that consumer the OpenClaw gateway,
   and does OpenClaw take it as a SecretRef (`docs/reference/secretref-credential-surface`
   in the image)? Then **gateway**, with a `botToken`-style ref in
   `platform.patch.json` and a row above.
2. Otherwise **master**: the consumer reads it from its compose project's
   rendered env file through compose, a row above, and
   `scripts/secrets/env-files.txt` routes the key to that project's file (CI
   fails until it does). A host unit that is not a compose service gets its
   own env file there too and reads it itself: only
   the named keys, at run time, held in memory (never `EnvironmentFile=` for
   the whole file, never a copy on disk, never in a log or a URL it prints),
   and its row names it as a consumer.
   The exception is a root host unit whose key must stay out of the
   group-readable env files: the render drops the name, the unit's installer
   decrypts it with an operator key into a root-only file (0600) under
   `/srv/lifekit-secrets/`, a rotation re-runs that installer, and its row says
   so (the GitHub App minting step, `GITHUB_APP_PRIVATE_KEY`).
3. No consumer? `PARKED_` prefix, master, a row above, and a date by which it
   gets a consumer or is deleted.

Never a third file, never a value in `openclaw.json`, never a value in a PR.
