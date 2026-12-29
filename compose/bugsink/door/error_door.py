"""The error door: Bugsink's custom webhook in, one Infinitary Inbox note out.

Grafana's service-level alerts (docs/runbook.md "Service levels") come in the same way,
at /grafana/<token>: one note err-<service>-slo-<alert>-<start> per alert that starts firing.

Bugsink posts one JSON body per new or returning problem (alert_reason NEW or
REGRESSED, TEST for its Test button). The door keeps names, places and counts,
drops every event value, and sends note err-<project>-<issue>-<reason>[-<n>] through
kit-relay's `errors` sender (docs/runbook.md, "Error tracker and its door").

A note is written to the spool before the webhook is answered, and a sender
thread hands each spooled note to the relay: exit 75 (rate limit, Infinitary
closed) leaves it for the next round, 64 or 65 drops it with a log line. The
Inbox records a request id once, so a repeated webhook or a resend after a
crash sends nothing a second time.

Once a day the door also reports a canary exception to Bugsink's `canary`
project (ERRORS_CANARY_DSN), so one note a day proves the whole path; the
Grafana alert reads error_door_last_note_sent_timestamp_seconds.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
import os
import hmac
import re
import secrets
import subprocess
import threading
import time
import urllib.parse
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

log = logging.getLogger("error-door")

REASONS = {"NEW": "new", "REGRESSED": "regressed", "TEST": "test"}
MAX_BODY = 262144  # a payload holds no event data; this only bounds a hostile caller
MAX_FIELD = 200  # one kept field; a longer value is cut
RETRY_SECONDS = 60
SPOOL_LIMIT = 500  # notes kept waiting; past it the oldest is dropped, loudly

SPOOL = Path(os.environ.get("ERRORS_SPOOL", "/spool"))
SSH = os.environ.get("ERRORS_SSH", "ssh")
SSH_CONFIG = os.environ.get("ERRORS_SSH_CONFIG", "/run/lifekit/errors-relay/ssh_config")

_token = (
    ""  # read once at start: a request never re-keys the door (a 403 for every project)
)
_lock = threading.Lock()
wake = threading.Event()  # a note was spooled: the sender need not wait out its round
_flush_lock = (
    threading.Lock()
)  # one pass at a time: two would send, then unlink, the same note
_counts = {
    "received": 0,
    "ignored": 0,
    "invalid": 0,
    "sent": 0,
    "retry": 0,
    "dropped": 0,
}


def slug(text: str) -> str:
    """A project name as the lowercase word a request id can carry."""
    return re.sub(r"[^a-z0-9]+", "-", str(text).lower()).strip("-")[:40] or "unknown"


def exception_type(payload: dict) -> str:
    """The exception class alone. Bugsink's `title` is the class and the event's
    value ("ValueError: <message>"), and a value can hold an account number or a
    token, so the title is never forwarded."""
    kind = str(payload.get("calculated_type") or "").strip()
    return re.sub(r"[^\w.:<> -]", "", kind)[:80] or "unknown exception"


def flat(value: object, limit: int = MAX_FIELD) -> str:
    """One line: any sender with a DSN sets the culprit, and a line break in it
    would add lines (a false reason, the daily check's line) to a real note."""
    return re.sub(r"\s+", " ", re.sub(r"[\x00-\x1f\x7f]", " ", str(value))).strip()[
        :limit
    ]


def build_note(payload: dict, today: dt.date) -> tuple[str, str] | None:
    """(request id, body) for a webhook payload, or None for a reason the door ignores.

    The Inbox records a request id once, forever, so the id must differ for every
    note that should be seen: the issue's own UUID (a project recreated under the
    same name restarts Bugsink's counter at 1) and, for a regression, the event
    count at the time (an issue can return more than once)."""
    reason = REASONS.get(str(payload.get("alert_reason")))
    if reason is None:
        return None
    project = slug(payload.get("project_name", ""))
    if reason == "test":
        # Bugsink's test payload is always issue 1: the date keeps one test a day apart.
        issue = f"{today:%Y%m%d}"
    else:
        issue = slug(payload["id"])
    rid = f"err-{project}-{issue}-{reason}"
    if reason == "regressed":
        rid += f"-{int(payload.get('digested_event_count') or 0)}"
    kind = exception_type(payload)
    culprit = flat(payload.get("transaction") or "not recorded")
    lines = [
        f"Error tracker: {reason} problem in {project}: {kind}",
        f"project: {project}",
        f"issue: {int(payload['digest_order'])}",
        f"title: {kind}",
        f"culprit: {culprit}",
        f"reason: {reason}",
        f"events: {int(payload.get('digested_event_count') or 0)} seen, "
        f"{int(payload.get('stored_event_count') or 0)} stored",
        f"first seen: {flat(payload.get('first_seen', 'unknown'), 40)}",
        f"last seen: {flat(payload.get('last_seen', 'unknown'), 40)}",
        f"link: {flat(payload.get('url', 'unknown'), 300)}",
    ]
    if reason == "test" or project == "canary":
        lines.insert(
            1, "This is the daily check of the error door; nothing needs fixing."
        )
    return rid, "\n".join(lines) + "\n"


def build_alert_notes(payload: dict) -> list[tuple[str, str]]:
    """(request id, body) for each alert of a Grafana webhook that is firing.

    The id carries the minute the alert began firing, which Grafana keeps through every
    repeat of the same episode: a repeat is a replay in the Inbox, a later episode of the
    same alert is a new note. Resolved alerts make no note (nothing to triage).
    Only labels and the rule's own annotations are kept, never a query value."""
    notes = []
    for alert in payload["alerts"]:
        if alert.get("status") != "firing":
            continue
        labels = alert.get("labels") or {}
        annotations = alert.get("annotations") or {}
        service = slug(labels.get("job") or labels.get("service") or "")
        title = slug(labels.get("alertname") or "")
        started = re.sub(r"\D", "", str(alert.get("startsAt") or ""))[:12]
        if not started:
            raise ValueError("alert has no start time")
        rid = f"err-{service}-slo-{title}-{started}"
        lines = [
            f"Service level alert: {flat(labels.get('alertname') or 'unnamed')} for {service}",
            f"project: {service}",
            f"alert: {title}",
            f"summary: {flat(annotations.get('summary') or 'not recorded')}",
            f"started: {flat(alert.get('startsAt') or 'unknown', 40)}",
            f"what to do: {flat(annotations.get('runbook') or 'docs/runbook.md Alert remedies', 200)}",
        ]
        notes.append((rid, "\n".join(lines) + "\n"))
    return notes


def hook_token() -> str:
    """The secret path segment (read or made once, at start, and then kept) Bugsink's webhook URL carries. Any container on
    lifekit-shared can reach the door; only Bugsink is given the token
    (scripts/errors/add-project.sh reads it from the spool)."""
    global _token
    if _token:
        return _token
    path = SPOOL / "hook-token"
    try:
        token = path.read_text().strip()
    except OSError:
        token = ""
    if not token:
        SPOOL.mkdir(parents=True, exist_ok=True)
        token = secrets.token_urlsafe(24)
        tmp = SPOOL / ".hook-token.tmp"
        tmp.write_text(token)
        tmp.chmod(0o600)
        os.replace(tmp, path)
    _token = token
    return token


def mark_started() -> None:
    """The first start is the alert's floor: a door that has not yet had a note to
    send is not silent for longer than it has existed."""
    marker = SPOOL / "last-sent"
    if not marker.exists():
        SPOOL.mkdir(parents=True, exist_ok=True)
        marker.write_text(str(int(time.time())))


def spool_file(rid: str, prefix: str = "", suffix: str = "") -> str:
    """The path of one spooled note, always directly inside pending/.

    The request id carries Bugsink-supplied text, so the name is flattened and the
    normalised result is checked against the directory before any file call; the check is
    the form CodeQL's path-injection query recognises as a guard.
    """
    base = os.path.normpath(str(SPOOL / "pending"))
    name = prefix + re.sub(r"[^A-Za-z0-9_-]", "-", rid) + suffix
    full = os.path.normpath(os.path.join(base, name))
    if not full.startswith(base + os.sep) or os.sep in full[len(base) + 1 :]:
        raise ValueError(f"spool name leaves the spool: {rid!r}")
    return full


def spool_path(rid: str) -> Path:
    return Path(spool_file(rid))


def spool_note(rid: str, body: str) -> None:
    pending = SPOOL / "pending"
    pending.mkdir(parents=True, exist_ok=True)
    names = sorted(pending.iterdir(), key=lambda p: p.stat().st_mtime)
    for old in names[: max(len(names) + 1 - SPOOL_LIMIT, 0)]:
        log.error("spool over %d notes; dropping %s", SPOOL_LIMIT, old.name)
        old.unlink(missing_ok=True)
        _counts["dropped"] += 1
    tmp = spool_file(rid, prefix=".", suffix=".tmp")
    final = spool_file(rid)
    with open(tmp, "w") as handle:
        handle.write(body)
    os.replace(tmp, final)


def send_one(rid: str, body: str) -> int:
    """The relay's exit code for one note; 75 means ask again later."""
    try:
        run = subprocess.run(
            [SSH, "-F", SSH_CONFIG, "relay", f"note {rid}"],
            input=body.encode(),
            capture_output=True,
            timeout=30,
            check=False,
        )
    except (subprocess.TimeoutExpired, OSError) as error:
        log.warning("relay not reached for %s: %s", rid, type(error).__name__)
        return 75
    if run.returncode != 0:
        reason = run.stderr.decode("utf-8", "replace").strip().splitlines()[-1:] or [
            "no reason"
        ]
        log.warning(
            "relay answered %d for %s: %s", run.returncode, rid, reason[0][:200]
        )
    return run.returncode


def flush() -> None:
    with _flush_lock:
        _flush()


def _flush() -> None:
    """One pass over the spool, oldest first; stops at the first retryable answer."""
    pending = SPOOL / "pending"
    if not pending.is_dir():
        return
    for path in sorted(pending.iterdir(), key=lambda p: p.stat().st_mtime):
        if path.name.startswith("."):
            continue
        code = send_one(path.name, path.read_text())
        if code == 0:
            path.unlink(missing_ok=True)
            (SPOOL / "last-sent").write_text(str(int(time.time())))
            _counts["sent"] += 1
        elif code in (64, 65):
            log.error("relay refused %s with %d; dropped", path.name, code)
            path.unlink(missing_ok=True)
            _counts["dropped"] += 1
        else:
            _counts["retry"] += 1
            return


def sender_loop(stop: threading.Event) -> None:
    while not stop.is_set():
        try:
            flush()
        except (
            Exception
        ):  # keep the loop alive: a spool problem must not stop later notes
            log.exception("flush failed")
        wake.wait(RETRY_SECONDS)
        wake.clear()


def canary_envelope(dsn: str, now: dt.datetime) -> tuple[str, bytes, dict]:
    """The request that reports today's canary exception to Bugsink: one new issue a day."""
    parts = urllib.parse.urlsplit(dsn)
    project = parts.path.strip("/")
    day = f"{now:%Y-%m-%d}"
    event_id = uuid.uuid4().hex
    event = {
        "event_id": event_id,
        "timestamp": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "platform": "python",
        "level": "error",
        "fingerprint": ["daily-canary", day],
        "exception": {"values": [{"type": "DailyCanary", "value": day}]},
        "transaction": "error-door canary",
    }
    body = (
        json.dumps({"event_id": event_id})
        + "\n"
        + json.dumps({"type": "event"})
        + "\n"
        + json.dumps(event)
        + "\n"
    ).encode()
    host = parts.hostname + (f":{parts.port}" if parts.port else "")
    url = f"{parts.scheme}://{host}/api/{project}/envelope/"
    headers = {
        "Content-Type": "application/x-sentry-envelope",
        "X-Sentry-Auth": f"Sentry sentry_version=7, sentry_key={parts.username}, sentry_client=error-door/1",
    }
    return url, body, headers


def canary_due(now: dt.datetime, hour: int) -> bool:
    marker = SPOOL / "canary-last"
    done = marker.read_text().strip() if marker.exists() else ""
    return now.hour >= hour and done != f"{now:%Y-%m-%d}"


def canary_loop(stop: threading.Event, dsn: str, hour: int) -> None:
    while not stop.is_set():
        now = dt.datetime.now(dt.timezone.utc)
        if canary_due(now, hour):
            url, body, headers = canary_envelope(dsn, now)
            try:
                request = urllib.request.Request(
                    url, data=body, headers=headers, method="POST"
                )
                with urllib.request.urlopen(request, timeout=15):
                    pass
                SPOOL.mkdir(parents=True, exist_ok=True)
                (SPOOL / "canary-last").write_text(f"{now:%Y-%m-%d}")
                log.info("canary reported for %s", f"{now:%Y-%m-%d}")
            except OSError as error:
                log.warning("canary not reported: %s", type(error).__name__)
        stop.wait(600)


def last_sent() -> int:
    try:
        return int((SPOOL / "last-sent").read_text())
    except (OSError, ValueError):
        return 0


def metrics_text() -> str:
    pending = SPOOL / "pending"
    waiting = (
        sum(1 for p in pending.iterdir() if not p.name.startswith("."))
        if pending.is_dir()
        else 0
    )
    out = [
        "# HELP error_door_last_note_sent_timestamp_seconds When the relay last took a note, or the door first started if none yet (0: not started).",
        "# TYPE error_door_last_note_sent_timestamp_seconds gauge",
        f"error_door_last_note_sent_timestamp_seconds {last_sent()}",
        "# HELP error_door_notes_waiting Notes in the spool.",
        "# TYPE error_door_notes_waiting gauge",
        f"error_door_notes_waiting {waiting}",
        "# HELP error_door_events_total Webhooks and notes by outcome.",
        "# TYPE error_door_events_total counter",
    ]
    with _lock:
        out += [
            f'error_door_events_total{{outcome="{k}"}} {v}' for k, v in _counts.items()
        ]
    return "\n".join(out) + "\n"


class Handler(BaseHTTPRequestHandler):
    server_version = "error-door"

    def log_message(
        self, fmt: str, *args
    ) -> None:  # the default writes client addresses to stderr
        log.debug(fmt, *args)

    def reply(
        self, status: int, text: str, kind: str = "text/plain; charset=utf-8"
    ) -> None:
        data = text.encode()
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:
        if self.path in ("/health", "/ready"):
            self.reply(200, "ok\n")
        elif self.path == "/metrics":
            self.reply(200, metrics_text(), "text/plain; version=0.0.4")
        else:
            self.reply(404, "not found\n")

    def do_POST(self) -> None:
        prefix, _, given = self.path.rpartition("/")
        if prefix not in ("/hook", "/grafana"):
            self.reply(404, "not found\n")
            return
        if not hmac.compare_digest(given.encode(), hook_token().encode()):
            self.reply(403, "forbidden\n")
            return
        size = int(self.headers.get("Content-Length") or 0)
        if size <= 0 or size > MAX_BODY:
            self.reply(413, "body missing or too large\n")
            return
        try:
            payload = json.loads(self.rfile.read(size))
            if prefix == "/grafana":
                notes = build_alert_notes(payload)
            else:
                note = build_note(payload, dt.datetime.now(dt.timezone.utc).date())
                notes = [note] if note else []
        except (ValueError, KeyError, TypeError, AttributeError):
            with _lock:
                _counts["invalid"] += 1
            self.reply(400, "not an alert\n")
            return
        if not notes:
            with _lock:
                _counts["ignored"] += 1
            self.reply(200, "ignored\n")
            return
        with _lock:
            for rid, body in notes:
                spool_note(rid, body)
                _counts["received"] += 1
        self.reply(200, "queued " + " ".join(rid for rid, _ in notes) + "\n")
        wake.set()


def main() -> None:
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s"
    )
    mark_started()
    hook_token()
    stop = threading.Event()
    threading.Thread(target=sender_loop, args=(stop,), daemon=True).start()
    dsn = os.environ.get("ERRORS_CANARY_DSN", "")
    if dsn:
        hour = int(os.environ.get("ERRORS_CANARY_HOUR", "6"))
        threading.Thread(
            target=canary_loop, args=(stop, dsn, hour), daemon=True
        ).start()
    port = int(os.environ.get("ERRORS_DOOR_PORT", "8100"))
    ThreadingHTTPServer(("0.0.0.0", port), Handler).serve_forever()


if __name__ == "__main__":
    main()
