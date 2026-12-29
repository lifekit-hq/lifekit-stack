"""auth-mode.sh calls into the gateway only once it has finished starting.

A healthy gateway container may still be starting: its healthcheck is /healthz,
which answers while startup runs, and on the deploy of 042a669 (OpenClaw
2026.12.14) a `secrets reload` sent then was superseded by the gateway's own
startup. auth-mode.sh therefore waits for /startupz (OPENCLAW_STARTUPZ_PROBE,
scripts/lib/openclaw-gateway.sh) after it starts or restarts the gateway, and
refuses a switch while the gateway is still starting. These tests use
test_openclaw_auth.py's `box` fixture: `_start_pending` keeps the fake gateway
starting for that many /startupz probes after a start or restart ("always": it
never finishes), and `_starting` is the count left now.
"""

from __future__ import annotations

import test_openclaw_auth as auth

# pytest finds a fixture by module attribute; importing it by name trips ruff F811.
box = auth.box

# Enough polls for a gateway that starts after three probes (AUTH_MODE_SLEEP is 0).
WAIT = {"AUTH_MODE_HEALTH_WAIT": "10"}


def probes(calls):
    return sum("/startupz" in c for c in calls)


def test_offline_profiles_reloads_once_the_restarted_gateway_has_started(box):
    box.put("plan_agents", ["kit", "finance"])
    box.flag("_busy")
    box.put("_start_pending", 3)
    proc = box.auth("offline-profiles", env_extra=WAIT)
    calls = box.calls()
    up = next(i for i, c in enumerate(calls) if c.startswith("compose") and " up " in c)
    reloads = [i for i, c in enumerate(calls) if "secrets reload" in c]
    assert len(reloads) == 1
    assert probes(calls[up : reloads[0]]) == 4
    assert "the key profile is in place" in proc.stderr


def test_offline_profiles_reports_a_gateway_that_never_finishes_starting(box):
    box.put("plan_agents", ["kit", "finance"])
    box.flag("_busy")
    box.put("_start_pending", "always")
    proc = box.auth("offline-profiles", expect=1, env_extra=WAIT)
    assert "gateway not healthy or still starting 10s after the start" in proc.stderr
    assert not any("secrets reload" in c for c in box.calls())


def test_a_switch_that_restarts_the_gateway_runs_its_turns_once_it_has_started(box):
    box.put("profiles", {"kit": {"profile": True}, "finance": {"profile": True}})
    box.flag("_restart_hint")
    box.put("_start_pending", 3)
    proc = box.auth("api", env_extra=WAIT)
    calls = box.calls()
    restart = calls.index("restart cid123")
    turn = next(i for i, c in enumerate(calls) if " openclaw agent " in c)
    assert restart < turn and probes(calls[restart:turn]) == 4
    assert "now in api mode" in proc.stderr
    assert "rolling back" not in proc.stderr


def test_a_switch_refuses_a_gateway_that_is_still_starting(box):
    box.set_mode("api")
    before = box.config()
    box.put("_starting", "always")
    proc = box.auth("subscription", expect=3)
    assert "openclaw-gateway is not healthy or still starting" in proc.stderr
    assert box.config() == before
    assert not any("config patch" in c for c in box.calls())
