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
# from KeePassXC), run scripts/secrets/render-stack-env.sh to produce one env
# file per compose project in /srv/lifekit-secrets/env/, then run
# ./scripts/deploy.sh and ./scripts/deploy-openclaw.sh.

set -euo pipefail

# ─── Required env ─────────────────────────────────────────────────────────────

: "${TAILSCALE_AUTH_KEY:?set TAILSCALE_AUTH_KEY=tskey-auth-... before running}"
: "${TAILSCALE_HOSTNAME:?set TAILSCALE_HOSTNAME=<name> before running}"

LIFEKIT_USER="${LIFEKIT_USER:-lifekit}"
LIFEKIT_UID="${LIFEKIT_UID:-1000}"
ADMIN_USER="${ADMIN_USER:-denys}"          # the sudo human account that also holds the Claude credentials (docs/stack-reference.md "VPS users")
REPO_URL="${REPO_URL:-https://github.com/lifekit-hq/lifekit-stack.git}"
REPO_BRANCH="${REPO_BRANCH:-main}"
REPO_DIR="${REPO_DIR:-/srv/lifekit-stack}"

# GitHub Actions self-hosted runner — optional. Skip the install block if
# RUNNER_REG_TOKEN is unset (operator can configure manually later).
RUNNER_REG_TOKEN="${RUNNER_REG_TOKEN:-}"
RUNNER_VERSION="${RUNNER_VERSION:-2.334.0}"
RUNNER_NAME="${RUNNER_NAME:-${TAILSCALE_HOSTNAME}-netcup}"
# lifekit-deploy: main's deploy jobs ask for it, so a host with this one runner
# still deploys (docs/runbook.md "Runner lanes" adds the deploy runner).
RUNNER_LABELS="${RUNNER_LABELS:-self-hosted,Linux,ARM64,arm64,lifekit-deploy}"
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
# days, caps build cache at 25 GB, keeps rollback-labelled images, and removes
# anonymous volumes and crew test volumes no container uses
# (scripts/docker-prune-policy.sh). It only writes units and enables the
# timer; it never prunes at bootstrap and never touches dockerd. deploy.sh runs
# the same script with --check and only reports whether the box has converged.

say "Configuring Docker image + build-cache prune timer"
bash "$REPO_DIR/scripts/docker-prune-policy.sh"

# ─── Crew container limits ────────────────────────────────────────────────────
# Installs the lifekit-crew-limits service: it runs `docker update` on every
# container no deployed project owns (crew builds, tests, rehearsals, one-off
# compose runs) the moment it starts, so it runs at CPU weight 20 with at most
# 4 processors, 3 GiB of memory and 1 GiB of swap, keeping any lower limit
# (scripts/crew-limits/install-crew-limits.sh, docs/runbook.md "Crew container
# limits"). It never touches dockerd. deploy.sh runs the same script with --check
# and only reports whether the box has converged.

say "Installing the crew container limits service"
bash "$REPO_DIR/scripts/crew-limits/install-crew-limits.sh"

# ─── Service memory protection ────────────────────────────────────────────────
# A compose memory reservation (the OpenClaw gateway's 3 GiB) is the container's
# cgroup memory.low, which protects nothing while its parent, system.slice, has
# none. This drop-in gives system.slice the sum of the reservations, so the
# kernel reclaims other memory before the gateway's
# (scripts/memory-protection/install-memory-protection.sh, docs/runbook.md
# "Gateway memory protection"). deploy.sh runs it with --report.

say "Installing the service memory protection"
bash "$REPO_DIR/scripts/memory-protection/install-memory-protection.sh"

# ─── memory-vault sync timer ──────────────────────────────────────────────────
# Every 15 minutes, commits the /srv/memory vault, rebases onto its GitHub
# remote and pushes (the vault's own bin/sync.sh). Needs the vault clone and
# lifekit's push credentials in place; a tick that cannot sync leaves
# /srv/memory/.sync-failed (docs/runbook.md "Memory-vault sync").

say "Installing memory-vault sync systemd units"
bash "$REPO_DIR/scripts/sync/install-memory-sync.sh"

# ─── lifekit Claude Code home ─────────────────────────────────────────────────
# Converges /home/lifekit/.claude (the gateway's ~/.claude) on the vault
# harness: auto-memory off, the vault's SessionStart hooks, the CLAUDE.md
# pointer (scripts/claude-home/install-claude-home.sh). deploy-openclaw.sh re-runs
# it on every deploy.

