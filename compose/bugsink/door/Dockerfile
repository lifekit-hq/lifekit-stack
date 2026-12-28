# error-door - Bugsink's webhook in, one Infinitary Inbox note out
# (docs/runbook.md, "Error tracker and its door"). Standard library only; no
# secret in the image (the relay key comes from a read-only mount, the canary's
# DSN from the env).

FROM python:3.13-slim-trixie

# hadolint ignore=DL3008
RUN apt-get update \
    && apt-get install -y --no-install-recommends openssh-client \
    && rm -rf /var/lib/apt/lists/*

# ssh refuses to run as a uid with no passwd entry ("No user exists for uid").
RUN useradd --uid 1000 --no-create-home --home-dir /tmp --shell /usr/sbin/nologin door

WORKDIR /app
COPY error_door.py /app/error_door.py

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    ERRORS_DOOR_PORT=8100 \
    HOME=/tmp

EXPOSE 8100

USER 1000:1000
CMD ["python", "/app/error_door.py"]
