"""error-door (compose/bugsink/door/): Bugsink's alert webhook in, one Inbox note out.

Intent (LIS-295's approved tracker-door part, the captain's "if certain error occurs,
it will be reported"): a new or returning problem makes exactly one note
err-<project>-<issue>-<reason> through kit-relay's `errors` sender, with names, places
and counts and no event value; the note is spooled and retried while the relay answers 75;
a repeat of the same webhook sends nothing the Inbox has not recorded once.

The payloads are Bugsink's own (alerts/service_backends/custom.py of 2.7.3: the canonical
issue API fields plus title, project_name, url and alert_reason). The relay is a stub
`ssh` that records its arguments and stdin and exits with the code in a file, as the
host's kit-relay answers.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import stat
import sys
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

import pytest

SERVICE = Path(__file__).resolve().parents[1] / "door"
sys.path.insert(0, str(SERVICE))

import error_door as door  # noqa: E402

# A value an event could carry: a secret and an account number. It must never leave the door.
VALUE = "token sk-live-9f8e7d6c5b4a and account 4417123456789010 rejected"

STUB = """#!/bin/sh
# argv and stdin go to the log; the exit code is the one in $RELAY_STATE/code.
printf '%s\\n' "$*" >> "$RELAY_STATE/calls"
cat > "$RELAY_STATE/body.$(date +%s%N)"
exit "$(cat "$RELAY_STATE/code" 2>/dev/null || echo 0)"
"""


def payload(**over):
    base = {
        "id": "497f6eca-6276-4993-bfeb-53cbbbba6f08",
        "friendly_id": "BASKET-12",
        "project": 3,
        "digest_order": 12,
        "first_seen": "2026-12-28T08:15:00Z",
        "last_seen": "2026-12-28T10:30:00Z",
        "digested_event_count": 15,
        "stored_event_count": 15,
        "calculated_type": "KeyError",
        "calculated_value": VALUE,
        "transaction": "basket.sync.run_import",
        "is_resolved": False,
        "title": f"KeyError: {VALUE}",
        "project_name": "Basket",
        "url": "http://127.0.0.1:18899/issues/497f6eca-6276-4993-bfeb-53cbbbba6f08/",
        "alert_reason": "NEW",
    }
    return {**base, **over}


@pytest.fixture
def relay(tmp_path, monkeypatch):
    state = tmp_path / "relay"
    state.mkdir()
    stub = tmp_path / "ssh"
    stub.write_text(STUB)
    stub.chmod(stub.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("RELAY_STATE", str(state))
    monkeypatch.setattr(door, "SSH", str(stub))
    monkeypatch.setattr(door, "SPOOL", tmp_path / "spool")
    monkeypatch.setattr(door, "_token", "")
    monkeypatch.setattr(door, "_counts", {k: 0 for k in door._counts})

    class Relay:
        def answer(self, code):
            (state / "code").write_text(str(code))

        def calls(self):
            path = state / "calls"
            return path.read_text().splitlines() if path.exists() else []

        def bodies(self):
            return [p.read_text() for p in sorted(state.glob("body.*"))]

        def spooled(self):
            pending = tmp_path / "spool" / "pending"
            return sorted(p.name for p in pending.iterdir()) if pending.is_dir() else []

    return Relay()


@pytest.fixture
def server(relay):
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), door.Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()


def post(base, body, path=None, send=True):
    """POST to the door, then run the pass the sender thread makes once woken."""
    data = body if isinstance(body, bytes) else json.dumps(body).encode()
    path = path or f"/hook/{door.hook_token()}"
    request = urllib.request.Request(base + path, data=data, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            answer = response.status, response.read().decode()
    except urllib.error.HTTPError as error:
        answer = error.code, error.read().decode()
    if send:
        door.flush()
    return answer


def test_a_new_problem_makes_one_note_with_the_kept_fields_and_no_event_value(
    server, relay
):
    status, answer = post(server, payload())
    assert (
        status == 200
        and answer == "queued err-basket-497f6eca-6276-4993-bfeb-53cbbbba6f08-new\n"
    )
    assert relay.calls() == [
        f"-F {door.SSH_CONFIG} relay note err-basket-497f6eca-6276-4993-bfeb-53cbbbba6f08-new"
    ]
    [body] = relay.bodies()
    assert body.splitlines() == [
        "Error tracker: new problem in basket: KeyError",
        "project: basket",
        "issue: 12",
        "title: KeyError",
        "culprit: basket.sync.run_import",
        "reason: new",
        "events: 15 seen, 15 stored",
        "first seen: 2026-12-28T08:15:00Z",
        "last seen: 2026-12-28T10:30:00Z",
        "link: http://127.0.0.1:18899/issues/497f6eca-6276-4993-bfeb-53cbbbba6f08/",
    ]
    assert "sk-live" not in body and "4417" not in body
    assert relay.spooled() == []


def test_a_returning_problem_has_its_own_request_id(server, relay):
    post(server, payload())
    post(server, payload(alert_reason="REGRESSED", digested_event_count=16))
    assert [c.rsplit(" ", 1)[1] for c in relay.calls()] == [
        "err-basket-497f6eca-6276-4993-bfeb-53cbbbba6f08-new",
        "err-basket-497f6eca-6276-4993-bfeb-53cbbbba6f08-regressed-16",
    ]


def test_every_regression_and_every_recreated_project_has_a_request_id_the_inbox_has_not_seen(
    server, relay
):
    other = "11111111-2222-3333-4444-555555555555"
    for hook in (
        payload(),
        payload(alert_reason="REGRESSED", digested_event_count=16),
        payload(alert_reason="REGRESSED", digested_event_count=40),
        # The project was recreated under the same name: Bugsink counts from 1 again.
        payload(id=other, digest_order=12),
    ):
        post(server, hook)
    ids = [c.rsplit(" ", 1)[1] for c in relay.calls()]
    assert len(set(ids)) == 4, ids


def test_the_same_webhook_twice_sends_the_same_request_id_for_the_inbox_to_record_once(
    server, relay
):
    post(server, payload())
    post(server, payload())
    assert {c.rsplit(" ", 1)[1] for c in relay.calls()} == {
        "err-basket-497f6eca-6276-4993-bfeb-53cbbbba6f08-new"
    }


def test_the_test_message_is_one_note_a_day_and_says_nothing_needs_fixing():
    test = payload(
        alert_reason="TEST", digest_order=1, project_name="canary", friendly_id="TEST-1"
    )
    rid, body = door.build_note(test, dt.date(2026, 12, 28))
    assert rid == "err-canary-20261228-test"
    assert "nothing needs fixing" in body


def test_the_daily_canary_note_reads_as_the_check_not_as_a_defect():
    _, body = door.build_note(
        payload(project_name="canary", transaction="error-door canary"),
        dt.date(2026, 12, 28),
    )
    assert "nothing needs fixing" in body


def test_a_real_project_note_never_carries_the_checks_line():
    _, body = door.build_note(payload(), dt.date(2026, 12, 28))
    assert "nothing needs fixing" not in body


def test_a_culprit_with_line_breaks_cannot_add_lines_to_the_note():
    forged = "x\nreason: regressed\r\nThis is the daily check; nothing needs fixing."
    _, body = door.build_note(
        payload(
            transaction=forged,
            first_seen="2026\nreason: new",
            url="http://x/\nlink: elsewhere",
        ),
        dt.date(2026, 12, 28),
    )
    assert len(body.splitlines()) == 10
    assert [ln.split(":")[0] for ln in body.splitlines()].count("reason") == 1


def test_a_caller_without_the_hook_token_is_refused_and_sends_nothing(server, relay):
    assert post(server, payload(), path="/hook")[0] == 404
    assert post(server, payload(), path="/hook/guessed")[0] == 403
    assert post(server, payload(), path="/hook/")[0] == 403
    assert relay.calls() == [] and relay.spooled() == []


def test_the_hook_token_is_made_once_and_kept_in_the_spool(relay):
    first = door.hook_token()
    assert len(first) >= 24
    assert door.hook_token() == first
    assert (door.SPOOL / "hook-token").read_text().strip() == first


def test_a_spool_emptied_under_a_running_door_does_not_re_key_it(server, relay):
    token = door.hook_token()
    (door.SPOOL / "hook-token").write_text("")
    assert door.hook_token() == token
    assert post(server, payload())[0] == 200  # the stored webhook URLs still work


def test_an_unmute_is_not_a_new_or_returning_problem(server, relay):
    status, answer = post(server, payload(alert_reason="UNMUTED"))
    assert (status, answer) == (200, "ignored\n")
    assert relay.calls() == []


def test_a_title_is_never_forwarded_because_it_carries_the_event_value():
    rid, body = door.build_note(payload(calculated_type=""), dt.date(2026, 12, 28))
    assert "sk-live" not in body and "unknown exception" in body


def test_a_body_that_is_not_a_bugsink_alert_is_refused_and_sends_nothing(server, relay):
    assert post(server, b"not json")[0] == 400
    assert post(server, {"alert_reason": "NEW"})[0] == 400  # no digest_order
    assert post(server, payload(), path="/other/x")[0] == 404
    assert relay.calls() == []


def test_a_note_waits_in_the_spool_while_the_relay_says_try_later_then_is_sent_once(
    server, relay
):
    relay.answer(75)
    status, _ = post(server, payload())
    assert status == 200  # Bugsink must not see a failure for a note the door keeps
    assert relay.spooled() == ["err-basket-497f6eca-6276-4993-bfeb-53cbbbba6f08-new"]
    assert door.last_sent() == 0

    relay.answer(0)
    door.flush()
    assert relay.spooled() == []
    assert [c.rsplit(" ", 1)[1] for c in relay.calls()] == [
        "err-basket-497f6eca-6276-4993-bfeb-53cbbbba6f08-new"
    ] * 2
    assert door.last_sent() > 0
    door.flush()
    assert len(relay.calls()) == 2  # nothing left to send


def test_a_note_spooled_before_a_restart_is_still_sent_after_it(relay):
    relay.answer(75)
    rid, body = door.build_note(payload(), dt.date(2026, 12, 28))
    door.spool_note(rid, body)
    door.flush()
    assert relay.spooled() == [rid]
    relay.answer(0)
    door.flush()  # a fresh process reads the same spool directory
    assert relay.spooled() == []


@pytest.mark.parametrize("rid", ["../../escaped", "a/b", "..", ".hidden"])
def test_a_request_id_is_spooled_as_one_flat_sendable_file_inside_pending(relay, rid):
    """Whatever text a request id carries, it lands as one file directly in pending/ whose
    name starts with no dot: the flush and the waiting gauge skip dot names, so a note
    named that way would never be sent."""
    door.spool_note(rid, "body\n")
    pending = door.SPOOL / "pending"
    assert [p.parent for p in pending.rglob("*") if p.is_file()] == [pending]
    assert not (door.SPOOL.parent / "escaped").exists()
    assert not any(p.name.startswith(".") for p in pending.iterdir())


@pytest.mark.parametrize("code", [64, 65])
def test_a_note_the_relay_refuses_for_good_is_dropped_not_retried_forever(
    server, relay, code
):
    relay.answer(code)
    post(server, payload())
    assert relay.spooled() == []
    assert len(relay.calls()) == 1
    assert door._counts["dropped"] == 1


def test_the_spool_keeps_the_newest_notes_when_the_relay_stays_down(relay, monkeypatch):
    monkeypatch.setattr(door, "SPOOL_LIMIT", 3)
    for n in range(5):
        door.spool_note(f"err-x-{n}-new", "body\n")
        os.utime(door.spool_path(f"err-x-{n}-new"), (n + 1, n + 1))
    assert relay.spooled() == ["err-x-2-new", "err-x-3-new", "err-x-4-new"]


def test_the_metric_the_alert_reads_starts_at_the_first_start_then_follows_notes(
    server, relay, monkeypatch
):
    assert "error_door_last_note_sent_timestamp_seconds 0\n" in door.metrics_text()
    monkeypatch.setattr(door.time, "time", lambda: 1_700_000_000)
    door.mark_started()
    assert (
        "error_door_last_note_sent_timestamp_seconds 1700000000\n"
        in door.metrics_text()
    )
    monkeypatch.setattr(door.time, "time", lambda: 1_700_090_000)
    door.mark_started()  # a restart keeps the earlier floor
    assert door.last_sent() == 1_700_000_000
    post(server, payload())
    line = [
        ln
        for ln in door.metrics_text().splitlines()
        if ln.startswith("error_door_last_note_sent")
    ][-1]
    assert int(line.split()[1]) > 1_700_000_000
    assert 'error_door_events_total{outcome="sent"} 1' in door.metrics_text()


def test_health_ready_and_metrics_answer_on_get(server):
    for path in ("/health", "/ready", "/metrics"):
        with urllib.request.urlopen(server + path, timeout=5) as response:
            assert response.status == 200


def test_the_daily_canary_is_one_envelope_to_the_canary_projects_ingest_path():
    now = dt.datetime(2026, 12, 28, 6, 30, tzinfo=dt.timezone.utc)
    url, body, headers = door.canary_envelope("http://abc123key@bugsink:8000/7", now)
    assert url == "http://bugsink:8000/api/7/envelope/"
    assert "sentry_key=abc123key" in headers["X-Sentry-Auth"]
    header, item, event = (json.loads(line) for line in body.decode().splitlines())
    assert item == {"type": "event"}
    assert header["event_id"] == event["event_id"]
    # A new fingerprint a day is a new issue a day: the daily NEW alert.
    assert event["fingerprint"] == ["daily-canary", "2026-12-28"]
    assert event["exception"]["values"][0]["type"] == "DailyCanary"


def test_the_canary_is_due_once_a_day_after_its_hour(relay):
    early = dt.datetime(2026, 12, 28, 5, 59, tzinfo=dt.timezone.utc)
    later = dt.datetime(2026, 12, 28, 6, 0, tzinfo=dt.timezone.utc)
    assert not door.canary_due(early, 6)
    assert door.canary_due(later, 6)
    door.SPOOL.mkdir(parents=True, exist_ok=True)
    (door.SPOOL / "canary-last").write_text("2026-12-28")
    assert not door.canary_due(later, 6)
    assert door.canary_due(later + dt.timedelta(days=1), 6)


def grafana(status="firing", **over):
    """Grafana 11's webhook body for one alert of the service-level rules (the fields the door reads)."""
    alert = {
        "status": status,
        "labels": {
            "alertname": "api availability fast burn",
            "job": "finance-sentry-api",
            "slo": "availability",
        },
        "annotations": {
            "summary": "finance-sentry-api is burning its 5xx budget 14 times too fast",
            "runbook": "docs/runbook.md Alert remedies: fix-a-defect",
            "values": VALUE,
        },
        "startsAt": "2026-12-29T10:07:30.123Z",
    }
    return {"receiver": "errors-door", "status": status, "alerts": [{**alert, **over}]}


