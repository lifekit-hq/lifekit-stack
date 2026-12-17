# Extends upstream OpenClaw with ffmpeg + openai-whisper for voice transcription.
# Without this, OpenClaw's tools.media.audio config has nothing to shell out to
# and Telegram voice notes silently fail to transcribe.
#
# The OpenClaw version is THIS tag and nothing else. It is a literal (no ARG,
# no compose build-arg), so the bump is a reviewed edit of this line: a PR that
# the rehearsal and CI check, then the main-push deploy job ships. Dependabot
# does not open these bumps (its docker updater is off for this image, see
# docs/runbook.md "Updating OpenClaw"). Do not layer `npm i -g openclaw@x` on top:
# that hid a stale `:latest` base (cached June 2026 while the pin said 6.11)
# and left node/native deps at whatever the old base carried.
#
# In-container `openclaw update` (and the dashboard's "Update now") is the
# wrong surface here on purpose: the image is the unit of deployment, and
# anything installed inside a running container is gone on the next recreate.
FROM ghcr.io/openclaw/openclaw:2026.12.14

USER root

# Enforce pipefail in any RUN that pipes commands (hadolint DL4006).
SHELL ["/bin/bash", "-o", "pipefail", "-c"]

RUN apt-get update && apt-get install -y --no-install-recommends \
        ffmpeg \
        git \
        jq \
        python3 \
        python3-venv \
        make \
        g++ \
    && rm -rf /var/lib/apt/lists/*

# Isolated venv keeps us out of PEP 668 territory and away from any
# system-python conflicts inside the upstream image.
# torch comes from the CPU-only wheel index: PyPI's aarch64 wheel is the CUDA
# build and drags in ~4 GB of nvidia-*/triton libraries that can never run on a
# GPU-less host. Whisper already executes on CPU, so behaviour is unchanged.
# Installed first and pinned so openai-whisper finds its torch requirement
# already satisfied and does not pull the CUDA build back in.
RUN python3 -m venv /opt/whisper \
    && /opt/whisper/bin/pip install --no-cache-dir --upgrade pip \
    && /opt/whisper/bin/pip install --no-cache-dir \
        --index-url https://download.pytorch.org/whl/cpu torch==2.14.0 \
    && /opt/whisper/bin/pip install --no-cache-dir openai-whisper \
    && ln -s /opt/whisper/bin/whisper /usr/local/bin/whisper

# Pre-fetch the `base` model into the runtime user's cache so first
# invocation is instant and works without network. Mirrors PC config.
RUN mkdir -p /home/node/.cache \
    && XDG_CACHE_HOME=/home/node/.cache /opt/whisper/bin/python -c "import whisper; whisper.load_model('base')" \
    && chown -R node:node /home/node/.cache

# Video transcription wrapper: ffmpeg strips audio → whisper transcribes.
# Used by tools.media.video CLI fallback since Claude Pro doesn't cover
# video understanding (matrix is Google/Qwen/Moonshot only).
COPY video-transcribe /usr/local/bin/video-transcribe
RUN chmod 0755 /usr/local/bin/video-transcribe

