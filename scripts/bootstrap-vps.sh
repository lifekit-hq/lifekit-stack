#!/usr/bin/env bash
# bootstrap-vps.sh — one-shot host setup. Run this once on a fresh VPS.
#
# Idempotent: re-running it is safe. Each step is "install if missing" or
# "ensure-state" — nothing destructive.
#
# Usage on the VPS as root (after SSHing in fresh):
#
#   curl -fsSL https://raw.githubusercontent.com/lifekit-hq/lifekit-stack/main/scripts/bootstrap-vps.sh | \
#     sudo TAILSCALE_AUTH_KEY=tskey-auth-... TAILSCALE_HOSTNAME=lifekit-vps bash
#
# Or clone the repo first and run:
#   sudo TAILSCALE_AUTH_KEY=... TAILSCALE_HOSTNAME=lifekit-vps ./scripts/bootstrap-vps.sh
#
# Optional: set RUNNER_REG_TOKEN to also install the GitHub Actions
# self-hosted runner. Fetch a fresh 1-hour token with:
#   gh api -X POST /repos/lifekit-hq/lifekit-stack/actions/runners/registration-token --jq .token
#
# After this script: restore the captain's age key (~/.config/sops/age/keys.txt,
# from KeePassXC), run scripts/secrets/render-stack-env.sh to produce
# /srv/lifekit-secrets/stack.env, then run ./scripts/deploy.sh.

set -euo pipefail

# ─── Required env ─────────────────────────────────────────────────────────────

: "${TAILSCALE_AUTH_KEY:?set TAILSCALE_AUTH_KEY=tskey-auth-... before running}"
: "${TAILSCALE_HOSTNAME:?set TAILSCALE_HOSTNAME=<name> before running}"

LIFEKIT_USER="${LIFEKIT_USER:-lifekit}"
LIFEKIT_UID="${LIFEKIT_UID:-1000}"
ADMIN_USER="${ADMIN_USER:-denys}"          # the sudo human account that also holds the Claude credentials (README "VPS users")
REPO_URL="${REPO_URL:-https://github.com/lifekit-hq/lifekit-stack.git}"
REPO_BRANCH="${REPO_BRANCH:-main}"
REPO_DIR="${REPO_DIR:-/srv/lifekit-stack}"

# GitHub Actions self-hosted runner — optional. Skip the install block if
# RUNNER_REG_TOKEN is unset (operator can configure manually later).
RUNNER_REG_TOKEN="${RUNNER_REG_TOKEN:-}"
RUNNER_VERSION="${RUNNER_VERSION:-2.334.0}"
RUNNER_NAME="${RUNNER_NAME:-${TAILSCALE_HOSTNAME}-netcup}"
RUNNER_LABELS="${RUNNER_LABELS:-self-hosted,Linux,ARM64,arm64}"
RUNNER_REPO_URL="${RUNNER_REPO_URL:-${REPO_URL%.git}}"
RUNNER_DIR="${RUNNER_DIR:-/home/${LIFEKIT_USER}/actions-runner}"

# ─── Helpers ──────────────────────────────────────────────────────────────────

say() { printf '\n\033[1;34m→ %s\033[0m\n' "$*"; }
have() { command -v "$1" >/dev/null 2>&1; }

# ─── Sanity ───────────────────────────────────────────────────────────────────

if [[ $EUID -ne 0 ]]; then
  echo "Must run as root (sudo)." >&2
  exit 1
fi

# ─── Base packages ────────────────────────────────────────────────────────────

say "Installing base packages"
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq ca-certificates curl gnupg nftables git rsync sshfs python3 python3-venv python3-yaml gh

# ─── Swap (4G) ────────────────────────────────────────────────────────────────
# The 2026-05-20 cax11 freeze postmortem flagged "zero swap" as one of three
# failure amplifiers. 4G gives the OOM killer breathing room on small VPS
# plans (Hetzner cax11, Netcup VPS 2000 ARM G11). Idempotent: skipped if
# /swapfile is already active.

if swapon --show=NAME --noheadings | grep -qx /swapfile; then
  say "Swap already active on /swapfile, skipping"
else
  say "Creating 4G /swapfile"
  fallocate -l 4G /swapfile
  chmod 600 /swapfile
  mkswap /swapfile
  swapon /swapfile
  if ! grep -qE '^/swapfile[[:space:]]' /etc/fstab; then
    echo '/swapfile none swap sw 0 0' >> /etc/fstab
  fi