say "Configuring the lifekit Claude Code home"
sudo -u "$LIFEKIT_USER" env LIFEKIT_CLAUDE_HOME="/home/$LIFEKIT_USER/.claude" \
  bash "$REPO_DIR/scripts/claude-home/install-claude-home.sh"

# ─── Inbound media prune timer ────────────────────────────────────────────────
# Daily, deletes OpenClaw inbound media (voice notes, photos) older than 7 days.

say "Installing media-prune script + systemd units"
LIFEKIT_USER="$LIFEKIT_USER" bash "$REPO_DIR/scripts/media-prune/install-media-prune.sh"

# ─── runtime-state rotation timer ─────────────────────────────────────────────
# Monthly rotation of runtime state, no LLM: logrotate for the .jsonl logs and
# deletion of OpenClaw agent trajectories older than 60 days
# (scripts/rotate/memory-rotate.sh). The vault rotates its own pages. Runtime
# state -> /var/lib/lifekit/rotation.

say "Installing runtime-state rotation script + systemd units"
LIFEKIT_USER="$LIFEKIT_USER" bash "$REPO_DIR/scripts/rotate/install-memory-rotate.sh"

# ─── Host gauges (the textfile collector and the other host timers) ──────────
# One collector, lifekit-gauges, every 5 minutes into node-exporter's textfile
# directory as ADMIN_USER (it holds the Claude credentials, the nvm-installed
# quota-axi and the gh login; the directory must be owned by that account and
# world-readable, node-exporter reads it as nobody): host-group memory for the
# docs/resource-budget.md groups, /tmp usage, host unit state, installed
# components behind main, the Claude quota per window, each consumer's hourly
# share of it (scripts/quota-share, read from the checkout at
# /srv/lifekit-stack, which deploy.sh keeps current) and a Weekly Release run
# that left its release PR unmerged. The installer also installs the Ledger
# finance drift check, the OpenClaw spend guard, the Claude auth expiry gauge,
# the readiness probe and the capability gauge (docs/runbook.md
# "Host textfile gauges").

say "Installing host gauge scripts + systemd units"
ADMIN_USER="$ADMIN_USER" bash "$REPO_DIR/scripts/host-gauge/install-host-gauges.sh"

# ─── Infinitary keepalive ─────────────────────────────────────────────────────
# Starts the Infinitary app's own user unit when it is down, turns its boot link
# back on, and restarts it when its local door stays silent, every 2 minutes as
# the admin account. Nothing to do until the app is installed and has written
# its unit. See docs/runbook.md "Infinitary keepalive".

say "Installing the Infinitary keepalive timer"
ADMIN_USER="$ADMIN_USER" bash "$REPO_DIR/scripts/app-watchdog/install-app-watchdog.sh"

# ─── Weekly vault audit ───────────────────────────────────────────────────────
# Sunday 03:30 London, runs the vault's bin/rotate.sh --apply, bin/index.sh and
# bin/report.sh --log through scripts/memory-audit/ and tells the owner through
# notify-relay. Replaces the OpenClaw cron memory_vault_audit; skipped while
# there is no vault clone. See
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
# Nightly, as the deploy account: one backup set, age-encrypted to the captain's
# key and streamed to Cloudflare R2; a monthly restore check reports through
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

# ─── Health declarations check timer ──────────────────────────────────────────
# Daily, as the deploy account: every copy of a value on the vault health page
# (wger plan and routine) still holds it, else one message
# through notify-relay. Units are installed but the timer is left disabled:
# enabling it is an operator step once the page declares the values; see
# scripts/health/ and docs/runbook.md "Health declarations check".

say "Installing health declarations check systemd units"
LIFEKIT_USER="$LIFEKIT_USER" bash "$REPO_DIR/scripts/health/install-health-declarations.sh"

# ─── Kit's vault pages ────────────────────────────────────────────────────────
# As the deploy account, on each save of a page Kit reads and every 5 minutes:
# copy it into the folder the gateway mounts read-only in Kit's workspace and
# check Kit's view; a stale page fails the unit, which the unit gauge reports.
# See scripts/vault-pages/ and docs/runbook.md "Kit's vault pages".

say "Installing Kit's vault pages systemd units"
LIFEKIT_USER="$LIFEKIT_USER" bash "$REPO_DIR/scripts/vault-pages/install-vault-pages.sh"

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
       cd $REPO_DIR && ./scripts/deploy.sh && ./scripts/deploy-openclaw.sh
  4. rsync your ~/memory/ data:
       rsync -a ~/memory/ $LIFEKIT_USER@$TAILSCALE_HOSTNAME:/srv/memory/

EOF
