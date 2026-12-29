# memory-mcp - the chat apps' one door into Infinitary (docs/runbook.md,
# "memory-mcp (the chat apps' connector)"). Three MCP tools over streamable
# HTTP; no secret in the image (the bearer comes from the env, the relay key
# from a read-only mount).
#
# openssh-client sends the note to the host's kit-relay forced command; the
# gate in front of the MCP app is the one learn-mcp uses (the compose file's
# `gate` build context).

FROM python:3.13-slim-trixie

# hadolint ignore=DL3008
RUN apt-get update \
    && apt-get install -y --no-install-recommends openssh-client \
    && rm -rf /var/lib/apt/lists/*

# ssh refuses to run as a uid with no passwd entry ("No user exists for uid").
RUN useradd --uid 1000 --no-create-home --home-dir /tmp --shell /usr/sbin/nologin memory

WORKDIR /app
COPY requirements.txt /app/requirements.txt
RUN pip install --no-cache-dir -r /app/requirements.txt

COPY --from=gate gate.py /app/gate.py
COPY --from=errors errors_report.py /app/errors_report.py
COPY memory_server.py vault.py /app/

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    MEMORY_MCP_PORT=8098 \
    HOME=/tmp

EXPOSE 8098

# uid 1000 owns the relay key directory (scripts/mcp-relay/install-mcp-relay.sh).
USER 1000:1000
CMD ["python", "/app/memory_server.py"]
