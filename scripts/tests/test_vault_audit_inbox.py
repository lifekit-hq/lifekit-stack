"""audit_inbox.py: the weekly vault audit's judgment items reach the Infinitary Inbox.

Intent (MEMO-30, the owner's answer "send them to Infinitary as one memory task
a week"): when a weekly report has new findings or a judgment item, one note
naming audits/latest.md goes to the Inbox through the relay that already sends
notes there, with a request id from the report date; a quiet week sends nothing.
The notes go through the real kit-relay in test_kit_relay's harness, whose
stand-in infinitary-axi answers in the launcher's own shapes. Reports follow the
layout bin/report.sh and run-vault-audit.py write.
"""

from __future__ import annotations

import importlib.util
import json
import os
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_kit_relay import Relay, write_exec

REPO = Path(__file__).resolve().parents[2]
DIR = REPO / "scripts/memory-audit"
SCRIPT = DIR / "audit_inbox.py"
_spec = importlib.util.spec_from_file_location("audit_inbox", SCRIPT)
inbox = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(inbox)

DATE = "2026-12-27"
ORPHANS = [
    "system/decisions/0031-fable-standing-yes.md",
    "system/decisions/0033-versioning-policy.md",
]
ROTATION_ITEM = (
    "- [stale-status] `projects/finance-sentry/STATUS.md` - untouched 27d - refresh,"
    " or conclude the outcome into plan.md and delete"
)


def report(new=(), rotation=(), stores=0, stale=0) -> str:
    out = [
        f"# Vault audit - {DATE}",
        "",
        "## Since last audit",
        "",
        f"- new findings: {len(new)}",
        "- resolved: 1",
    ]
    if new:
        out += ["", "New:"] + [f"- low|orphan|{p}" for p in new]
    out += ["", "## Lint (0 high / 0 medium / 20 low)", "", "### low", ""]
    out += ["## Rotation (README Rule 3)", ""]
    out += list(rotation) or ["Nothing due."]
    out += ["", "## Data flow drift", "", "Generated 2026-12-27 on the host.", ""]
    if stores:
        out += [
            f"### Stores with no row ({stores})",
            "",
            "- `/var/lib/lifekit/x` (bind)",
            "",
        ]
    if stale:
        out += [f"### Stale rows ({stale})", "", "- row", ""]
    return "\n".join(out) + "\n"


def vault(tmp_path: Path, text: str, findings=()) -> Path:
    root = tmp_path / "vault"
    (root / "audits").mkdir(parents=True)
    (root / "audits/latest.md").write_text(text)
    (root / "audits/findings.json").write_text(
        json.dumps({"date": DATE, "findings": list(findings)})
    )
    return root


@pytest.fixture
def relay(tmp_path, monkeypatch):
    (tmp_path / "relay").mkdir()
    r = Relay(tmp_path / "relay")
    wrapper = write_exec(
        tmp_path / "relay-in-test",
        "#!/bin/sh\n"
        f'export PATH={shlex.quote(str(r.bin))}:"$PATH"\n'
        f"export KIT_RELAY_TEST_LOG={shlex.quote(str(r.log))}\n"
        f'exec {shlex.quote(str(r.script))} "$@"\n',
    )
    monkeypatch.setenv("HOME", r.env["HOME"])
    r.wrapper = wrapper
    return r


def run(root: Path, relay: Relay, *extra: str) -> int:
    return inbox.main(["--vault", str(root), "--relay", str(relay.wrapper), *extra])


def test_new_findings_send_one_note_naming_the_report(tmp_path, relay, capsys):
    assert run(vault(tmp_path, report(new=ORPHANS, stores=54, stale=1)), relay) == 0
    (event,) = relay.events()
    assert event["request_id"] == f"va-{DATE}"
    assert event["source"] == "vault-audit"
    assert "audits/latest.md" in event["text"]
    assert "memory-audit skill" in event["text"]
    assert "2 new finding(s)" in event["text"]
    assert f"in the Inbox: va-{DATE}" in capsys.readouterr().out


@pytest.mark.parametrize(
    "kwargs, phrase",
    [
        ({"rotation": [ROTATION_ITEM]}, "1 rotation item(s)"),
        ({"stores": 54}, "data flow drift: 54 stores with no row"),
        ({"stale": 1}, "data flow drift: 1 stale rows"),
    ],
)
def test_each_judgment_item_alone_sends_the_note(tmp_path, relay, kwargs, phrase):
    assert run(vault(tmp_path, report(**kwargs)), relay) == 0
    (event,) = relay.events()
    assert phrase in event["text"]
    assert "new finding" not in event["text"]