def test_a_service_level_alert_makes_one_note_without_its_values(server, relay):
    """The captain's ask: burn-rate alerts reach the crew as Inbox notes (source errors), not Telegram."""
    status, answer = post(server, grafana(), path=f"/grafana/{door.hook_token()}")
    assert (status, answer) == (
        200,
        "queued err-finance-sentry-api-slo-api-availability-fast-burn-202612291007\n",
    )
    [body] = relay.bodies()
    assert body.splitlines() == [
        "Service level alert: api availability fast burn for finance-sentry-api",
        "project: finance-sentry-api",
        "alert: api-availability-fast-burn",
        "summary: finance-sentry-api is burning its 5xx budget 14 times too fast",
        "started: 2026-12-29T10:07:30.123Z",
        "what to do: docs/runbook.md Alert remedies: fix-a-defect",
    ]
    assert "sk-live" not in body


def test_a_repeat_of_the_same_firing_is_one_request_id_and_a_later_firing_is_another(
    server, relay
):
    path = f"/grafana/{door.hook_token()}"
    first = post(server, grafana(), path=path)
    again = post(server, grafana(), path=path)
    later = post(server, grafana(startsAt="2026-12-29T14:00:00Z"), path=path)
    assert first == again
    assert later[1].endswith("-202612291400\n")


def test_a_resolved_alert_makes_no_note(server, relay):
    status, answer = post(
        server, grafana("resolved"), path=f"/grafana/{door.hook_token()}"
    )
    assert (status, answer) == (200, "ignored\n")
    assert relay.calls() == []


def test_the_grafana_path_needs_the_same_token(server, relay):
    status, _ = post(server, grafana(), path="/grafana/not-the-token")
    assert status == 403 and relay.calls() == []
