"""host_steps_inbox.py: each host step a deploy leaves reaches the Infinitary Inbox.

Intent: "puts each pending host step listed in /var/lib/lifekit/deploy-state.json
into the Infinitary Inbox through kit-relay, so every step a deploy leaves gets an
owner without anyone reading the deploy log". The state file below has the shape
of the live one at deploy ac7f722b (five steps, two never stamped); the notes go
through the real kit-relay in test_kit_relay's harness.
"""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_expiry_inbox import PassRelay, rid, sent

REPO = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location(
    "host_steps_inbox", REPO / "scripts/deploy-state/host_steps_inbox.py"
)
steps = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(steps)

DEPLOY_AT = 1798069934  # 2026-12-23T23:52:14Z
COMMIT = "ac7f722b39c9f3bfaaa18a7be309a601e43bff30"
STATE = {
    "state": "needs-host-step",
    "commit": COMMIT,
    "at": DEPLOY_AT,
    "steps": [
        {
            "component": "github-app-mint",
            "why": "unstamped",
            "kind": "host",
            "command": "sudo bash /srv/lifekit-stack/scripts/github-app/install-github-app-mint.sh",
        },
        {
            "component": "oc-relay",
            "why": "behind",
            "kind": "host",
            "command": "sudo bash /srv/lifekit-stack/scripts/oc-relay/install-oc-relay.sh",
        },
        {
            "component": "yt-tunnel",
            "why": "unstamped",
            "kind": "host",
            "command": "as the admin account: bash /srv/lifekit-stack/scripts/yt-tunnel/install-yt-tunnel.sh",
        },
        {
            "component": "kit-relay",
            "why": "behind",
            "kind": "host",
            "command": "sudo bash /srv/lifekit-stack/scripts/kit-relay/install-kit-relay.sh",
        },
        {
            "component": "scout",
            "why": "behind",
            "kind": "host",
            "command": "sudo bash /srv/lifekit-stack/scripts/scout/install-scout.sh",
        },
    ],
    "failures": [],
}
STAMPS = {
    "oc-relay": ("36facf78a1b2c3d4e5f60718293a4b5c6d7e8f90", "2026-12-21T10:00:00Z"),
    "kit-relay": ("95aa67e71d3d65f25b4a01c56dc3b8381faa50ed", "2026-12-23T23:30:48Z"),
    # Installed after the deploy wrote its state: nothing left to do.
    "scout": (COMMIT, "2026-12-24T08:00:00Z"),
}


@pytest.fixture
def files(tmp_path):
    state = tmp_path / "deploy-state.json"
    state.write_text(json.dumps(STATE))
    stamps = tmp_path / "installed"
    stamps.mkdir()
    for name, (commit, at) in STAMPS.items():
        (stamps / name).write_text(json.dumps({"commit": commit, "at": at}))
    return state, stamps


@pytest.fixture
def relay(tmp_path, monkeypatch) -> PassRelay:
    r = PassRelay(tmp_path)
    monkeypatch.setenv("HOME", r.env["HOME"])
    return r


def run(files, relay) -> int:
    state, stamps = files
    return steps.main(
        ["--state", str(state), "--stamps", str(stamps), "--relay", str(relay.wrapper)]
    )


def test_a_step_gets_an_id_with_its_component_stamp_commit_and_week():
    out = dict(steps.notes(STATE, Path("/nonexistent"), "2026-W52"))
    assert set(out) == {
        "dep-github-app-mint-none-2026-W52",
        "dep-oc-relay-none-2026-W52",
        "dep-yt-tunnel-none-2026-W52",
        "dep-kit-relay-none-2026-W52",
        "dep-scout-none-2026-W52",
    }


def test_the_body_names_the_component_why_the_commit_the_command_and_the_ask(files):
    out = dict(steps.notes(STATE, files[1], "2026-W52"))
    assert out["dep-oc-relay-36facf78a1b2-2026-W52"] == (
        "Host step pending: oc-relay.\n"
        "Why: behind. Deploy commit: ac7f722b39c9 (deploy state: needs-host-step).\n"
        "Command: sudo bash /srv/lifekit-stack/scripts/oc-relay/install-oc-relay.sh\n"
        "File a task to run it, unless an open task already names oc-relay.\n"
        'lifekit-stack docs/runbook.md, "Deploy ends needs host step".\n'
    )


def test_a_step_installed_after_the_deploy_wrote_its_state_is_skipped(files):
    ids = [i for i, _ in steps.notes(STATE, files[1], "2026-W52")]
    assert ids == [
        "dep-github-app-mint-none-2026-W52",
        "dep-oc-relay-36facf78a1b2-2026-W52",
        "dep-yt-tunnel-none-2026-W52",
        "dep-kit-relay-95aa67e71d3d-2026-W52",
    ]


def test_each_pending_step_reaches_the_inbox_as_source_deploy_once_a_week(files, relay):
    assert run(files, relay) == 0
    assert run(files, relay) == 0
    week = time.strftime("%G-W%V", time.gmtime())
    first = [rid(a) for a in sent(relay)][:4]
    assert first == [
        f"dep-github-app-mint-none-{week}",
        f"dep-oc-relay-36facf78a1b2-{week}",
        f"dep-yt-tunnel-none-{week}",
        f"dep-kit-relay-95aa67e71d3d-{week}",
    ]
    assert {e["source"] for e in relay.events()} == {"deploy"}
    assert len(relay.events()) == 4  # the second pass repeated ids: no new events


def test_a_closed_app_is_retried_next_pass_without_failing_the_unit(
    files, relay, capsys
):
    relay.set_mode("closed")
    assert run(files, relay) == 0
    assert capsys.readouterr().err.count("not sent (75)") == 4
    relay.set_mode("on")
    assert run(files, relay) == 0
    assert len(relay.events()) == 4


def test_any_other_relay_exit_fails_the_unit(files, relay):
    old = relay.script.read_text().replace("  deploy) SENDER=deploy", "  gone)")
    relay.script.write_text(old)
    assert run(files, relay) == 1


def test_a_deploy_that_left_no_steps_sends_nothing(files, relay):
    files[0].write_text(json.dumps({**STATE, "state": "ok", "steps": []}))
    assert run(files, relay) == 0
    assert sent(relay) == []


def test_a_host_before_its_first_deploy_has_nothing_to_send(files, relay):
    """Intent: the unit "exits 0 with nothing to send when
    /var/lib/lifekit/deploy-state.json is missing", as on a host that bootstrap-vps.sh
    set up and no deploy.sh has run on yet. Run as the unit runs it."""
    state, stamps = files
    state.unlink()
    proc = subprocess.run(
        [
            sys.executable,
            str(REPO / "scripts/deploy-state/host_steps_inbox.py"),
            "--state",
            str(state),
            "--stamps",
            str(stamps),
            "--relay",
            str(relay.wrapper),
        ],
        env={"HOME": relay.env["HOME"], "PATH": "/usr/bin:/bin"},
        capture_output=True,
        text=True,
        check=False,
    )
    assert (proc.returncode, proc.stderr) == (0, "")
    assert sent(relay) == []


def test_the_deploy_sender_takes_only_dep_ids_under_its_own_source(files, relay):
    """Intent: kit-relay gains a local sender `deploy` (source deploy, ids dep-*)."""
    wrong = relay.run("note exp-oc-relay-none-2026-W52", b"x\n", ("deploy",))
    assert wrong.returncode == 64
    right = relay.run("note dep-oc-relay-none-2026-W52", b"x\n", ("deploy",))
    assert right.returncode == 0, right.stderr
    assert relay.events()[0]["source"] == "deploy"