fi

# ─── lifekit user ─────────────────────────────────────────────────────────────

if ! id -u "$LIFEKIT_USER" >/dev/null 2>&1; then
  say "Creating user $LIFEKIT_USER (uid $LIFEKIT_UID)"
  useradd --create-home --uid "$LIFEKIT_UID" --shell /bin/bash "$LIFEKIT_USER"
else
  say "User $LIFEKIT_USER already exists, skipping"
fi

# ─── Docker ───────────────────────────────────────────────────────────────────

if have docker; then
  say "Docker already installed: $(docker version --format '{{.Server.Version}}' 2>/dev/null || echo unknown)"
else
  say "Installing Docker via get.docker.com"
  curl -fsSL https://get.docker.com | sh
fi

systemctl enable --now docker
usermod -aG docker "$LIFEKIT_USER"

# ─── Tailscale ────────────────────────────────────────────────────────────────

if have tailscale; then
  say "Tailscale already installed: $(tailscale version | head -1)"
else
  say "Installing Tailscale"
  curl -fsSL https://tailscale.com/install.sh | sh
fi

say "Joining tailnet as $TAILSCALE_HOSTNAME"
tailscale up --authkey="$TAILSCALE_AUTH_KEY" --hostname="$TAILSCALE_HOSTNAME"

# ─── Bind-mount directories ───────────────────────────────────────────────────

say "Creating /srv/{lifekit-stack,life,openclaw/*} + /var/lib/lifekit"
install -d -o "$LIFEKIT_USER" -g "$LIFEKIT_USER" -m 0750 \
  "$REPO_DIR" \
  /srv/memory \
  /srv/openclaw \
  /srv/openclaw/config \
  /srv/openclaw/workspace \
  /srv/openclaw/secret-key

# Runtime-state dir — split from /srv/memory per proposal
# 2026-05-27-runtime-knowledge-split. Holds orchestrator.sqlite, queue.jsonl,
# .curator-proposed/, .last_consolidation, flat-bucket tasks/, intake_index.json.
install -d -o "$LIFEKIT_USER" -g "$LIFEKIT_USER" -m 0750 \
  /var/lib/lifekit \
  /var/lib/lifekit/tasks \
  /var/lib/lifekit/.curator-proposed

# ─── Clone the stack repo ─────────────────────────────────────────────────────

if [[ -d "$REPO_DIR/.git" ]]; then
  say "Repo already cloned at $REPO_DIR, pulling latest"
  sudo -u "$LIFEKIT_USER" git -C "$REPO_DIR" pull --ff-only
else
  say "Cloning $REPO_URL → $REPO_DIR"
  sudo -u "$LIFEKIT_USER" git clone --branch "$REPO_BRANCH" "$REPO_URL" "$REPO_DIR"
fi

# ─── Admin account in the lifekit group ───────────────────────────────────────
# The dirs above are lifekit:lifekit 0750; the admin account runs the release
# gauge and installers without sudo, so it must be in the lifekit group to read
# the checkout and write install stamps. Adds the membership, then fails the
# bootstrap if it is still missing.

say "Adding $ADMIN_USER to the $LIFEKIT_USER group"
ADMIN_USER="$ADMIN_USER" LIFEKIT_GROUP="$LIFEKIT_USER" bash "$REPO_DIR/scripts/admin-group/ensure-admin-group.sh"

# ─── Host firewall (nftables) ─────────────────────────────────────────────────
# One nftables table, inet lifekit, loaded at boot by lifekit-firewall.service
# (scripts/host-firewall.sh, ruleset in scripts/firewall/lifekit-firewall.nft):
# input policy drop with the tailnet, Tailscale's WireGuard port, tcp/80+443
# for the edge and essential ICMP open, so SSH is tailnet-only from here on;
# published container ports answer only loopback, the tailnet and the edge
# bridge. It never flushes the ruleset Docker and tailscaled share. This SSH
# session survives as an established flow; reconnect over the tailnet. On a
# box already in service, cut over with the timed-rollback sequence in
# docs/runbook.md "Host firewall (nftables)" instead of re-running this.
# (It replaces the UFW setup an earlier version of this script did; ufw stays
# off, and the script's --check flags it when active.)

