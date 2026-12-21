"""scripts/identity/fleet-agent.sh inside an approved Infinitary Secrets run.

Intent: the agents' age key moves into Infinitary Secrets and its file is
removed, so a run that hands the script only SOPS_AGE_KEY, and starts it from
a private copy with no sibling files, must still work. The fixtures are
test_logto_admin.py's; that file is at its size limit, so these tests live here.
"""

from __future__ import annotations

from test_logto_admin import (  # noqa: F401  (fixtures)
    FLEET_SH,
    GATE_SECRET,
    REPO,
    fleet,
    logto,
    stored,
)

AGE_KEY = "stand-in-age-key"


def test_fleet_issue_runs_on_an_injected_age_key_with_no_key_file(fleet):  # noqa: F811
    """The stand-in sops refuses a SOPS_AGE_KEY_FILE that does not exist, as sops does."""
    proc = fleet("issue", SOPS_AGE_KEY=AGE_KEY)
    assert proc.returncode == 0, proc.stderr
    assert stored(fleet, "FLEET_AGENT_CLIENT_SECRET") == GATE_SECRET


def test_fleet_issue_works_from_a_private_copy_of_the_script(
    fleet,  # noqa: F811
    tmp_path,
    monkeypatch,
):
    """The checkout is the working folder, not the folder of the script."""
    lone = tmp_path / "private" / "fleet-agent.sh"
    lone.parent.mkdir()
    lone.write_bytes(FLEET_SH.read_bytes())
    monkeypatch.chdir(REPO)
    proc = fleet("issue", script=lone, SOPS_AGE_KEY=AGE_KEY)
    assert proc.returncode == 0, proc.stderr
    assert stored(fleet, "FLEET_AGENT_CLIENT_SECRET") == GATE_SECRET