# gh CLI for the agents' GitHub reads. It is signed in only through the wrapper
# installed over /usr/bin/gh further down (gh-app-token.sh).
RUN apt-get update && apt-get install -y --no-install-recommends \
        curl ca-certificates gnupg \
    && mkdir -p /etc/apt/keyrings \
    && curl -fsSL https://cli.github.com/packages/githubcli-archive-keyring.gpg \
        | gpg --dearmor -o /etc/apt/keyrings/githubcli-archive-keyring.gpg \
    && chmod go+r /etc/apt/keyrings/githubcli-archive-keyring.gpg \
    && echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/githubcli-archive-keyring.gpg] https://cli.github.com/packages stable main" \
        > /etc/apt/sources.list.d/github-cli.list \
    && apt-get update && apt-get install -y --no-install-recommends gh \
    && rm -rf /var/lib/apt/lists/*

# Chromium for the gateway's own browser tool (`openclaw browser`, the
# capability gauge's browser-vps row). OpenClaw finds /usr/bin/chromium on its
# own, so no browser.executablePath is set. Debian's package rather than the
# upstream `-browser` image or a Playwright download: about 130 MiB to fetch
# where the `-browser` tag adds about 480 MiB compressed, and it comes from
# Debian's security archive, so every rebuild of this layer (each FROM bump)
# picks up Chromium's security releases. The container drops every
# capability, so Chromium cannot set up its own sandbox: platform.patch.json
# sets browser.noSandbox.
RUN apt-get update && apt-get install -y --no-install-recommends chromium \
    && rm -rf /var/lib/apt/lists/*

# The life-state CLI stays entrypoint-installed on every
# container start (compose/openclaw/docker-compose.yml): it is a host checkout
# rsync'd under the workspace, not present in the build context, so there is
# nothing for the image to bake. This profile.d entry puts the persisted npm-global bin dir
# on the login-shell PATH — Codex runs tool commands via `bash -lc` (login
# shell), whose PATH is rebuilt from /etc/profile and drops the image ENV PATH,
# so the linked CLIs would otherwise be "command not found" under the Codex
# runtime — durable across recreates/rebuilds.
RUN printf 'export PATH="/home/node/.npm-global/bin:$PATH"\n' > /etc/profile.d/zz-skill-clis.sh \
    && chmod 0644 /etc/profile.d/zz-skill-clis.sh

# Secrets (docs/secrets.md): the gateway resolves its Telegram bot tokens from
# secrets/lifekit-gateway.env.sops through an exec SecretRef provider. sops is
# pinned + checksum-verified by install-sops.sh (the one home of that pin;
# Dependabot does not track it - bump the script). The resolver must pass
# OpenClaw's exec trust check: an absolute, non-symlink path, not group- or
# world-writable, and owned by the gateway uid (node). The directory stays
# root-owned so the file cannot be swapped from inside the container; the age
# key and the encrypted file are bind-mounted read-only by compose.
COPY install-sops.sh /tmp/install-sops.sh
RUN bash /tmp/install-sops.sh /usr/local/bin && rm -f /tmp/install-sops.sh
COPY --chown=node:node --chmod=0500 sops-resolver.py /opt/lifekit-secrets/sops-resolver.py

# Claude Code auto-memory stays off for every agent session in this image
# (gateway and openclaw-cli). The user settings install-claude-home.sh writes
# say the same, but a workspace .claude/settings*.json - which an agent can
# write - outranks them; managed settings outrank every other source, and this
# root-owned copy cannot be changed from inside the container. Finance facts
# live only in finance-sentry, so Ledger must have nowhere of its own to keep
# them (docs/openclaw-agent-design.md "Finance data and Ledger").
# BuildKit applies COPY --chmod to the parent dir it creates too (0644 = no
# search bit, nobody can open it), so create the dir 0755 first.
RUN install -d -m 0755 /etc/claude-code
COPY --chmod=0644 managed-settings.json /etc/claude-code/managed-settings.json

USER node

# Fail the build if the node user cannot read the managed settings.
RUN test -r /etc/claude-code/managed-settings.json

# Fail the build if the node user cannot render a page with that Chromium, the
# way OpenClaw launches it (headless, no sandbox): a missing shared library or
# a dropped package fails here instead of at the first browser call. A data:
# URL, so the check needs no network. The output is captured before the match
# because `chromium | grep -q` under pipefail fails when grep exits first.
RUN dom="$(chromium --headless --no-sandbox --disable-gpu --disable-dev-shm-usage \
        --dump-dom 'data:text/html,<p>lifekit-browser-check</p>' 2>/dev/null)" \
    && grep -qF '<p>lifekit-browser-check</p>' <<<"${dom}"

# Agent CLIs (claude-code, clawhub, summarize)
# are npm-published, so unlike the other skill CLIs above they ARE baked into
# the image: their top-level versions are pinned in package.json here and installed globally at build
# time, so a fresh recreate no longer depends on the npm registry being
# reachable or installs whatever version happened to be current
# (lifekit-stack#146). Only those top-level versions are pinned; their
# transitive dependency trees resolve from the registry during the build, so
# the built image is fixed but the build itself is not bit-for-bit
# reproducible. The pinned versions are read back out of package.json and
# installed by name@version, straight from the registry. That registry install,
# not a local-folder one, is required: claude-code's package.json carries a
# publish-guard `prepare` script that npm also runs for any from-source
# install (a local directory, or a tarball made with `npm pack` from one) and
# fails outside Anthropic's own release pipeline; a plain registry install of
# an already-published tarball only runs `install`/`postinstall`, which is
# what --allow-scripts gates. claude-code needs --allow-scripts because that
# postinstall fetches the platform-native binary (npm >= 12 blocks install
# scripts by default); without it the CLI installs but every invocation fails
# with "claude native binary not installed" (observed 2026-09-13 at container
# start, same failure mode this build-time install now avoids). Version bumps
# ride Dependabot's npm ecosystem on this directory (.github/dependabot.yml),
# the same systemic route the OpenClaw base tag above uses, rather than
# hand-pinned versions in this RUN line.
ENV NPM_CONFIG_PREFIX=/home/node/.npm-global
ENV PATH="/home/node/.npm-global/bin:${PATH}"
COPY --chown=node:node package.json /home/node/.npm-global-src/
# V8 compile cache for the gateway's Node (NODE_COMPILE_CACHE in the compose
# env): the node user creates it here so startup does not recompile.
RUN mkdir -p /var/tmp/openclaw-compile-cache

RUN mkdir -p /home/node/.npm-global \
    && cd /home/node/.npm-global-src \
    && CLAUDE_CODE_VERSION="$(node -p "require('./package.json').dependencies['@anthropic-ai/claude-code']")" \
    && CLAWHUB_VERSION="$(node -p "require('./package.json').dependencies['clawhub']")" \
    && SUMMARIZE_VERSION="$(node -p "require('./package.json').dependencies['@steipete/summarize']")" \
    && npm install --global --no-save \
        --allow-scripts=@anthropic-ai/claude-code \
        "@anthropic-ai/claude-code@${CLAUDE_CODE_VERSION}" \
        "clawhub@${CLAWHUB_VERSION}" \
        "@steipete/summarize@${SUMMARIZE_VERSION}" \
    && npm cache clean --force \
    && cd /home/node \
    && rm -rf /home/node/.npm-global-src

# Claude Code runs on the one-year setup token, not the interactive login
# (issue 781, docs/secrets-runbook.md "Claude service token"): `claude` is
# claude-token-wrapper.py, which puts CLAUDE_OAUTH_TOKEN from the SOPS resolver
# into CLAUDE_CODE_OAUTH_TOKEN for the Claude Code process only and execs the
# real binary. It sits inside the claude-code package tree on purpose: OpenClaw
# binds a scheduled run to the realpath of `claude` and only accepts a script
# that lives in the @anthropic-ai/claude-code package (a "package-tree"
# runtime artifact); a wrapper elsewhere fails those runs with "executable
# cannot be bound to one durable absolute owner". The build check runs without
# the secret mounts, so the wrapper says the token is unavailable and falls
# through to the binary; the test is that it reaches it.
COPY --chown=node:node --chmod=0755 claude-token-wrapper.py \
    /home/node/.npm-global/lib/node_modules/@anthropic-ai/claude-code/bin/lifekit-claude
RUN ln -sfn ../lib/node_modules/@anthropic-ai/claude-code/bin/lifekit-claude \
        /home/node/.npm-global/bin/claude \
    && claude --version 2>/dev/null | grep -q 'Claude Code'

# Kit's web search is Claude Code's WebSearch (issue 1034), and Kit's file
# tools are confined to its workspace (tools.fs.workspaceOnly, issue 1096).
# This OpenClaw drops every kept Claude Code tool, WebSearch included, on a
# confined agent's turns, so Kit had no web search. keep-native-websearch.py
# edits the built code so a confined turn keeps WebSearch alone; it fails the
# build when an OpenClaw bump moved that code, and the bump then re-ports or
# drops it (docs/runbook.md "Claude WebSearch on workspace-confined agents").
USER root
COPY keep-native-websearch.py /tmp/keep-native-websearch.py
RUN python3 /tmp/keep-native-websearch.py /app/dist && rm -f /tmp/keep-native-websearch.py
USER node

# `gh` reads its token from the read-only App token file on each call
# (gh-app-token.sh, issue 935). The package's binary is diverted rather than
# overwritten, so dpkg keeps owning it, and /usr/bin/gh itself is the wrapper,
# so a caller that names the absolute path gets the token too.
USER root
RUN mkdir /usr/lib/lifekit-gh \
    && dpkg-divert --local --rename --divert /usr/lib/lifekit-gh/gh --add /usr/bin/gh
COPY --chmod=0755 gh-app-token.sh /usr/bin/gh
USER node
RUN gh --version | grep -q '^gh version'

# Keep label for scripts/docker-prune-policy.sh: deploy.sh retags the image that
# ran the previous version as lifekit-openclaw:prev, and `docker image prune
# -a` would delete it (no container uses it). Metadata only, so no layer
# re-runs; the value is the one in scripts/docker-prune-policy.sh.
LABEL lifekit.keep="rollback"
