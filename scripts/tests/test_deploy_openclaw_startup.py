"""The deploy's waits on the gateway's own probes: configure's /startupz wait and post_up's /readyz gate.

scripts/deploy-openclaw.sh calls into the gateway only once its /startupz
answers "started" (openclaw_await_gateway_started, lib/openclaw-deploy.sh). These
tests use test_deploy_openclaw.py's docker stub and `env` fixture:
`$STARTUP_PENDING` keeps the stubbed gateway starting for that many /startupz
probes ("always": it never finishes), and `$GATEWAY_LISTING` is the plugin
list the stubbed gateway prints. `$READYZ_DOWN` makes the stubbed /readyz probe
fail, and `$CHANNELS_PROBE_FAIL` makes `channels status --probe` exit 1.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
import test_deploy_openclaw as deploy

# pytest finds a fixture by module attribute; importing it by name trips ruff F811.
env = deploy.env
configure_calls = deploy.configure_calls
probes_and_patches = deploy.probes_and_patches

PLUGINS_LISTING = (
    deploy.REPO / "scripts/tests/fixtures/openclaw-plugins-list-2026.12.14.json"
)
# The repo's gateway plugins the configure phase installs, then checks loaded.
GATE_PLUGIN_IDS = re.search(
    r"^for plugin in ([a-z -]+); do", deploy.OPENCLAW.read_text(), re.M
)[1].split()


def no_sleep(env):
    deploy.stub(Path(env["PATH"].split(":")[0]) / "sleep", "#!/bin/sh\nexit 0\n")


def test_platform_config_waits_for_the_gateway_to_finish_starting_before_any_patch_call(
    env,
):
    # Deploy of PR 867 (OpenClaw 2026.11.9 -> 2026.12.2): the apply ran right
    # after the gateway restart and was refused ("The state owner has no
    # Gateway listener"); the only wait sat after the apply.
    r, calls = configure_calls(env)
    assert r.returncode == 0, r.stdout + r.stderr
    probes, patches = probes_and_patches(calls)
    assert patches and probes[0] < patches[0]
    assert "dry run" in r.stdout.split("waiting for the gateway to finish starting")[1]


def test_platform_config_applies_once_a_slow_gateway_finishes_starting(env):
    no_sleep(env)
    r, calls = configure_calls(env, {"STARTUP_PENDING": "3"})
    assert r.returncode == 0, r.stdout + r.stderr
    probes, patches = probes_and_patches(calls)
    assert len(patches) == 2  # dry run + apply, both after the 4th probe answered
    assert sum(1 for p in probes if p < patches[0]) == 4


def test_platform_config_is_not_applied_while_the_gateway_never_finishes_starting(env):
    no_sleep(env)
    r, calls = configure_calls(env, {"STARTUP_PENDING": "always"})
    assert "platform.patch.json not applied" in r.stderr
    assert "did not finish starting (/startupz) within 120s" in r.stderr
    assert not any("config patch" in c for c in calls)


@pytest.mark.parametrize(
    "recreated_by",
    [
        # Run 52583214747, the deploy of 042a669 (OpenClaw 2026.12.14): a
        # compose change made the up phase recreate the gateway, and configure
        # called it while it was still starting. The mail gate check's
        # `plugins list` met the gateway's startup maintenance, and the secrets
        # reload, sent once /healthz answered, was superseded by the gateway's
        # own startup config write 14s before it logged ready.
        "up",
        # The restart a platform patch asks for starts the gateway the same way,
        # right before the same checks and reload.
        "patch",
    ],
)
def test_configure_calls_the_gateway_only_once_it_has_finished_starting(
    env, tmp_path, recreated_by
):
    no_sleep(env)
    # The listing the deploy box's gateway printed (OpenClaw 2026.12.14), its
    # mail-gate row standing in for each of the repo's plugins, as in
    # test_gateway_plugin.py.
    listing = json.loads(PLUGINS_LISTING.read_text())
    row = next(p for p in listing["plugins"] if p["id"] == "mail-gate")
    listing["plugins"] += [
        {**row, "id": i} for i in GATE_PLUGIN_IDS if i != "mail-gate"
    ]
    (tmp_path / "listing.json").write_text(json.dumps(listing))
    extra = {"STARTUP_PENDING": "3", "GATEWAY_LISTING": str(tmp_path / "listing.json")}
    if recreated_by == "patch":
        Path(env["STARTUP_COUNT"]).write_text("3")  # started before the deploy
        extra["PATCH_NEEDS_RESTART"] = "1"
    r, calls = configure_calls(env, extra)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "plugin list could not be read" not in r.stderr
    assert "official state-dir plugins" not in r.stderr
    for plugin in GATE_PLUGIN_IDS:
        assert f"{plugin} is enabled and loaded in the gateway" in r.stdout
    assert any(" secrets reload " in c for c in calls)
    assert "secrets reload" not in r.stderr


def test_post_up_fails_the_deploy_when_readyz_never_answers_200(env, tmp_path):
    """/readyz is the post-up gate; channels status --probe only logs, after a miss too.

    The real CLI exits 1 when it cannot reach the gateway; that must not fail the deploy.
    """
    probe_down = {"READYZ_DOWN": "1", "CHANNELS_PROBE_FAIL": "1"}
    r, failures, _ = deploy.post_up_ytt({**env, **probe_down}, tmp_path)
    assert len(failures) == 1 and "/readyz" in failures[0]
    assert "channels status --probe" in Path(env["DOCKER_CALL_LOG"]).read_text()
