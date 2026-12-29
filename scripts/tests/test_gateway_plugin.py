"""The shared installer of the repo's gateway plugins (scripts/lib/gateway-plugin.sh).

Intent: ensure-mail-gate.sh, ensure-exec-single.sh and ensure-lobster-gate.sh
were folded into one helper that takes each plugin's id, label and file list,
so a fix to the install or check logic is made once; each script keeps its
--check message word for word, and still installs its own files.
ensure-cron-model-pin.sh (LIS-641) is built on the helper from the start.

Each script runs against a stand-in docker that answers `ps` with one gateway
id and `plugins list --json` with the listing the deploy box's gateway printed
(OpenClaw 2026.12.14), its mail-gate row standing in for the plugin under test.
The install and check details mail-gate shares with every plugin (reload only
on change, a listing over 128 KiB, an unreadable listing) are tested in
test_mail_gate.py.
"""

from __future__ import annotations

import copy
import json
import os
import stat
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
LISTING = json.loads(
    (REPO / "scripts/tests/fixtures/openclaw-plugins-list-2026.12.14.json").read_text()
)

# The script, its plugin id, the label its lines start with, and what its check
# says goes unguarded while the plugin is off.
GATES = [
    (
        "scripts/ensure-mail-gate.sh",
        "mail-gate",
        "mail gate",
        "Gmail sends are not held",
    ),
    (
        "scripts/ensure-exec-single.sh",
        "exec-single",
        "exec single-command rule",
        "scheduled runs are not told to send one command per call",
    ),
    (
        "scripts/ensure-lobster-gate.sh",
        "lobster-gate",
        "Lobster gate",
        "Lobster calls are not held",
    ),
    (
        "scripts/ensure-cron-model-pin.sh",
        "cron-model-pin",
        "cron model pin",
        "rows Kit makes in a chat are saved with no model",
    ),
]


def listing_with(plugin, drop=False, **changes):
    """The real listing with its mail-gate row given the id `plugin` and `changes`,
    or with no such row when `drop`."""
    got = copy.deepcopy(LISTING)
    rows = [p for p in got["plugins"] if p["id"] != "mail-gate"]
    if not drop:
        (row,) = [p for p in LISTING["plugins"] if p["id"] == "mail-gate"]
        row = copy.deepcopy(row)
        root = f"/home/node/.openclaw/extensions/{plugin}"
        row |= {"id": plugin, "rootDir": root, "source": f"{root}/index.js", **changes}
        rows.append(row)
    got["plugins"] = rows
    return got


def run(tmp_path, script, *args, listing=None, gateway="gw1"):
    bindir = tmp_path / "bin"
    bindir.mkdir(exist_ok=True)
    docker = bindir / "docker"
    docker.write_text(
        '#!/bin/sh\necho "$*" >> "$DOCKER_LOG"\n'
        'case "$1" in\n'
        '  ps) [ -n "$GATEWAY" ] && echo "$GATEWAY" ;;\n'
        '  exec) case "$*" in *"plugins list --json"*) cat "$LISTING" ;; esac ;;\n'
        "esac\nexit 0\n"
    )
    docker.chmod(0o755)
    config = tmp_path / "config"
    (config / "extensions").mkdir(parents=True, exist_ok=True)
    (config / "openclaw.json").write_text("{}")
    (tmp_path / "listing.json").write_text(json.dumps(listing or {}))
    (tmp_path / "docker.log").write_text("")
    r = subprocess.run(
        ["bash", str(REPO / script), *args],
        env={
            **os.environ,
            "PATH": f"{bindir}:{os.environ['PATH']}",
            "OPENCLAW_CONFIG_DIR": str(config),
            "DOCKER_LOG": str(tmp_path / "docker.log"),
            "LISTING": str(tmp_path / "listing.json"),
            "GATEWAY": gateway,
            "LIFEKIT_INSTALLED_DIR": str(tmp_path / "installed"),
        },
        capture_output=True,
        text=True,
        check=False,
    )
    return r, config / "extensions"


@pytest.mark.parametrize("script,plugin,label,off", GATES, ids=[g[1] for g in GATES])
def test_each_gate_check_keeps_its_own_messages(tmp_path, script, plugin, label, off):
    r, _ = run(tmp_path, script, "--check", listing=listing_with(plugin))
    assert (r.returncode, r.stdout) == (
        0,
        f"{label}: {plugin} is enabled and loaded in the gateway\n",
    ), r.stderr

    r, _ = run(tmp_path, script, "--check", listing=listing_with(plugin, drop=True))
    assert (r.returncode, r.stderr) == (
        1,
        f"{label}: {plugin} is not installed in the gateway; {off}\n",
    )

    r, _ = run(tmp_path, script, "--check", listing=listing_with(plugin, enabled=False))
    assert (r.returncode, r.stderr) == (
        1,
        f"{label}: {plugin} is enabled=False status=loaded error=None; {off}\n",
    )

    r, _ = run(tmp_path, script, "--check", gateway="")
    assert (r.returncode, r.stderr) == (
        1,
        f"{label}: no running openclaw-gateway container; not checked\n",
    )


# The plugins that keep their node tests beside the files the gateway loads.
@pytest.mark.parametrize(
    "script,plugin,files",
    [
        (
            "scripts/ensure-exec-single.sh",
            "exec-single",
            ["index.js", "openclaw.plugin.json", "package.json", "rule.js"],
        ),
        (
            "scripts/ensure-lobster-gate.sh",
            "lobster-gate",
            ["gate.js", "index.js", "openclaw.plugin.json", "package.json"],
        ),
        (
            "scripts/ensure-cron-model-pin.sh",
            "cron-model-pin",
            ["index.js", "openclaw.plugin.json", "package.json", "pin.js"],
        ),
    ],
    ids=["exec-single", "lobster-gate", "cron-model-pin"],
)
def test_each_plugin_gets_only_its_own_files_readable_and_not_writable_by_others(
    tmp_path, script, plugin, files
):
    r, extensions = run(tmp_path, script)
    assert r.returncode == 0, r.stderr
    assert [p.name for p in extensions.iterdir()] == [plugin]
    dest = extensions / plugin
    assert sorted(p.name for p in dest.iterdir()) == files
    for f in files:
        src = REPO / "compose/openclaw-gateway/plugins" / plugin / f
        assert (dest / f).read_bytes() == src.read_bytes()
        assert stat.S_IMODE((dest / f).stat().st_mode) == 0o644
    assert stat.S_IMODE(dest.stat().st_mode) == 0o755


# Here rather than in test_deploy_openclaw.py's path table, which is at the line
# count its K3 allowance (ci.yml) lets it reach.
def test_a_change_to_the_shared_installer_alone_runs_the_openclaw_deploy():
    paths = REPO / "scripts/lib/openclaw-paths.sh"
    r = subprocess.run(
        [
            "bash",
            "-c",
            f"source {paths}; openclaw_path_matches scripts/lib/gateway-plugin.sh",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert r.returncode == 0