def test_a_page_past_its_review_date_sends_the_note(tmp_path, relay):
    finding = {
        "severity": "low",
        "rule": "review-overdue",
        "path": "PLAN.md",
        "detail": "62d",
    }
    assert run(vault(tmp_path, report(), [finding]), relay) == 0
    (event,) = relay.events()
    assert "1 page(s) past their review date" in event["text"]


def test_a_quiet_week_sends_nothing(tmp_path, relay, capsys):
    assert run(vault(tmp_path, report()), relay) == 0
    assert relay.calls() == []
    assert f"quiet week ({DATE})" in capsys.readouterr().out


def test_a_rerun_of_the_same_report_is_a_replay_not_a_second_note(tmp_path, relay):
    root = vault(tmp_path, report(new=ORPHANS))
    assert run(root, relay) == 0
    assert run(root, relay) == 0
    assert len(relay.events()) == 1


def test_a_closed_app_exits_75_so_the_unit_retries(tmp_path, relay, capsys):
    root = vault(tmp_path, report(new=ORPHANS))
    relay.set_mode("closed")
    assert run(root, relay) == 75
    assert relay.events() == []
    relay.set_mode("on")
    assert run(root, relay) == 0
    assert len(relay.events()) == 1


def test_a_refused_note_fails_without_a_retry(tmp_path, relay):
    relay.set_mode("invalid")
    assert run(vault(tmp_path, report(new=ORPHANS)), relay) == 1


def test_dry_run_prints_the_note_and_sends_nothing(tmp_path, relay, capsys):
    assert run(vault(tmp_path, report(new=ORPHANS)), relay, "--dry-run") == 0
    out = capsys.readouterr().out
    assert f"request id: va-{DATE}" in out and "audits/latest.md" in out
    assert relay.calls() == []


def test_a_report_without_its_heading_fails(tmp_path, relay, capsys):
    assert run(vault(tmp_path, "no heading\n"), relay) == 1
    assert "cannot read the report" in capsys.readouterr().err
    assert relay.calls() == []


def test_the_relay_has_a_vault_audit_sender_with_its_own_prefix(tmp_path, relay):
    result = relay.run("note cn-wrong-prefix", b"words\n", ("vault-audit",))
    assert result.returncode == 64
    assert "request id must match va-" in result.stderr.decode()


# --- the units ---------------------------------------------------------------------


def test_the_audit_unit_hands_off_to_the_inbox_unit_only_on_success():
    audit = (DIR / "lifekit-vault-audit.service").read_text()
    assert "OnSuccess=lifekit-vault-audit-inbox.service" in audit
    unit = (DIR / "lifekit-vault-audit-inbox.service").read_text()
    assert "User=__ADMIN_USER__" in unit
    assert (
        "ExecStart=/usr/bin/python3 /srv/lifekit-stack/scripts/memory-audit/audit_inbox.py"
        in unit
    )
    assert "ReadOnlyPaths=/srv/memory" in unit
    assert "ReadWritePaths=__ADMIN_HOME__/.local/state/lifekit-kit-relay" in unit
    # exit 75 (app closed) retries; exit 1 (refused note) does not
    assert "Restart=on-failure" in unit and "RestartPreventExitStatus=1" in unit


def test_the_installer_renders_the_inbox_unit_for_the_admin_account(tmp_path):
    root = tmp_path / "root"
    result = subprocess.run(
        ["bash", str(DIR / "install-vault-audit.sh")],
        capture_output=True,
        text=True,
        env={
            **os.environ,
            "INSTALL_ROOT": str(root),
            "SYSTEMCTL": "true",
            "ADMIN_USER": "ops-nobody",
        },
        check=False,
    )
    assert result.returncode == 0, result.stderr
    unit = (root / "etc/systemd/system/lifekit-vault-audit-inbox.service").read_text()
    assert "__" not in unit and "User=ops-nobody" in unit
    assert "/home/ops-nobody/.local/state/lifekit-kit-relay" in unit
    assert (root / "home/ops-nobody/.local/state/lifekit-kit-relay").is_dir()