say "Configuring the host firewall (tailnet-only SSH)"
bash "$REPO_DIR/scripts/host-firewall.sh"

# (The lifekit-dashboard auto-redeploy timer was retired 2026-08-16 — the
# dashboard deploys from its own repo's workflow now; ecosystem decoupling
# slice 2. Removal from an already-bootstrapped host:
#   systemctl disable --now lifekit-dashboard-redeploy.timer
#   rm -f /etc/systemd/system/lifekit-dashboard-redeploy.{timer,service} \
#         /usr/local/bin/lifekit-dashboard-redeploy.sh && systemctl daemon-reload)

# ─── Docker builder cache GC cap ──────────────────────────────────────────────
# Caps BuildKit's on-box build cache at the daemon level instead of a periodic
# prune job (postmortem: 179 GB of unbounded build cache from on-box GHA
# runner builds). Only writes /etc/docker/daemon.json — it never restarts
# dockerd, so it's safe to run against an already-running Docker. Applying the
# change is a deliberate operator sequence in this order: write the file,
# `systemctl reload docker`, confirm `docker info` reports live restore
# enabled, and only then `systemctl restart docker` — restarting before
# live-restore is live stops every container on the box. The notice the script
# prints and docs/runbook.md "Applying the Docker builder cache cap
# (daemon.json)" carry the full sequence. On a live box this block is the only
# writer of the cap:
# deploy.sh runs the same script with --check and only reports whether the
# running daemon enforces the repository value.

say "Configuring Docker builder cache GC cap"
bash "$REPO_DIR/scripts/docker-builder-gc.sh"

# ─── /tmp scratch policy ───────────────────────────────────────────────────────
# Masks the distro default tmpfs-on-/tmp mount unit, turns off age-only
# systemd-tmpfiles cleanup of /tmp, and enables a daily sweep that retires
# abandoned scratch only when nothing holds it (scripts/tmp-scratch-policy.sh).
# It never unmounts a live /tmp, so it's safe to run against an already-booted
# box; the mask takes effect at next boot, and moving a live tmpfs /tmp onto
# disk now is a deliberate operator sequence, see docs/runbook.md "Moving /tmp
# off RAM (agent scratch)". deploy.sh runs the same script with --check and
# only reports whether the running box has converged.

say "Configuring /tmp scratch policy"
bash "$REPO_DIR/scripts/tmp-scratch-policy.sh"

# ─── Docker image + build-cache prune ──────────────────────────────────────────
# Installs a nightly timer that prunes images and build cache unused for 14
# days, keeping rollback-labelled images, plus anonymous volumes
# (scripts/docker-prune-policy.sh). It only writes units and enables the
# timer; it never prunes at bootstrap and never touches dockerd. deploy.sh runs
# the same script with --check and only reports whether the box has converged.

say "Configuring Docker image + build-cache prune timer"
bash "$REPO_DIR/scripts/docker-prune-policy.sh"

# ─── openclaw-config sync timer ───────────────────────────────────────────────

say "Installing openclaw-config sync script + systemd units"
bash "$REPO_DIR/scripts/sync/install-config-sync.sh"

# ─── memory-vault sync timer ──────────────────────────────────────────────────
# Every 15 minutes, commits the /srv/memory vault, rebases onto its GitHub
# remote and pushes (scripts/sync/memory-sync.sh). Needs the vault clone and
# lifekit's push credentials in place; a tick that cannot sync leaves
# /srv/memory/.sync-failed (docs/runbook.md "Memory-vault sync").

say "Installing memory-vault sync script + systemd units"
bash "$REPO_DIR/scripts/sync/install-memory-sync.sh"

# ─── lifekit Claude Code home ─────────────────────────────────────────────────
# Converges /home/lifekit/.claude (the gateway's ~/.claude) on the vault
# harness: auto-memory off, the vault's SessionStart hooks, the CLAUDE.md
# pointer (scripts/claude-home/install-claude-home.sh). deploy.sh re-runs it on
# every deploy.

say "Configuring the lifekit Claude Code home"
sudo -u "$LIFEKIT_USER" env LIFEKIT_CLAUDE_HOME="/home/$LIFEKIT_USER/.claude" \
  bash "$REPO_DIR/scripts/claude-home/install-claude-home.sh"

