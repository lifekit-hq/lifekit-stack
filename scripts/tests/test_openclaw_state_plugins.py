"""scripts/openclaw-state-plugins.py: which declared state-dir plugins to install.

The deploy pipes `openclaw plugins list --json` into it with the declared list
(compose/openclaw-gateway/state-plugins.txt) and the gateway's core version,
and installs each `<id> <package>@<core>` line it prints.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "scripts/openclaw-state-plugins.py"
DECLARED = REPO / "compose/openclaw-gateway/state-plugins.txt"

# Records from `openclaw plugins list --json` on OpenClaw 2026.12.14 (the
# production gateway, and a state copy with searxng installed), trimmed to the
# fields the script reads and the ones that tell them apart.
CODEX = {
    "id": "codex",
    "version": "2026.12.14",
    "origin": "global",
    "enabled": False,
    "trust": {"installSource": "npm", "installSpec": "@openclaw/codex"},
}
OTEL = {
    "id": "diagnostics-otel",
    "version": "2026.12.14",
    "origin": "bundled",
    "enabled": True,
}
PROMETHEUS = {
    "id": "diagnostics-prometheus",
    "version": "2026.12.14",
    "origin": "global",
    "enabled": True,
    "trust": {
        "installSource": "npm",
        "installSpec": "@openclaw/diagnostics-prometheus",
    },
}
SEARXNG = {
    "id": "searxng",
    "name": "@openclaw/searxng-plugin",
    "version": "2026.12.14",
    "origin": "global",
    "enabled": True,
    "trust": {
        "installSource": "clawhub",
        "installSpec": "clawhub:@openclaw/searxng-plugin@2026.12.14",
    },
}
# Shape of the global npm records above; lobster is declared in state-plugins.txt.
LOBSTER = {
    "id": "lobster",
    "version": "2026.12.14",
    "origin": "global",
    "enabled": True,
    "trust": {"installSource": "npm", "installSpec": "@openclaw/lobster"},
}


# Lobster on a restored copy: the version is at the core, but the off-box tar
# leaves out node_modules, so the record loads with an error status.
def _missing_deps() -> dict:
    return {
        "status": "error",
        "error": "required dependencies are missing: @clawdbot/lobster, typebox",
        "dependencyStatus": {
            "hasDependencies": True,
            "installed": False,
            "requiredInstalled": False,
            "missing": ["@clawdbot/lobster", "typebox"],
        },
    }


LOBSTER_RESTORED = {**LOBSTER, **_missing_deps()}


def listing(*records: dict) -> str:
    return json.dumps(
        {
            "workspaceScope": "selected",
            "registry": {"source": "persisted", "diagnostics": []},
            "plugins": list(records),
            "diagnostics": [],
        },
        indent=2,
    )


def run(stdin: str, core: str = "2026.12.14") -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(SCRIPT), str(DECLARED), core],
        input=stdin,
        capture_output=True,
        text=True,
        check=False,
    )


def test_the_production_list_before_searxng_asks_for_searxng_at_the_core():
    r = run(listing(CODEX, OTEL, PROMETHEUS))
    assert r.returncode == 0, r.stderr
    assert r.stdout.splitlines() == [
        "searxng @openclaw/searxng-plugin@2026.12.14",
        "lobster @openclaw/lobster@2026.12.14",
    ]


def test_every_declared_plugin_at_the_core_asks_for_nothing():
    r = run(listing(CODEX, OTEL, PROMETHEUS, SEARXNG, LOBSTER))
    assert r.returncode == 0, r.stderr
    assert r.stdout == ""


def test_a_new_core_asks_for_every_declared_plugin_at_that_core():
    # The bump path: the new image's core is ahead of every state-dir install.
    r = run(listing(CODEX, OTEL, PROMETHEUS, SEARXNG, LOBSTER), core="2026.12.16")
    assert r.returncode == 0, r.stderr
    assert r.stdout.splitlines() == [
        "diagnostics-prometheus @openclaw/diagnostics-prometheus@2026.12.16",
        "searxng @openclaw/searxng-plugin@2026.12.16",
        "lobster @openclaw/lobster@2026.12.16",
    ]


def test_a_declared_plugin_at_the_core_with_an_error_status_is_reinstalled():
    r = run(listing(CODEX, OTEL, PROMETHEUS, SEARXNG, LOBSTER_RESTORED))
    assert r.returncode == 0, r.stderr
    assert r.stdout.splitlines() == ["lobster @openclaw/lobster@2026.12.14"]


def test_an_error_status_on_an_undeclared_plugin_asks_for_nothing():
    broken = {**CODEX, **_missing_deps()}
    r = run(listing(broken, OTEL, PROMETHEUS, SEARXNG, LOBSTER))
    assert r.returncode == 0, r.stderr
    assert r.stdout == ""


def test_an_error_status_with_its_dependencies_installed_asks_for_nothing():
    # A load failure or pending migration also reads "error"; a reinstall fixes neither.
    failed = {**LOBSTER, "status": "error", "error": "migration pending"}
    r = run(listing(CODEX, OTEL, PROMETHEUS, SEARXNG, failed))
    assert r.returncode == 0, r.stderr
    assert r.stdout == ""


def test_json_log_lines_around_the_list_are_skipped():
    log = '{"time":"2026-12-20T11:43:21.183Z","level":"info","msg":"plugins.metadata.scan"}'
    r = run(
        f"{log}\nnot json at all\n{listing(CODEX, OTEL, PROMETHEUS, SEARXNG, LOBSTER)}\n{log}\n"
    )
    assert r.returncode == 0, r.stderr
    assert r.stdout == ""


def test_output_without_a_plugin_list_fails_and_asks_for_nothing():
    r = run("Error: plugin registry unavailable\n")
    assert r.returncode == 2
    assert r.stdout == ""
