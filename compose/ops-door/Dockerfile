# ops-door - the alert door of the fleet store: an Alertmanager-compatible
# webhook becomes an `alert` item per fingerprint (docs/runbook.md "Ops door").
# Node for the receiver, no dependencies; python3 only to run the queue's own
# script (jobq.py, mounted read-only from the installed skill), which stays the
# store's one writer. No credential is baked in or needed.

FROM node:22-trixie-slim

# hadolint ignore=DL3008
RUN apt-get update \
    && apt-get install -y --no-install-recommends python3 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY package.json server.js app.js http.js store.js /app/

ENV OPS_DOOR_PORT=8097 \
    PYTHONDONTWRITEBYTECODE=1

EXPOSE 8097

USER node
CMD ["node", "server.js"]
