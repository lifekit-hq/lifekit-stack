#!/usr/bin/env bash
# install-github-app-mint.sh - install the box-side GitHub App minting step
# (root): the minter and its consumers file under /usr/local/libexec, the App
# ids and key under /srv/lifekit-secrets/github-app (root-only), and a timer
# that refreshes every consumer's token file. Run by hand after the owner has
# created the App (docs/runbook.md "GitHub App tokens"); not part of
# bootstrap-vps.sh, which has no App to install.
#
#   sudo GITHUB_APP_ID=<id> GITHUB_APP_INSTALLATION_ID=<id> \
#     GITHUB_APP_KEY_FILE=<path to the downloaded .pem> \
#     bash /srv/lifekit-stack/scripts/github-app/install-github-app-mint.sh
#
# GITHUB_APP_KEY_FILE unset reads the key from the master file's
# GITHUB_APP_PRIVATE_KEY (base64 of the PEM) with the invoking operator's age
# key, the way render-stack-env.sh finds it. Tests set INSTALL_ROOT (a prefix
# for every installed path; no root, no chown), SYSTEMCTL and SOPS.

set -euo pipefail

INSTALL_ROOT="${INSTALL_ROOT:-}"
SYSTEMCTL="${SYSTEMCTL:-systemctl}"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SECRETS_DIR="$INSTALL_ROOT/srv/lifekit-secrets/github-app"
BIN_DIR="$INSTALL_ROOT/usr/local/libexec/lifekit-github-app"
UNIT_DIR="$INSTALL_ROOT/etc/systemd/system"

if [[ -z "$INSTALL_ROOT" && $EUID -ne 0 ]]; then
  echo "Must run as root (sudo)." >&2
  exit 1
fi
[[ "${GITHUB_APP_ID:-}" =~ ^[0-9]+$ ]] || { echo "GITHUB_APP_ID must be the App's numeric id." >&2; exit 1; }
[[ "${GITHUB_APP_INSTALLATION_ID:-}" =~ ^[0-9]+$ ]] || { echo "GITHUB_APP_INSTALLATION_ID must be the numeric installation id." >&2; exit 1; }

# Stage the key where only root reads it, and prove openssl can sign with it
# before anything is installed or enabled.
stage="$(mktemp -d)"
trap 'rm -rf "$stage"' EXIT
chmod 700 "$stage"
if [[ -n "${GITHUB_APP_KEY_FILE:-}" ]]; then
  [[ -r "$GITHUB_APP_KEY_FILE" ]] || { echo "GITHUB_APP_KEY_FILE is not readable." >&2; exit 1; }
  install -m 600 "$GITHUB_APP_KEY_FILE" "$stage/app-key.pem"
else
  cd "$HERE/../.."
  if [[ -z "${SOPS_AGE_KEY_FILE:-}" && -n "${SUDO_USER:-}" ]]; then
    SOPS_AGE_KEY_FILE="$(getent passwd "$SUDO_USER" | cut -d: -f6)/.config/sops/age/keys.txt"
  fi
  export SOPS_AGE_KEY_FILE="${SOPS_AGE_KEY_FILE:-/root/.config/sops/age/keys.txt}"
  if [[ ! -r "$SOPS_AGE_KEY_FILE" ]]; then
    echo "no operator age key at $SOPS_AGE_KEY_FILE (restore the captain's from KeePassXC, or point SOPS_AGE_KEY_FILE at a key file of the captain's)." >&2
    exit 1
  fi
  # sudo resets PATH, and sops may exist only in the operator's ~/.local/bin.
  SOPS="${SOPS:-$(command -v sops || true)}"
  if [[ -z "$SOPS" && -n "${SUDO_USER:-}" ]]; then
    SOPS="$(getent passwd "$SUDO_USER" | cut -d: -f6)/.local/bin/sops"
  fi
  [[ -x "$SOPS" ]] || { echo "sops not found; pass GITHUB_APP_KEY_FILE instead." >&2; exit 1; }
  "$SOPS" --decrypt --input-type dotenv --output-type dotenv secrets/lifekit.env.sops \
    | sed -n 's/^GITHUB_APP_PRIVATE_KEY=//p' | base64 -d > "$stage/app-key.pem"
  chmod 600 "$stage/app-key.pem"
fi
openssl pkey -in "$stage/app-key.pem" -noout 2>/dev/null \
  || { echo "The App key is not a readable private key; nothing installed." >&2; exit 1; }

install -d -m 755 "$BIN_DIR" "$UNIT_DIR"
# Traverse-only: a consumer must reach tokens/ by path, while the key and ids
# beside it stay 0600.
install -d -m 711 "$SECRETS_DIR"
install -m 600 "$stage/app-key.pem" "$SECRETS_DIR/app-key.pem"
printf 'GITHUB_APP_ID=%s\nGITHUB_APP_INSTALLATION_ID=%s\n' "$GITHUB_APP_ID" "$GITHUB_APP_INSTALLATION_ID" \
  > "$SECRETS_DIR/app.env"
chmod 600 "$SECRETS_DIR/app.env"
install -d -m 755 "$SECRETS_DIR/tokens"
install -m 755 "$HERE/mint.py" "$BIN_DIR/mint.py"
install -m 644 "$HERE/consumers.json" "$BIN_DIR/consumers.json"
install -m 644 "$HERE/lifekit-github-app-mint.service" "$UNIT_DIR/lifekit-github-app-mint.service"
install -m 644 "$HERE/lifekit-github-app-mint.timer" "$UNIT_DIR/lifekit-github-app-mint.timer"

"$SYSTEMCTL" daemon-reload
"$SYSTEMCTL" enable --now lifekit-github-app-mint.timer
# The first tokens now, not 2 minutes after boot or on the timer's next tick.
"$SYSTEMCTL" start lifekit-github-app-mint.service

bash "$HERE/../lib/install-stamp.sh" github-app-mint