# ─── Inbound media prune timer ────────────────────────────────────────────────
# Daily, deletes OpenClaw inbound media (voice notes, photos) older than 7 days.

say "Installing media-prune script + systemd units"
LIFEKIT_USER="$LIFEKIT_USER" bash "$REPO_DIR/scripts/media-prune/install-media-prune.sh"

# ─── alert-inbox timer ────────────────────────────────────────────────────────
# Every 5 minutes, turns firing Grafana rule transitions into agent-inbox notes
# (scripts/alert-inbox/README.md). Needs FM_INBOX_BIN (and FM_INBOX_HOME) in the
# bootstrap environment; without them the installer skips and says so.

say "Installing alert-inbox poller + systemd units"
ADMIN_USER="$ADMIN_USER" bash "$REPO_DIR/scripts/alert-inbox/install-alert-inbox.sh"

# ─── runtime-state rotation timer ─────────────────────────────────────────────
# Monthly rotation of runtime state, no LLM: logrotate for the .jsonl logs, the
# morning brief's inbox under /var/lib/lifekit/morning-brief, and the OpenClaw
# agent trajectories (scripts/rotate/rotate-state.py). The vault rotates its
# own pages. Runtime state -> /var/lib/lifekit/rotation.

say "Installing runtime-state rotation script + systemd units"
LIFEKIT_USER="$LIFEKIT_USER" bash "$REPO_DIR/scripts/rotate/install-memory-rotate.sh"

# ─── Claude quota gauge timer ─────────────────────────────────────────────────
# Every 5 minutes, write the shared Claude account's remaining quota per window
# (quota-axi --json) into node-exporter's textfile collector directory; Grafana's
# claude-quota-* rules alert on it. Runs as ADMIN_USER because that account holds
# the Claude credentials and the nvm-installed quota-axi. The directory must be
# owned by that account and world-readable (node-exporter reads it as nobody).

say "Installing Claude quota gauge script + systemd units"
install -d -o "$ADMIN_USER" -g "$ADMIN_USER" -m 755 /var/lib/node_exporter/textfile
install -m 755 "$REPO_DIR/scripts/quota-gauge/claude-quota-gauge.sh" \
  /usr/local/bin/claude-quota-gauge.sh
sed "s/__ADMIN_USER__/${ADMIN_USER}/" \
  "$REPO_DIR/scripts/quota-gauge/claude-quota-gauge.service" \
  > /etc/systemd/system/claude-quota-gauge.service
install -m 644 "$REPO_DIR/scripts/quota-gauge/claude-quota-gauge.timer" \
  /etc/systemd/system/claude-quota-gauge.timer
systemctl daemon-reload
systemctl enable --now claude-quota-gauge.timer

# Hourly sibling: each consumer's imputed share of the account's weekly usage
# (scripts/quota-share) into claude_quota_share.prom. It reads the checkout at
# /srv/lifekit-stack, which deploy.sh keeps current.
install -m 755 "$REPO_DIR/scripts/quota-gauge/claude-quota-share-gauge.sh" \
  /usr/local/bin/claude-quota-share-gauge.sh
sed "s/__ADMIN_USER__/${ADMIN_USER}/" \
  "$REPO_DIR/scripts/quota-gauge/claude-quota-share-gauge.service" \
  > /etc/systemd/system/claude-quota-share-gauge.service
install -m 644 "$REPO_DIR/scripts/quota-gauge/claude-quota-share-gauge.timer" \
  /etc/systemd/system/claude-quota-share-gauge.timer
systemctl daemon-reload
systemctl enable --now claude-quota-share-gauge.timer

# ─── Host gauge timers (host-group memory, /tmp usage, unit state, releases) ──
# Same shape as the quota gauge, every 5 minutes into the same textfile
# directory. host-group-gauge reports RAM and swap for the operator sessions,
# CI runners and OS groups of docs/resource-budget.md; tmp-usage-gauge reports
# /tmp size and free bytes (it used to be an operator crontab line);
# unit-gauge reports active/failed state of the CI runners, tailscaled, the
# other allowlisted host services, the lifekit timers and the sync and
# rotation timers; lifekit-release-gauge
# reports a Weekly Release run that left its release PR unmerged, read with
# ADMIN_USER's gh login. lifekit-ledger-drift
# reports files in the finance agent's auto-memory dir or outside its workspace
# allowlist (docs/runbook.md "Ledger finance drift").

