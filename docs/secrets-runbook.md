# Secrets runbook: rotate, purge, rebuild

Companion to [`docs/secrets.md`](./secrets.md) (the inventory and the
boundary rule). Infinitary Secrets on lifekit-vps holds the master values; the
two SOPS files are the copy compose and the gateway read. Nothing is
applied by hand to the running gateway: a merge deploys, the deploy resolves
the gateway refs in a dry run before writing, and reloads them after.

Tools: `infinitary-secrets-axi` (in a crew task on lifekit-vps), `sops` (pinned
by `compose/openclaw-gateway/install-sops.sh`; the admin account also has its
own), `age-keygen` for minting keys, `git`.

## Replacing a value

The same five steps for every value in either file, a renewal included. The
owner does step 2 and presses one approval in step 3; the crew does the
rest. `infinitary-secrets-axi list` gives each `<reference>`; the crew key is
the reference of the secret that holds the age key.

1. **Ask.** `infinitary-secrets-axi ask --replace <reference> --reason '<why>'
   --id <id>` raises Infinitary's own card with one masked field. Add `--how`
   when the owner has to create the new value somewhere first. A value the
   crew can generate needs no typing: `infinitary-secrets-axi bring` with
   `"source":{"run":["/usr/bin/openssl","rand","-hex","32"]}`, `"reads":"value"`,
   `"trim":"newline"` and `"replace":"<reference>"`.
2. **The owner types the new value** on that card, once.
3. **Publish.** From the root of a clean checkout on a new branch:

   ```bash
   infinitary-secrets-axi inject \
     --env '{"SOPS_AGE_KEY":"<crew key>","CLAUDE_OAUTH_TOKEN":"<reference>"}' \
     --reason 'Write the new Claude token into the gateway file' --id <id> \
     -- bash scripts/set-secret.sh --publish gateway CLAUDE_OAUTH_TOKEN
   infinitary-secrets-axi status <id>      # after the owner's press
   ```

   Name several `NAME`s to write them in one run (the two `WGER_JWT_*` keys
   always go together). `--add` also appends a name the file does not hold yet,
   for a new secret. A run cannot receive a name that steers an interpreter,
   such as `NODE_OPTIONS`: inject its value under another variable and let the
   run rename it, for `--publish` and `--check` alike:
   `-- bash -c 'NODE_OPTIONS="$NODE_OPTIONS_VALUE" exec bash scripts/set-secret.sh --publish master NODE_OPTIONS'`.

   finance-sentry's `docker/.env.sops` goes through this same script: in place
   of `master` or `gateway`, `--repo <checkout>` names a finance-sentry checkout,
   for `--publish` and `--check` alike. The run still starts from the root of a
   stack checkout; the file is encrypted under the other checkout's own
   `.sops.yaml`, so its recipients stay its own. An approved run passes a folder
   argument as it is, so the file is written in place:
   `-- bash scripts/set-secret.sh --publish --repo <finance-sentry checkout> JWT_SECRET`.
   Steps 4 and 5 then happen in finance-sentry (its `docs/secrets.md`).
4. **Ship.** Update the inventory row ("Last rotated"), or add one for a name
   new to the file (`test_secrets.py` fails until every name has its row). A
   name new to the master file also gets its line in
   `scripts/secrets/env-files.txt`, naming the env file of each project that
   reads it, or `-` for none (`test_env_files.py` fails until the lines match
   the readers). Run
   `.venv/bin/python -m pytest -q scripts/tests/test_secrets.py scripts/tests/test_env_files.py`,
   commit the encrypted file, the row and the line, open the pull request.
5. **Merge it** once CI is green.

After the merge, a gateway value needs nothing more: the deploy runs
`openclaw secrets reload`. A master value is rendered and redeployed (move 2
and 3 below), then whatever its row in "Rotation, one sequence per class" adds.

An approved run shows the crew only its exit status. `set-secret.sh --publish`
and `--check` answer with these:

| Exit | Meaning |
| --- | --- |
| 0 | written (`--check`: every named value equals the file) |
| 2 | usage |
| 10 | no `SOPS_AGE_KEY` in the run |
| 11 | a named value is unset or empty |
| 12 | a value has a line break |
| 13 | a name is not in the file (a new secret: `--add`) |
| 14 | the key in `SOPS_AGE_KEY` does not open the file |
| 15 | the re-encrypted file failed its read-back; nothing was written |
| 16 | the working folder is not the root of a checkout, or `--repo` names a folder without `docker/.env.sops` and `.sops.yaml` |
| 17 | `sops` is not installed |
| 18 | `--names-to` path already exists; name a fresh one (an existing file is handed to the run read-only) |
| 20 | `--check`: a value differs (`--names-to <path>` writes which names) |

**Are the store and a file in step?** `--check` compares without writing:

```bash
infinitary-secrets-axi inject \
  --env '{"SOPS_AGE_KEY":"<crew key>","KIT_BOT_TOKEN":"<reference>"}' \
  --reason 'Compare the stored bot token with the gateway file' --id <id> \
  -- bash scripts/set-secret.sh --check gateway --names-to /tmp/differs-$(date +%s) KIT_BOT_TOKEN
```

## The four moves

The table of classes below names these. Where it says `edit.sh master` or
`edit.sh gateway`, the crew runs "Replacing a value" instead; `edit.sh`,
`set-secret.sh` without a flag and `sudo bash scripts/secrets/render-stack-env.sh`
remain for someone holding a key file.

```bash
# 1. change a value: "Replacing a value" above. With a key file instead
#    (the captain, or a rebuild):
scripts/secrets/edit.sh master        # or: gateway
scripts/set-secret.sh gateway ANTHROPIC_API_KEY    # one value: hidden prompt, tests, branch, PR

# 2. render the master file, after the merge is on the box's checkout.
#    Crew, from /srv/lifekit-stack, one approved run (only the install step
#    uses sudo, and it never sees the key):
infinitary-secrets-axi inject --env '{"SOPS_AGE_KEY":"<crew key>"}' \
  --reason 'Render the merged master file' --id <id> \
  -- bash scripts/secrets/render-stack-env.sh
#    With a key file:
sudo bash scripts/secrets/render-stack-env.sh      # -> /srv/lifekit-secrets/env/<project>.env

# 3. redeploy (recreates the services whose env changed; OpenClaw reloads gateway refs)
gh workflow run ci.yml --ref main                  # deploys the platform, OpenClaw and all four projects; on the box:
                                                   # bash scripts/deploy.sh, scripts/deploy-openclaw.sh, then scripts/deploy-project.sh <project> for each

# 4. re-key a file after a recipient change in .sops.yaml (an operator key
#    that is already a recipient: SOPS_AGE_KEY in an approved run, or
#    SOPS_AGE_KEY_FILE). sops 3.9.1's updatekeys ignores
#    --input-type and parses a .sops name as JSON, so re-key a .env-named
#    copy under a temporary config carrying the rule's exact recipients
#    (comma-separated, copied from .sops.yaml), then copy it back
f=secrets/lifekit-gateway.env.sops                 # or secrets/lifekit.env.sops
tmp=$(mktemp -d) && cp "$f" "$tmp/file.env"
printf 'creation_rules:\n  - path_regex: \\.env$\n    age: %s\n' '<recipients>' >"$tmp/sops.yaml"
sops --config "$tmp/sops.yaml" updatekeys -y "$tmp/file.env"
cp "$tmp/file.env" "$f" && rm -r "$tmp"
.venv/bin/python -m pytest -q scripts/tests/test_secrets.py   # recipients match .sops.yaml
```

