# The signed-in browser (docs/runbook.md, "The signed-in browser"): OpenClaw's own
# sandbox browser recipe (scripts/docker/sandbox/Dockerfile.browser and
# scripts/sandbox-browser-entrypoint.sh) at the tag the gateway runs, with the
# fixes in entrypoint.patch. The recipe is fetched at build and held to the
# entrypoint's checksum, so a tag whose script changed fails the build instead of
# running a script nobody read. A gateway bump in ../../openclaw-gateway/Dockerfile
# moves OPENCLAW_TAG and ENTRYPOINT_SHA256 with it (test_kit_browser.py holds the tag).
ARG OPENCLAW_TAG=v2026.12.14
ARG ENTRYPOINT_SHA256=a796bf7dcc495a9c5bf72b1d36c322b6f246ec175e04ccb87d81de87d28e5e06

FROM debian:trixie-slim@sha256:a29215f6a35e51e22adffa17f89e9d2ef06214e64a2bad10d765c46aea49f11f AS recipe
ARG OPENCLAW_TAG
ARG ENTRYPOINT_SHA256
SHELL ["/bin/bash", "-o", "pipefail", "-c"]
# hadolint ignore=DL3008
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates curl patch \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /recipe
COPY entrypoint.patch .
RUN curl -fsSL -o sandbox-browser-entrypoint.sh \
        "https://raw.githubusercontent.com/openclaw/openclaw/${OPENCLAW_TAG}/scripts/sandbox-browser-entrypoint.sh" \
    && echo "${ENTRYPOINT_SHA256}  sandbox-browser-entrypoint.sh" | sha256sum -c - \
    && patch --fuzz=0 -p0 < entrypoint.patch \
    && bash -n sandbox-browser-entrypoint.sh \
    && ! grep -q -e '--no-zygote' sandbox-browser-entrypoint.sh

FROM debian:trixie-slim@sha256:a29215f6a35e51e22adffa17f89e9d2ef06214e64a2bad10d765c46aea49f11f
# Changes weekly (the deploy passes the ISO week), so the apt layer below, and
# with it Chromium and the base packages (apt-get upgrade), is rebuilt at least once a week (scripts/openclaw-browser-checks.sh
# fails an image older than 14 days).
ARG BUILD_WEEK=0
ENV DEBIAN_FRONTEND=noninteractive
LABEL org.openclaw.sandbox-browser.contract="2026-05-12-cdp-relay-auth" \
      lifekit.build-week="${BUILD_WEEK}"

# OpenClaw's package list without noVNC, websockify, git and jq, and with socat
# (the gateway-side forwarder of the screen-sharing port, compose file service
# kit-browser-screen): the profile is signed in through the dashboard's Desktop
# panel over x11vnc.
# hadolint ignore=DL3008
RUN : "build week ${BUILD_WEEK}" \
    && apt-get update \
    && apt-get upgrade -y --no-install-recommends \
    && apt-get install -y --no-install-recommends \
        bash \
        ca-certificates \
        chromium \
        curl \
        fonts-liberation \
        fonts-noto-cjk \
        fonts-noto-color-emoji \
        python3 \
        socat \
        x11vnc \
        xvfb \
    && rm -rf /var/lib/apt/lists/*

# Chromium reads every file here as mandatory policy and no user setting can
# override it: no saved passwords, no card or address autofill, no browser
# account, no sync (docs/runbook.md, "The signed-in browser").
COPY policy.json /etc/chromium/policies/managed/lifekit.json
COPY --from=recipe --chmod=755 /recipe/sandbox-browser-entrypoint.sh /usr/local/bin/openclaw-sandbox-browser

# The home is a tmpfs and the profile a named volume under it (compose file);
# creating both here owned by the user lets Docker copy that ownership into an
# empty volume.
RUN useradd --create-home --shell /bin/bash sandbox \
    && install -d -o sandbox -g sandbox -m 0700 /tmp/openclaw-home /tmp/openclaw-home/.chrome
USER sandbox
WORKDIR /home/sandbox

EXPOSE 9222
CMD ["openclaw-sandbox-browser"]