say "Installing host gauge scripts + systemd units"
ADMIN_USER="$ADMIN_USER" bash "$REPO_DIR/scripts/host-gauge/install-host-gauges.sh"

# ─── Fleet publisher timer ────────────────────────────────────────────────────
# Every minute, merge the fleet homes' home-summary.json (with each open
# decision's Lavish board URL joined in) into /var/lib/lifekit-fleet for the
# dashboard, and write fleet metrics into the textfile directory. Skipped
# unless FM_HOMES (or FM_HOME) names the fleet homes; see scripts/fleet-publisher/.

say "Installing fleet publisher script + systemd units"
ADMIN_USER="$ADMIN_USER" FM_HOME="${FM_HOME:-}" FM_HOMES="${FM_HOMES:-}" bash "$REPO_DIR/scripts/fleet-publisher/install-fleet-publisher.sh"

# ─── Reply pusher ─────────────────────────────────────────────────────────────
# When firstmate replies to one of the owner's notes sent through Kit, push an
# identifiers-only turn to Kit's inbound hook so Kit says the reply at once. A
# .path unit watches each home's reply drop and starts a oneshot pusher that
# keeps a cursor and an ids-only outbox. Skipped unless FM_HOMES (or FM_HOME)
# names the fleet homes; see scripts/reply-pusher/ and docs/runbook.md "Reply pusher".

say "Installing reply pusher script + systemd units"
ADMIN_USER="$ADMIN_USER" FM_HOME="${FM_HOME:-}" FM_HOMES="${FM_HOMES:-}" bash "$REPO_DIR/scripts/reply-pusher/install-reply-pusher.sh"

# ─── Vault door ───────────────────────────────────────────────────────────────
# ChatGPT reads and writes the memory vault, nothing else. A 5-minute timer
# turns each `chatgpt:` note it adds to the vault's inbox.md into one held proposal in the main firstmate
# home's captain inbox. Skipped unless FM_HOME names the main fleet home; see
# scripts/vault-door/ and docs/runbook.md "Vault door".

say "Installing vault door script + systemd units"
ADMIN_USER="$ADMIN_USER" FM_HOME="${FM_HOME:-}" bash "$REPO_DIR/scripts/vault-door/install-vault-door.sh"

# ─── Intake to vault ──────────────────────────────────────────────────────────
# Hourly, files each accepted video-eval report into the memory vault: one
# source page (report + transcript), its index line and one log line, through
# the vault's own bin/ gates. Skipped while there is no vault clone; see
# scripts/intake-to-vault/ and docs/runbook.md "Intake to vault".

say "Installing intake-to-vault script + systemd units"
bash "$REPO_DIR/scripts/intake-to-vault/install-intake-to-vault.sh"

# ─── Weekly vault audit ───────────────────────────────────────────────────────
# Sunday 03:30 London, runs the vault's bin/audit.sh --rotate --log through
# scripts/memory-audit/ and tells the owner through notify-relay. Replaces the
# OpenClaw cron memory_vault_audit; skipped while there is no vault clone. See
# docs/runbook.md "Weekly vault audit (host timer)".

say "Installing vault-audit systemd units"
bash "$REPO_DIR/scripts/memory-audit/install-vault-audit.sh"

# ─── Identity database dump timer ─────────────────────────────────────────────
# Nightly pg_dumpall of the identity provider's Postgres (compose project
# identity) into /srv/openclaw/backups/identity, newest 14 kept. A no-op until
# the identity project is deployed; see scripts/identity-backup/.

say "Installing identity backup script + systemd units"
LIFEKIT_USER="$LIFEKIT_USER" bash "$REPO_DIR/scripts/identity-backup/install-identity-backup.sh"

# ─── Off-box backup timers ────────────────────────────────────────────────────
# Nightly, as the deploy account: the identity dumps, a backstage pg_dump, the
# OpenClaw secret key and runtime state, age-encrypted to the captain's key and
# streamed to Cloudflare R2; a monthly restore check reports through
# notify-relay. age and zstd come from apt; rclone is a pinned,
# sha256-checked download from rclone.org. Both log "not configured" and exit 0
# until the OFFBOX_BACKUP_* values are in the env file; see
# scripts/offbox-backup/ and docs/runbook.md "Off-box backup (R2)".

