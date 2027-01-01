"""The rehearsal's undocumented-reads checks (scripts/undocumented-reads-probe/check.py)
as the rehearsal runs them: one container on the copy, and a red verdict when a
check breaks or prints no result. The fixtures come from test_rehearse_openclaw_bump.
"""

from __future__ import annotations

import pytest

# ruff: noqa: F401, F811 - the shared fixtures are imported, then named as arguments
from test_rehearse_openclaw_bump import docker_calls, rig, run


def test_the_undocumented_reads_run_on_the_copy_with_no_network_and_no_model(rig):
    r = run(rig)
    assert r.returncode == 0, r.stdout + r.stderr
    (call,) = [c for c in docker_calls(rig) if "/probe/check.py" in c]
    assert "--network none" in call
    assert "--entrypoint python3" in call
    assert f"{rig['dest']}/config:/home/node/.openclaw " in call
    assert "/checks/chats.mjs:ro" in call and "/checks/standing:ro" in call
    assert (
        "- undocumented reads (kept parts on the copy, no model turn): "
        "standing-intents ok; unrouted-sessions ok; stop-hook ok in "
    ) in r.stdout


@pytest.mark.parametrize(
    "reads_out, red",
    [
        (
            "standing-intents ok\nunrouted-sessions failed: chats.mjs exited 1\nstop-hook ok\n",
            "reads-unrouted-sessions",
        ),
        ("standing-intents ok\nunrouted-sessions ok\n", "reads-stop-hook"),
    ],
)
def test_a_kept_read_that_breaks_or_goes_unreported_makes_the_rehearsal_red(
    rig, reads_out, red
):
    r = run(rig, extra_env={"STUB_READS_OUT": reads_out, "STUB_READS_RC": "1"})
    assert r.returncode == 1
    assert "red because:" in r.stdout and red in r.stdout