With `SOPS_AGE_KEY` set, `set-secret.sh --publish`, `--check` and the render
use that key and no key file. Without it, a move uses `SOPS_AGE_KEY_FILE`, or
the captain's `~/.config/sops/age/keys.txt` when that is unset.

## Rotation, one sequence per class

| Class | Names | Sequence |
| --- | --- | --- |
| **telegram-bot, gateway file** | `KIT_BOT_TOKEN`, `CAREER_BOT_TOKEN`, `FINANCE_BOT_TOKEN`, `LEARNING_BOT_TOKEN`, `SOCIAL_BOT_TOKEN` | BotFather `/revoke` for the bot, paste the new token with `edit.sh gateway`, merge. The deploy pulls the file and runs `openclaw secrets reload`; no recreate. Verify: `openclaw channels status`. |
| **telegram-bot, master file** | `DEVCLAW_BOT_TOKEN` | BotFather `/revoke`, `edit.sh master`, merge, render, redeploy (recreates grafana, notify-relay). Verify: a Grafana test notification. |
| **telegram-bot, reminder bot** | `REMINDER_BOT_TOKEN` | BotFather `/revoke`, then "Replacing a value" for `REMINDER_BOT_TOKEN` in the master file, merge, render, redeploy (recreates `reminder-bot-reminder-bot-1`, the env is read at start). Verify: its log shows polling (`docker logs --tail 20 reminder-bot-reminder-bot-1`) and `/status` answers in the bot's chat. |
| **api-token** | `OPENCLAW_GATEWAY_TOKEN` | `openssl rand -hex 32` into `edit.sh master`, merge, render, redeploy (recreates the edge `traefik`, which matches it as the service clients' bearer). Then the pairs: finance-sentry `docker/secrets-edit.sh` (`OPENCLAW_GATEWAY_TOKEN`) and its deploy; lifekit-dashboard `/srv/dashboard/.env` and its deploy. Verify: the prometheus `openclaw` target is up, the dashboard loads. |
| **api-token** | `OPENCLAW_HOOK_TOKEN`, `OPENCLAW_HOOK_PATH` | `edit.sh master` (token: `openssl rand -hex 32`; path: `/hooks-$(openssl rand -hex 8)`), merge, render, redeploy. Then finance-sentry's copy and its deploy. Never remove the token while hooks are enabled (the gateway refuses to start). |
| **mcp-bearer** | `FINANCE_SENTRY_MCP_TOKEN` | not a generated string: mint a finance-sentry service token (HS256 JWT, `aud` mcp, `scope` mcp.service, the jti as the one `auth.McpServiceTokens` row, label `openclaw-ledger`, 365 days) signed with the MCP container's `Jwt__Secret`, the claims of finance-sentry's `IssueMcpServiceTokenCommand`. Choose the jti first (it is not a secret), then mint with a `bring` whose source runs the signing and prints only the token (`"reads":"value"`, `"trim":"newline"`, `"replace"` its reference), so no shell ever holds it. Then "Replacing a value" for `FINANCE_SENTRY_MCP_TOKEN` in the master file, merge, render (move 2), redeploy; then set `RevokedAt` on the old jti in finance-sentry's database. Verify: the gateway's live jti is the new one, a finance-agent turn calls an MCP tool, and the old token gets 401. |
| **oauth-client** | `GOOGLE_OAUTH_CLIENT_ID`, `GOOGLE_OAUTH_CLIENT_SECRET` | rotate the secret in the Google Cloud console, `edit.sh master`, merge, render, redeploy (recreates google-workspace-mcp). A new client id also needs a new refresh token: `scripts/google-mcp-bootstrap.sh`. |
| **oauth-client** | `FLEET_GOOGLE_OAUTH_CLIENT_ID`, `FLEET_GOOGLE_OAUTH_CLIENT_SECRET` | the fleet account's own Cloud project (not Kit's): rotate the secret in its console, `edit.sh master`, merge, render, redeploy (recreates google-workspace-mcp-fleet). A new client id also needs a new refresh token: `scripts/google-mcp-bootstrap.sh fleet`, then the sign-in (`docs/google-mcp-setup.md`, "The fleet connector"). Revoking the fleet identity outright: `docs/google-mcp-setup.md`, "Revoking either connector". |
| **oauth-client** | `EDGE_OIDC_CLIENT_ID`, `EDGE_OIDC_CLIENT_SECRET` | Logto admin console, Applications, the sign-in gate's application, rotate the secret; `edit.sh master`, merge, render, redeploy (recreates `oauth2-proxy`). Sessions survive: the cookie does not depend on the client secret. Verify: sign out and in again (`docs/runbook.md` "Tailnet sign-in gate"). |
| **parked** | `PARKED_LOGTO_SMTP_APP_PASSWORD` | create a new app password in the Google Account, then revoke the old one; `edit.sh master`, merge, then re-apply it to Logto (`docs/runbook.md` "Email sign-in (Gmail SMTP)", `set-email-connector` updates the connector in place; no render or redeploy needed, nothing interpolates it); also update `PEOPLE_SMTP_PASSWORD` in the people tool's SOPS file (`docs/runbook.md` "Sending the invite email"). Verify: `send-test-email`. |
| **cookie-secret** | `EDGE_COOKIE_SECRET` | `openssl rand -hex 16` into `edit.sh master`, merge, render, redeploy (recreates `oauth2-proxy`). Every gate session ends; the next visit signs in again. |
| **edge-proof** | `RELAY_EDGE_PROOF` | `openssl rand -hex 32` into `edit.sh master`, merge, render, redeploy (recreates the edge `traefik`, which reads it at start); then the same value as `RELAY_EDGE_PROOF` in the dashboard's `/srv/dashboard/.env` and a dashboard redeploy. Until both hold the same value the dashboard's relay endpoint refuses every note (a 503 while the dashboard has none, a 403 on a mismatch). Verify: the deploy's "sign-in gate (host facts)" block shows the proof set, and a note from the signed-in dashboard still lands. |
| **storage-key** | `OFFBOX_BACKUP_R2_ACCESS_KEY_ID`, `OFFBOX_BACKUP_R2_SECRET_ACCESS_KEY` | the same R2 token as finance-sentry's `BACKUP_R2_ACCESS_KEY`/`BACKUP_R2_SECRET_KEY` (shared bucket, `lifekit/` prefix; `docs/runbook.md` "Off-box backup (R2)"), so a rotation is one change in both repos. Cloudflare dashboard, R2, Manage API tokens: a new token with the same scope ("Object Read & Write" on that bucket); the new values into finance-sentry `docker/.env.sops` and here, copied sops-to-sops (`sops decrypt --extract '["BACKUP_R2_ACCESS_KEY"]' <finance-sentry>/docker/.env.sops` piped through `json.dumps` into `sops set ... '["OFFBOX_BACKUP_R2_ACCESS_KEY_ID"]'`, likewise the secret), merge both, render, then delete the old token. No redeploy here: the host timer reads its env file (`env/offbox-backup.env`) on each run. Verify: `sudo systemctl start lifekit-offbox-backup.service` and its journal. |
| **age-identity** | `OFFBOX_BACKUP_AGE_IDENTITY` | the on-box key the monthly restore check decrypts with. Mint it straight into Infinitary Secrets (a `bring` whose source runs `bash -c "age-keygen 2>/dev/null \| grep '^AGE-SECRET-KEY-1'"`, `"reads":"value"`, `"trim":"newline"`, `"replace"` its reference), publish it, update the public half in the inventory row (an approved run of `bash -c 'printf %s "$OFFBOX_BACKUP_AGE_IDENTITY" | age-keygen -y > <fresh path>'` writes the public half to a fresh file path you choose; the run's own output never reaches the crew), merge, render. Sets written before the change stay readable by the captain key only, so run a backup and then the restore check by hand right after. On compromise also treat every stored set as seen (it is the same data the box holds). |
| **api-token, gateway file** | `CLAUDE_OAUTH_TOKEN` | yearly, before it expires: "Claude service token" below. |
| **api-token, gateway file** | `ANTHROPIC_API_KEY` (not held) | Console key with prepaid credit, for `api` mode only. The gateway file holds none: the last one answered 401 and was removed. To place one: new key in the Anthropic Console,  "Replacing a value", its inventory row back in `docs/secrets.md`, merge; the deploy runs `openclaw secrets reload`. Verify with "Claude service token" below; `auth-mode.sh api` adds each agent's profile and switches OpenClaw onto it. |
| **admin-password** | `GRAFANA_ADMIN_PASSWORD` | `docker exec compose-grafana-1 grafana cli admin reset-admin-password '<new>'` (the env value is read at first boot only), then the same value with `edit.sh master`, merge, render, redeploy. Verify: `deploy.sh`'s provisioning reload succeeds. |
| **db-password** | `LOGTO_DB_PASSWORD` | the env value sets the password on the first boot of an empty volume only, so change the role first: `openssl rand -hex 32`, then `docker exec identity-postgres-1 psql -U logto -d logto -c "ALTER ROLE logto PASSWORD '<new>'"`, then the same value with `edit.sh master`, merge, render, redeploy (recreates logto with the new `DB_URL`; it cannot open new connections in between). Verify: the deploy's identity step turns healthy. |
| **parked** | `PARKED_BINANCE_API_KEY`, `PARKED_BINANCE_API_SECRET` | captain's call: rotate at Binance, `edit.sh master`. When a consumer appears, drop the prefix and move the row; if none by 2026-12-31, delete both. |
| **gateway age key** | `/srv/lifekit-secrets/gateway/lifekit-gateway.agekey` | `sudo mv` the old key aside, `sudo bash scripts/secrets/init-gateway-key.sh` (prints the new recipient), replace the recipient in `.sops.yaml`, re-key `secrets/lifekit-gateway.env.sops` (move 4), merge (the deploy's dry run proves the new key opens the file), copy the new private key to KeePassXC, delete the old one. Yearly review: first 2027-09-19. |
| **crew age key** | in Infinitary Secrets on lifekit-vps (first minted as `firstmate.agekey`) | On compromise or loss, or yearly with the gateway key review. Mint the new key straight into Infinitary Secrets (a `bring` whose source runs `age-keygen`, `"reads":"value"`, `"trim":"newline"`, as a second secret beside the old one), read its recipient from a fresh file that an approved run writes (`bash -c 'printf %s "$NEW_CREW_KEY" | age-keygen -y > <fresh path>'`; the run's own output never reaches the crew), replace the crew recipient in both rules of `.sops.yaml`, re-key both files (move 4) with a key that is still a recipient (the old crew key in an approved run, or the captain's), merge, then have the owner Forget the old secret. On compromise also rotate each file's data key (`sops -r -i --input-type dotenv --output-type dotenv secrets/<file>`) and treat every value the old key could open as seen. Revoking the crew outright is the same, removing its recipient instead of replacing it. Rotating the crew key also means re-keying finance-sentry's `docker/.env.sops` (governed by that repo's own `.sops.yaml`) and the operator files in `~/.config/firstmate/`. No other copy: a lost key is re-minted and re-keyed with the captain key. |
| **captain age key** | `~/.config/sops/age/keys.txt` | `age-keygen -o keys.new`, add its recipient to both rules in `.sops.yaml`, re-key both files (move 4) with the OLD key still present, merge, install the new key file (0600) and KeePassXC, then drop the old recipient with a second re-key and merge. finance-sentry's `docker/.env.sops` uses the same identity: re-key it in the same window. |

Rotation on migration (all telegram-bot and mcp-bearer rows marked "at
migration" in the inventory): those values sat readable by every
exec-capable agent until 2026-09-19. The SOPS cutover and the plaintext
purge finished 2026-09-29. Not rotated - accepted as debt by the captain
2026-09-29; owner the captain, resume condition: rotate on any sign of box
compromise or at the first scheduled key rotation (the gateway age key
yearly review above, first 2027-09-19).

## One-time cutover on lifekit-vps (done; in this order)

1. `sudo bash scripts/secrets/init-gateway-key.sh` on the box; put the
   printed recipient into `.sops.yaml` (gateway rule).
2. The one-time split of the legacy plaintext env into the two `.sops` files
   ran as the admin account (captain key) and its script is removed; the
   history before that removal holds it. The names were compared with the
   inventory. Nothing repeats it: the two `.sops` files are the source.
3. `sudo bash scripts/secrets/render-stack-env.sh` (`/srv/lifekit-secrets/stack.env`).
4. The merge deploys: `up -d` recreates the gateway with the mounts, the
   platform patch adds the `sops` provider and the enabled accounts' `botToken` refs after
   a dry run that resolves them, `secrets reload` follows.
5. Verify: `openclaw channels status` shows every enabled account connected;
   `openclaw secrets audit --allow-exec` lists no gateway finding;
   `docker exec openclaw-openclaw-gateway-1 env | cut -d= -f1 | grep -c BOT_TOKEN`
   prints 1 (`DEVCLAW_BOT_TOKEN`, the master-file one).
6. Purge (below); see "Rotation on migration" (above) for the accepted-debt
   record on this cutover's telegram-bot and mcp-bearer values.
7. Captain: offline copy of the captain private key in KeePassXC (the gateway key's copy
   is not verified, see "Accepted debt"); Tailscale
   admin console -> Machines -> `lifekit-vps` -> Disable key expiry.

## Purge: residue that still carries values

Host-level and destructive: run as the admin account after step 5 above,
each line on its own, and only after the gateway has been running from the
new files for one deploy. The list is the scout inventory of 2026-09-16
(report `guard-6-gaps-secrets`, section 3.8).

```bash
# the legacy env file and its backups (the gateway's old global dotenv)
sudo rm -v /srv/openclaw/config/.env /srv/openclaw/config/.env.bak*
# config backups OpenClaw itself keeps are refs-only after the cutover and
# are recreated on every write; the hand-made ones from before hold tokens
sudo find /srv/openclaw/config -maxdepth 1 -name 'openclaw.json.pre-*' -o -name 'openclaw.json.clobbered.*' \
  -o -name 'openclaw.json.bak-*' | sudo xargs -r rm -v
# archived per-agent auth files flagged by `openclaw secrets audit`
sudo find /srv/openclaw/config/agents -path '*/agent/auth-*.json.*' -print -delete
# sqlite copies
sudo rm -v /srv/openclaw/config/state/openclaw.sqlite.bak-* /srv/openclaw/config/plugin-state/state.sqlite.bak-*
# the unused compose-dir env and its backups (deploy uses --env-file)
sudo rm -v /srv/lifekit-stack/compose/.env /srv/lifekit-stack/compose/.env.bak*
# the on-box OpenClaw backup tarball, once a copy is off the box
# sudo rm -v /srv/openclaw/backups/*-openclaw-backup.tar.gz
# stale finance-sentry plaintext env (still the env file of finance-sentry-postgres:
# recreate that container from finance-sentry's deploy first)
# sudo rm -v /srv/finance-sentry/docker/.env
# the devclaw env backups (pre-devclaw-token copies of /srv/devclaw/.env; the
# live file is not matched by the glob) and the no-mistakes evidence env files
sudo rm -v /srv/devclaw/.env.bak-*
sudo rm -v /home/lifekit/devclaw.env.bak-*
rm -v ~/.no-mistakes/evidence/*/api-*.env
# stale root Claude login, unused GH secret
sudo rm -v /root/.claude/.credentials.json
gh secret delete TS_AUTHKEY -R lifekit-hq/lifekit-stack
# a credential no live store holds that the deploy's Gate names: BACKUP_RESIDUE
# in a copy of an auth store (OpenClaw's own migration copies included),
# FREED_RESIDUE in a store's or copy's unused space. Copies are the undo of a
# removal, so first let every agent that lost the profile complete a run; then
# delete each copy by the path the Gate printed, and compact each store it
# named while none of its agent's runs is going (no row changes; a 120 MB
# store takes about 3 s, and its writes wait meanwhile). It prints (0, 0, 0)
# once the write-ahead log is emptied too
docker exec openclaw-openclaw-gateway-1 rm -v /home/node/.openclaw/<path the Gate printed>
docker exec openclaw-openclaw-gateway-1 python3 -c 'import sqlite3, sys; db = sqlite3.connect(sys.argv[1], timeout=60); db.execute("vacuum"); print(db.execute("pragma wal_checkpoint(truncate)").fetchone()); db.close()' /home/node/.openclaw/<store the Gate printed>
```

Then `openclaw secrets audit --allow-exec` again: the `LEGACY_RESIDUE`
line for archived auth files must be gone. The duplicate `anthropic:manual`,
`anthropic:default` and `anthropic:models-json` profiles were removed on
2026-09-30 (the firstmate item `openclaw-auth-dedupe-retry`, done), but
plaintext copies came back while the deploy's audit only reported them:
`anthropic:default` in the finance and kit stores by 2026-10-22,
`claude-cli:default` in finance, kit and reader by 2026-12-16, and
`anthropic:cli-default` from OpenClaw 2026.12.10's auth-profile migration.
Each held a Claude OAuth token as an API key, none was the gateway file's
`CLAUDE_OAUTH_TOKEN`, and no run used one: with `auth.order.anthropic` empty
the `claude-cli` runtime forwards no stored profile to Claude Code, so it
runs on the wrapper's token. All eight were removed through the running
gateway on 2026-12-21 ("Removing a plaintext profile", below), and the Gate
now fails the deploy on any such copy.

Finance and Kit's value stayed on disk where the secrets audit does not
look: in 12 of OpenClaw's own migration copies of their stores (the
`auth-profile-migration` copy of 2026-12-16 and five `pre-startup-migration`
copies from 2026-10-07 on; the oldest holds it only in the anthropic plugin's
cached model list), and in the unused space of both live stores, which SQLite
leaves as it was when a row is rewritten. Reader's value was the shared
store's setup token, which stays (Gate, below). The off-box state archive
carried the `auth-profile-migration` copies every night, and the SQLite
archive copies each live store page by page, unused space included, so the
off-box sets hold the value until they age out of retention after the purge
(7 daily and 4 weekly sets, runbook "Off-box backup (R2)"). The three full
`openclaw backup create` archives in `/srv/openclaw/backups` (2026-09-13 and two
of 2026-12-16) held it too. On 2026-12-22, 11 of the copies and the three
archives were deleted and both stores compacted (Purge, above); the hand-made
folders in `/srv/openclaw/backups` held no Claude token. The last copy, kept to
test the value, was deleted on 2026-12-24. The value still worked on
2026-12-22 and was not revoked, by the owner's choice; it stops working a year
after it was made. The Gate now reads every store and every copy beside one,
unused space included. It does not read `/srv/openclaw/backups`: an archive
there keeps every credential the stores held when it was taken, so one that
holds a removed credential is deleted once its restore is no longer needed.

## Gate

The `configure` phase of `scripts/deploy-openclaw.sh` (run by the
OpenClaw deploy) runs `openclaw secrets audit --allow-exec --json` after
every OpenClaw deploy and passes it to `scripts/openclaw-secrets-audit.py`.
Any finding outside the two below fails the deploy (`fail_later`), and so
does an audit exit other than 0 (2: an unresolved ref). What remains, both in
the shared store `state/openclaw.sqlite`:

- `PLAINTEXT_FOUND` at `profiles.anthropic:setup-token.token`: the shared-store
  setup-token profile, the known limitation under "Claude service token"
  (issue 815 tracks moving it to a SecretRef);
- `LEGACY_RESIDUE` on the Codex OAuth profile (`openai:<account>`): OAuth
  credentials are outside SecretRef migration.

The deploy log prints one line per finding, `accepted` or `NOT ACCEPTED`. A
finding that should stay goes into the script's `ACCEPTED` list and this
list in the same PR; anything else is removed on the box.

The same script also reads every auth store and the copies beside each
(`--state-dir`, the host's `/srv/openclaw/config`): every file named
`openclaw-agent.sqlite.<suffix>` or `openclaw.sqlite.<suffix>`, OpenClaw's own
migration copies included. A credential no live store holds any more is a
finding: `BACKUP_RESIDUE` when a copy's row holds it, as a profile's `key` or
`token` or as the `apiKey` the anthropic plugin caches with its model list,
and `FREED_RESIDUE` when a store's or copy's unused space holds it whole.
OAuth `access` and `refresh` values are not judged, since they change on every
refresh. Clear either with the Purge entry above, after the owner's yes, since
deleting a copy cannot be undone. A store or copy the script cannot read fails
the deploy the same way, and so does a profile written in a form its
unused-space scan does not match. When issue 815 turns the shared setup token
into a SecretRef, the shared store's copies keep its plaintext value and fail
the Gate until they are purged.

**Removing a plaintext profile** nobody uses, while the gateway runs (the CLI
`models auth logout` is offline-only). Name the profiles explicitly: with
`profileIds` the call aborts no run. `provider` is the profile's own
(`claude-cli` for `claude-cli:*`):

```bash
docker exec openclaw-openclaw-gateway-1 openclaw gateway call models.authLogout \
  --params '{"provider":"anthropic","agentId":"<agent>","profileIds":["<profile>"]}' --json
```

The call can answer a client timeout after 10 s and still finish (the gateway
log shows `res ✓ models.authLogout`); re-run the audit to see. Undo: read the
value from the store's newest backup inside the container and pipe it, never
to a terminal, into `openclaw models auth paste-api-key --agent <agent>
--provider <provider> --profile-id <profile>`, then `openclaw config unset
auth.profiles.<profile>` to drop the config entry that command adds. Those
backups keep the value, and so does the store's unused space, so the next
OpenClaw deploy fails on them as `BACKUP_RESIDUE` and `FREED_RESIDUE` until
they are purged (Purge, above). If the value may still work, test it and
revoke it: "Revoking a removed Claude token", below.

**Revoking a removed Claude token.** Removing a profile and purging its copies
does not end the token: a `claude setup-token` token works for a year wherever
a copy survives, the off-box sets included. `claude setup-token` has no list or
revoke command. Revoke it at claude.ai, signed in as the account that made it,
under Settings, Claude Code, Authorization tokens; the entries carry no name,
so revoke only the one that matches the removed token and never one of the
two live ones (the shared store's setup token and `CLAUDE_OAUTH_TOKEN`).
Match it by date: the oldest copy that holds it tells when it already
existed. Test it before revoking and again after, while one copy the Gate
named is still on disk, and purge that copy last: a deleted entry has been
reported to leave its token working (anthropics/claude-code issue 57320), so
the token counts as revoked only when the test answers 401. The test sends
the one request OpenClaw's own usage reader makes, which uses no allowance; a
setup token that still works answers 403 for the `user:profile` scope it
lacks. It prints the status, never the value:

```bash
docker exec -i openclaw-openclaw-gateway-1 python3 - /home/node/.openclaw/<copy the Gate printed> <profile> <<'PY'
import json, sqlite3, sys, urllib.error, urllib.request
copy, profile = sys.argv[1:]
db = sqlite3.connect(f"file:{copy}?mode=ro&immutable=1", uri=True)
[entry] = [json.loads(text)["profiles"][profile] for (text,) in db.execute(
    "select store_json from auth_profile_store") if profile in json.loads(text)["profiles"]]
request = urllib.request.Request("https://api.anthropic.com/api/oauth/usage", headers={
    "Authorization": "Bearer " + (entry.get("token") or entry["key"]), "User-Agent": "openclaw",
    "anthropic-version": "2023-06-01", "anthropic-beta": "oauth-2025-04-20"})
try:
    print(urllib.request.urlopen(request, timeout=30).status)
except urllib.error.HTTPError as err:
    print(err.code, json.loads(err.read()).get("error", {}).get("type"))
PY
```

Then check that both live tokens still work: `claude auth status` (next
section) and the agents' next runs.

CI, on every PR (`scripts/tests/test_secrets.py`): both files are SOPS
dotenv with every value encrypted; their recipients equal `.sops.yaml`;
every name is in the inventory and every inventory row is in its file; the
gateway file holds exactly the names the platform patch references; every
secret-shaped `${NAME}` a compose file interpolates has a row in the
inventory; every master name has one line in `scripts/secrets/env-files.txt`
and each rendered env file holds exactly the names its project reads
(`scripts/tests/test_env_files.py`); the resolver's protocol; and, on the box's runner, the gateway file really
decrypts with the gateway key (values checked for presence, never printed).
That decrypt check runs on a PR only when it changes the gateway file, the
sops installer or `ci.yml`; it always runs on push to `main` and on a weekly
schedule. The tests job also installs the pinned sops and age-keygen, so
`set-secret.sh` and `render-stack-env.sh` are tested on every PR against
throwaway keys (`scripts/tests/test_set_secret.py`, `test_render_stack_env.py`).
The master file is never decrypted in CI, by design: nothing on a service
account can open it. gitleaks (pre-commit and the full-history job) stays
the plaintext backstop.

## Claude service token

The gateway file holds one Anthropic credential: `CLAUDE_OAUTH_TOKEN`,
a one-year token from `claude setup-token`, which OpenClaw's own client does
**not** use as a fallback (it must not present a subscription token; the
fallback from the key is the switch to the `claude-cli` runtime). That runtime
is Claude Code, and Claude Code runs on this token (next section), not on the
interactive Claude Code login. `api` mode (runbook, "OpenClaw auth mode") would
need a Console key, `ANTHROPIC_API_KEY`, which the file no longer holds. Its OpenClaw
pieces are host state, not the platform patch:

- in `api` mode each agent's own auth store holds an `anthropic:api-key` profile (type
  `api_key`) with `tokenRef {source: exec, provider: sops, id: anthropic-api-key}`,
  added by `scripts/openclaw-auth/auth-mode.sh api` (or `ensure-profiles`); no agent
  holds one now, since a profile whose key is missing fails the deploy's
  `openclaw secrets audit`;
- `auth.order.anthropic` is `["anthropic:api-key"]` in `api` mode and empty in
  `subscription` mode; `auth-mode.sh` sets it together with the model runtimes.

**Which Claude credentials are renewed.** Three sign-ins are renewed by hand: the
agents' yearly setup token in the gateway file (ends 2027-09-30), Infinitary's own
sign-in, which Claude cannot share with another client, and the admin account's login,
which the host's quota gauge still reads (its bullet below). The other Claude items on
lifekit-vps are in a different state:

- The gateway's stored Claude login (`/home/lifekit/.claude`) was signed out on
  2026-12-20. It was only the token wrapper's fallback, and nothing reads it. With no
  stored login, a failed token leaves Claude Code signed out, and
  `claude-code-off-setup-token` raises the alert.
- The lifekit-unrouted check's `claude -p` runs inside the gateway through
  `scripts/unrouted/gateway-claude.sh`, on the setup token, not on the admin account's
  login. The unit uses it once `install-unrouted.sh` has run on the host.
- The admin account's own Claude login and its claude-swap slots are retired. Nothing
  reads them any more, and the expiry watch no longer names them. The quota gauge reads
  the gateway's setup token instead (docs/runbook.md, "Host textfile gauges"), so the
  `claude_quota_*` series and the claude-quota rules do not depend on that login.
- The inline `anthropic:setup-token` in OpenClaw's shared store is handled
  separately.

**Claude Code in the gateway runs on this token (issue 781).** Where it lives:
`CLAUDE_OAUTH_TOKEN` in `secrets/lifekit-gateway.env.sops`, read through the
same SOPS resolver as every gateway SecretRef (id `claude-oauth-token`). The
image's `claude` is `compose/openclaw-gateway/claude-token-wrapper.py`: on every
Claude Code start it resolves the token and puts it in Claude Code's own
`CLAUDE_CODE_OAUTH_TOKEN` for that process only, then execs the real binary.
The variable is never in the container env, the compose file or OpenClaw's
process, so OpenClaw's own client cannot present it; OpenClaw also strips it
from the child env it builds, which is why the wrapper sets it after that.
Before this, scheduled and hook-triggered runs (the finance-sentry webhooks,
cron) ran on the interactive login in the shared Claude home, because OpenClaw
runs them native-auth-only and never forwards a profile to them; that login's
refresh token lapses about 30 days after `claude auth login`, and on 2026-11-30
every finance run failed with "OAuth session expired and could not be
refreshed". The wrapper leaves the env alone when a credential is already
chosen (`ANTHROPIC_API_KEY`, `CLAUDE_CODE_OAUTH_TOKEN`, an OpenClaw-forwarded
`CLAUDE_CODE_OAUTH_TOKEN_FILE_DESCRIPTOR`). When the token cannot be resolved it logs `lifekit claude wrapper:
setup token unavailable (...)` (never the value); with no stored login left, Claude Code is signed out.

Check (prints no token):

```bash
docker exec openclaw-openclaw-gateway-1 claude auth status --json | jq '{loggedIn, authMethod, loginExpiresAt}'
#   {"loggedIn": true, "authMethod": "oauth_token", "loginExpiresAt": null}   on the token
#   "loggedIn": false means the token did not resolve (the stored login was signed out 2026-12-20)
docker logs openclaw-openclaw-gateway-1 2>&1 | grep -c 'lifekit claude wrapper'   # 0
```

**Expiry alerts.** This token and every other dated credential are in one list
and one rule family ("Credential expiry" below). The box cannot read a setup
token's expiry, so this token's date is declared in
`scripts/credential-expiry/fixed-dates.json` (`home="lifekit-stack/agents"`) and
`setup-token-expiring` fires 30 days before it. Beside that:

- `claude-code-off-setup-token` (`warning`): the gateway exporter's
  `lifekit_claude_code_auth_method{method}` has not said `oauth_token` for 10
  minutes while `claude auth status` answers (the exporter runs hourly, so the
  rule fires up to about 70 minutes after the change): the wrapper fell back to the
  stored login (or there is no credential at all), so the setup token is not
  resolving. Since 2026-12-20 the gateway has no stored login behind it, so the fallback
  leaves Claude Code signed out rather than on a login. It fires whatever the stored login's expiry, including when no
  login is left to expire. Fix the wrapper's source (the SOPS mount, the gateway
  age key, the value) rather than re-logging in; its
  `setup token unavailable (...)` line in the gateway log says which part.

**Timer install and the retired home check.** `lifekit-claude-auth-expiry.timer`
is installed by `scripts/host-gauge/install-host-gauges.sh`, the same installer
as the other host gauges; a re-run updates it. A home cron check that filed a
captain call about the shared host login (`~/bin/fm-claude-login-expiry.sh`,
issue 841) is retired: the `credential-expiring` rule (issue 1011, "Credential
expiry" below) already watches that login. On lifekit-vps, retiring it means
removing its cron line (`crontab -l`, then drop the line and `crontab -`) and
moving the script out of `~/bin`, as the admin account, with no root step.

**Current token:** created 2026-09-30, expires **2027-09-30**. That date is the
rotation date: it is written in two places, `expires` in `fixed-dates.json` and
the `CLAUDE_OAUTH_TOKEN` row in `docs/secrets.md`, and
`scripts/tests/test_alert_rules.py` fails when they differ.

**Yearly rotation (captain):**

1. `claude setup-token` (browser login; prints a one-year token).
2. "Replacing a value" for `CLAUDE_OAUTH_TOKEN` in the gateway file: the token is typed
   on the card, and the publish run writes it on a new branch.
3. On the same branch, move the rotation date to the new expiry (today plus
   one year): `expires` and `set` in `scripts/credential-expiry/fixed-dates.json`,
   then "Expires" and "Last rotated" in the inventory row.
4. `pytest scripts/tests/test_secrets.py scripts/tests/test_alert_rules.py`,
   PR, CI green, merge. The gateway file is an OpenClaw deploy path, so the
   deploy runs `openclaw secrets reload`; no recreate. The gateway's Claude Code
   resolves the token on every start, so it uses the new one from the next run
   on. Then re-run the installer from "Credential expiry": the exporter reads
   its root-owned copy of `fixed-dates.json`.
5. Check it as below, and with `claude auth status` above.

**Check:**

```bash
bash /srv/lifekit-stack/scripts/openclaw-auth/auth-mode.sh status
#   mode, runtimes, auth.order, "key profile present/missing" per agent,
#   "key probe: ok|rejected|exhausted|...", the spend estimate
docker exec openclaw-openclaw-gateway-1 openclaw secrets audit --allow-exec
#   no unresolved ref
```

`auth-mode.sh api` ends with a live proof (one minimal turn per agent in
`AUTH_CHECK_AGENTS`, in a throwaway session, not delivered anywhere) and rolls
back when it does not pass. `openclaw models status --probe` refuses to run
while the gateway is up; `auth-mode.sh probe` is the live check that works.

**Placing an API key:** new key in the Anthropic Console,
"Replacing a value" for `ANTHROPIC_API_KEY` (with `--add`, since the file holds none),
its inventory row back in `docs/secrets.md`, merge (the OpenClaw deploy runs `openclaw secrets
reload`), then `auth-mode.sh probe` must say `ok` and `auth-mode.sh api`
switches over. A top-up of the same key only needs `credit_usd` in
`scripts/openclaw-auth/credit.json` raised by the amount.

**Removing the API key again:** first `auth-mode.sh subscription`, then take
each agent's `anthropic:api-key` profile out while the gateway runs, before the
PR that unsets the key merges; otherwise the deploy's `openclaw secrets audit`
fails on the profile's unresolved ref. `openclaw models auth logout` works only
with the gateway stopped; the gateway method does it live:

```bash
docker exec openclaw-openclaw-gateway-1 openclaw gateway call models.authLogout \
  --params '{"provider":"anthropic","agentId":"<agent>","profileIds":["anthropic:api-key"]}' --json
```

The call can answer a client timeout after 10 s and still finish; `auth-mode.sh
status --quick` shows whether the profile is gone. Undo: put the key back, then
`auth-mode.sh offline-profiles` (gateway stopped) or `ensure-profiles`.

**In `api` mode a newly added agent must get the refs.** The refs are per agent: a new agent
has no `anthropic:api-key` of its own. `auth-mode.sh ensure-profiles` (or `api`)
adds the key profile to every agent that lacks it (on OpenClaw 2026.11.4 with the
gateway stopped: `auth-mode.sh offline-profiles`, runbook "OpenClaw auth mode").
For a profile of another kind, the plan shape is one target per agent (shown for a setup-token; the key
profile uses type `auth-profiles.api_key.key`, path `profiles.anthropic:api-key.key`
and id `anthropic-api-key`):

```bash
cat > plan.json <<'JSON'
{"version": 1, "protocolVersion": 1,
 "options": {"scrubEnv": false, "scrubAuthProfilesForProviderTargets": false},
 "targets": [{"type": "auth-profiles.token.token",
   "path": "profiles.anthropic:setup-token.token",
   "pathSegments": ["profiles", "anthropic:setup-token", "token"],
   "agentId": "<id>", "authProfileProvider": "anthropic",
   "ref": {"source": "exec", "provider": "sops", "id": "claude-oauth-token"}}]}
JSON
docker exec -i openclaw-openclaw-gateway-1 sh -c 'cat > /tmp/plan.json' < plan.json
docker exec openclaw-openclaw-gateway-1 openclaw secrets apply --from /tmp/plan.json --allow-exec --dry-run
docker exec openclaw-openclaw-gateway-1 openclaw secrets apply --from /tmp/plan.json --allow-exec
docker exec openclaw-openclaw-gateway-1 openclaw secrets reload
docker exec openclaw-openclaw-gateway-1 rm /tmp/plan.json
```

On OpenClaw 2026.11.4 the `secrets apply` lines answer "state database is busy"
while the gateway runs; use the offline one-shot (runbook "OpenClaw auth mode").

Then run the check above for that agent.

**Known limitation:** OpenClaw 2026.9.6's `secrets apply` and `secrets configure`
write agent stores only; it has no SecretRef migration for the shared auth
store yet. The shared store therefore keeps `anthropic:setup-token` as it
was before the move, and each agent's own profile takes precedence over it.

## Credential expiry

Every credential with an end date, and every grant that renews itself, is one
list in Prometheus, written by two hourly host timers into node-exporter's
textfile directory (both installed by `scripts/host-gauge/install-host-gauges.sh`):

- `lifekit-credential-expiry.timer` runs
  `scripts/credential-expiry/credential_expiry.py` as root and writes
  `credential_expiry.prom`: Infinitary's sign-ins and the declared dates. It
  becomes the admin account with `setpriv` to run that account's own `claude`.
- `lifekit-claude-auth-expiry.timer` runs
  `scripts/openclaw-auth/claude_auth_expiry.py` and writes
  `claude_auth_expiry.prom`: the OpenClaw gateway's credentials and the refresh
  tests.

| Credential | `credential`, `home`, `slot` | How it is read | Warns |
| --- | --- | --- | --- |
| Infinitary's Claude sign-ins | `infinitary-login`, the user, the account id | `claude auth status --json` with `CLAUDE_CONFIG_DIR` set to each `~/.claude-infinitary-<account>` folder of the user (`--infinitary`). It reads the saved sign-in and renews nothing | 7 days ahead |
| The gateway's Claude setup token | `setup-token`, `lifekit-stack/agents`, `""` | Declared in `fixed-dates.json` (below) | 30 days ahead |
| OpenClaw's Anthropic auth profiles with an expiry | `openclaw-profile`, `openclaw`, the profile id | `openclaw models status --json` in the gateway | 30 days ahead |
| The gateway Claude Code's stored login, only while it runs on it | `claude-code-login`, `openclaw`, `""` | `claude auth status` in the gateway | 7 days ahead |
| Kit's Google Workspace grant | `google-grant`, `kit`, `""` | Refresh test in `google-workspace-mcp` | When Google refuses it |
| The fleet's Google Workspace grant, once set up | `google-grant`, `fleet`, `""` | Refresh test in `google-workspace-mcp-fleet`; no series until that container has an OAuth client and a stored grant | When Google refuses it |
| The Drive uploader's rclone grant | `drive-uploader-grant`, `doc-door`, `""` | Refresh test in the gateway, on the `docdoor` remote | When Google refuses it |

No command in the list prints or keeps a token.

| Series | Labels | Meaning |
| --- | --- | --- |
| `lifekit_credential_expiry_timestamp_seconds` | `credential`, `home`, `slot` | When the credential ends |
| `lifekit_credential_expiry_known` | the same, host file only | 1 a date was read, 0 not (signed out, a token with no login end) |
| `lifekit_credential_refresh_ok` | the same | 1 Google issued an access token for the grant, 0 it refused it (`invalid_grant` or a refused OAuth client) |
| `lifekit_credential_source_up` | `source`, `home` | 1 the source answered, 0 not (missing binary, unreadable home, stopped container, no verdict from Google) |

A refresh test is `scripts/openclaw-auth/grant_refresh.py`, piped into the
container that already holds the grant: one refresh-token request to Google's
token endpoint, whose access token is dropped unread. Nothing is written back,
and only the verdict leaves the container.

The host unit names one account, `--infinitary denys` in
`scripts/credential-expiry/lifekit-credential-expiry.service`, and the declared
dates file. The admin account's own Claude login and its claude-swap slots are not
read (SCR-225), so no `cswap` command runs and no other home is declared: a home
whose command can never answer would fail every pass (issue 1021). A new account
is a reviewed edit there.

**The rules**, all `warning`:

- `credential-expiring`: a dated sign-in less than 7 days away (negative: already
  ended). Renew an Infinitary sign-in in Infinitary.
- `setup-token-expiring`: a `setup-token` or `openclaw-profile` less than 30 days
  away, so a renewal PR cycle fits. Renewing one is not `claude auth login`: for
  the gateway's token see "Claude service token"; an OpenClaw profile is renewed
  the way it was created (`openclaw models auth`).
- `credential-refresh-failing`: Google refused a grant. Authorize it again.
- `credential-expiry-unknown`: a date was not read or a source did not answer for
  3 hours. Unknown is never reported as fine. A home that is signed out on purpose
  does not belong in the unit's `--home` list.

**Delivery.** The notification policy sends only `critical` alerts to Telegram,
so these warnings reach a person through the Infinitary Inbox.
`lifekit-expiry-inbox.timer` (hourly, as the admin account) runs
`scripts/credential-expiry/expiry_inbox.py`, which asks Prometheus the four
rules' own queries, read from the provisioned `rules.yml`, and hands each
credential they hold for to the installed kit-relay as sender `expiry`
(`docs/runbook.md`, "Kit's relay to Infinitary"; `exp-` request ids). The request
id names the rule, the credential and the ISO week: a warning is one Inbox note
a week until it clears, and the relay records a request id once. While
Infinitary is closed the next pass sends it.

**Declared-date credentials.** A credential no command can date has its end
date declared in the repo, in `scripts/credential-expiry/fixed-dates.json`: its
`credential` and `home` labels, `expires` (a day, 00:00 UTC), `set` (the day it
was issued) and `source` (where the date came from). The file holds dates and
a sentence, never a token. `lifekit_credential_source_up
{source="fixed-dates",home="declared"}` is 1 while the file parses and every
entry has all five fields. After a renewal the alert stays until a PR moves
`expires` and `set` and the install below has run.

**Install (operator, after merge; the deploy does not install host units).** The
relay is re-installed first, because an older one refuses the `expiry` sender
(`docs/runbook.md`, "Kit's relay to Infinitary"). Its installer takes one pin,
the `infinitary-axi` path: add `INFINITARY_AXI=<that path>` only when the
installed copy's `AXI_BIN` is not `/usr/bin/infinitary-axi`.

```bash
grep '^readonly AXI_BIN=' /usr/local/libexec/kit-relay
sudo bash /srv/lifekit-stack/scripts/kit-relay/install-kit-relay.sh
sudo bash /srv/lifekit-stack/scripts/host-gauge/install-host-gauges.sh
sudo systemctl start lifekit-credential-expiry.service lifekit-claude-auth-expiry.service
journalctl -u lifekit-credential-expiry.service -u lifekit-claude-auth-expiry.service -n 30
curl -s 'http://127.0.0.1:9090/api/v1/query?query=lifekit_credential_expiry_timestamp_seconds'
curl -s 'http://127.0.0.1:9090/api/v1/query?query=lifekit_credential_refresh_ok'
sudo systemctl start lifekit-expiry-inbox.service
journalctl -u lifekit-expiry-inbox.service -n 10
```

After the next scrape the first query must show the `denys` login, the
`infinitary-login` of each account folder and the `setup-token` at its declared
date, and the second a `1` for each grant that is set up. A `source_up 0` or
`known 0` line names what to fix; the unit fails (`host-unit-down-or-failed`)
while one exists.

## Rebuild: a fresh box from the repo plus the master key

Inputs: this repo, the captain age key from KeePassXC, the gateway age key
if an offline copy exists (not verified, see "Accepted debt"; otherwise mint
a new one - step 2b), and the usual bootstrap
inputs (`scripts/bootstrap-vps.sh` header).

1. `sudo TAILSCALE_AUTH_KEY=... TAILSCALE_HOSTNAME=lifekit-vps ./scripts/bootstrap-vps.sh`
   (installs sops, creates `/srv/lifekit-secrets{,/gateway}`, clones the repo).
2. Keys.
   - a. Captain: `install -d -m 0700 ~/.config/sops/age && install -m 0600 /dev/stdin ~/.config/sops/age/keys.txt`
     with the key pasted from KeePassXC.
   - b. Gateway: either paste a saved copy, if one exists, with
     `sudo install -o lifekit -g lifekit -m 0400 /dev/stdin /srv/lifekit-secrets/gateway/lifekit-gateway.agekey`,
     or mint a new one with `sudo bash scripts/secrets/init-gateway-key.sh`
     and follow the "gateway age key" row above (re-key, merge).
3. `sudo bash scripts/secrets/render-stack-env.sh`.
4. Restore data: the vault from its mirror; the OpenClaw state, `/srv/openclaw/secret-key`,
   the identity dump and the backstage database from the newest R2 set
   (`docs/runbook.md` "Off-box backup (R2)", restoring by hand).
5. `bash scripts/deploy-openclaw.sh` as `lifekit` (after `deploy.sh`): the platform patch registers the
   provider and the refs on the fresh `openclaw.json`; the dry run proves the
   gateway key opens the file before anything is written.
6. Interactive re-issues, as before: the Codex OAuth login, the Google
   Workspace refresh token. The gateway's Claude Code needs no login: it runs
   on `CLAUDE_OAUTH_TOKEN` from the gateway file ("Claude service token"). Telegram needs nothing: the
   tokens came from the gateway file.

**Dry run, 2026-09-19.** Exercised in a scratch clone with scratch keys
(nothing on the host, no production value): `init`-equivalent keygen,
`.sops.yaml` with the scratch recipients, the one-time split (since removed)
on a synthetic legacy env, `pytest scripts/tests/test_secrets.py` green against
those files, `render-stack-env.sh` into a scratch `LIFEKIT_SECRETS_DIR`
(`PARKED_*` absent from the output), and the resolver answering the exact
five ids the platform patch carries with the scratch gateway key.

## Accepted debt

- Whether the gateway age key has an offline copy is **not verified**. The
  cutover step and the "gateway age key" row say to copy it to KeePassXC; this
  repo cannot show that anyone did. Owner: captain. The check that settles it:
  look for a gateway-key entry in the KeePassXC database on the PC (never
  open or print the key to do it), then replace this bullet with the answer.
  Either way, if the key is lost, re-mint it with `init-gateway-key.sh` and
  re-encrypt the gateway file with the captain key; revisit at the first key
  rotation.

## Follow-ups (not in this ship)

- `secrets.providers.default = {source: env, allowlist: [...]}` so no env
  name outside the three master-file refs can be pulled into a credential
  path. Add it to the platform patch once the env list is final.