say "Installing off-box backup systemd units"
LIFEKIT_USER="$LIFEKIT_USER" bash "$REPO_DIR/scripts/offbox-backup/install-offbox-backup.sh"

# ─── Ledger persona drift check timer ─────────────────────────────────────────
# Daily, as the deploy account: compare the finance agent's live AGENTS.md with
# finance-sentry's persona at the pin and alert through notify-relay when they
# differ; a failing check is reported by the unit gauge. Runs from the
# checkout. Units are installed but the timer is left disabled: enabling it is
# an operator step after the PIN is current; see scripts/ledger-persona/ and
# docs/runbook.md "Ledger persona drift alert".

say "Installing Ledger persona drift check systemd units"
LIFEKIT_USER="$LIFEKIT_USER" bash "$REPO_DIR/scripts/ledger-persona/install-ledger-persona-check.sh"

# ─── GitHub Actions self-hosted runner ────────────────────────────────────────

if [[ -n "$RUNNER_REG_TOKEN" ]]; then
  if systemctl list-units --type=service --no-pager 2>/dev/null | grep -q '^actions.runner.'; then
    say "GitHub Actions runner already installed; skipping (use sudo ./svc.sh uninstall to redo)"
  else
    say "Installing GitHub Actions self-hosted runner $RUNNER_NAME (v$RUNNER_VERSION)"
    mkdir -p "$RUNNER_DIR"
    chown "$LIFEKIT_USER:$LIFEKIT_USER" "$RUNNER_DIR"
    tarball="actions-runner-linux-arm64-${RUNNER_VERSION}.tar.gz"
    if [[ ! -f "$RUNNER_DIR/$tarball" ]]; then
      sudo -u "$LIFEKIT_USER" curl -fsSL \
        -o "$RUNNER_DIR/$tarball" \
        "https://github.com/actions/runner/releases/download/v${RUNNER_VERSION}/${tarball}"
    fi
    if [[ ! -x "$RUNNER_DIR/config.sh" ]]; then
      sudo -u "$LIFEKIT_USER" tar -C "$RUNNER_DIR" -xzf "$RUNNER_DIR/$tarball"
    fi
    # libicu76 etc. — bundled .NET runtime needs them.
    bash "$RUNNER_DIR/bin/installdependencies.sh"
    sudo -u "$LIFEKIT_USER" bash -c "cd '$RUNNER_DIR' && ./config.sh \
      --url '$RUNNER_REPO_URL' \
      --token '$RUNNER_REG_TOKEN' \
      --name '$RUNNER_NAME' \
      --labels '$RUNNER_LABELS' \
      --work _work \
      --unattended --replace"
    ( cd "$RUNNER_DIR" && ./svc.sh install "$LIFEKIT_USER" && ./svc.sh start )
  fi
else
  say "RUNNER_REG_TOKEN not set; skipping Actions runner install (fetch a token with: gh api -X POST /repos/<owner>/<repo>/actions/runners/registration-token --jq .token, then re-run this script)"
fi

# ─── Runner restart drop-ins ──────────────────────────────────────────────────
# svc.sh installs the runner units with Restart=no; give each a
# Restart=on-failure drop-in so a crashed runner comes back.

say "Installing Restart=on-failure drop-ins for Actions runner units"
bash "$REPO_DIR/scripts/runner-restart/install-runner-restart.sh"

# ─── Done ─────────────────────────────────────────────────────────────────────

say "Host bootstrap complete."
cat <<EOF

Next steps:
  1. Restore the captain's age key onto the host, as $LIFEKIT_USER
     (~/.config/sops/age/keys.txt, from KeePassXC), then on the host render
     the secrets: sudo bash scripts/secrets/render-stack-env.sh
  2. Optional: copy your private workspace skills onto the host:
       rsync -a ~/.openclaw/workspace/skills/ $LIFEKIT_USER@$TAILSCALE_HOSTNAME:/srv/openclaw/workspace/skills/
  3. Run the deploy script (on the host, as $LIFEKIT_USER):
       cd $REPO_DIR && ./scripts/deploy.sh
  4. rsync your ~/memory/ data:
       rsync -a ~/memory/ $LIFEKIT_USER@$TAILSCALE_HOSTNAME:/srv/memory/

EOF
