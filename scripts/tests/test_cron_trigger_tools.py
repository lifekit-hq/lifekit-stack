"""The tools a cron trigger script calls (scripts/cron/trigger_tools.py), as the
reconciler holds them to the row's toolsAllow.

OpenClaw gives a trigger script only the tools its row's toolsAllow grants, and
its save check lets built-in tools such as exec through, so a gate the row does
not grant saves and fails on every tick (docs/runbook.md, "What gating the mail
reader takes"). The reconciler refuses such a row.

The reconciler runs against fake_cron_gateway.py, through test_cron_reconcile's Box.
"""

from __future__ import annotations

import pytest
import yaml
from test_cron_reconcile import MODEL, REPO, Box, reconcile, table

import trigger_tools


def test_the_mail_gate_on_the_gmail_only_reader_row_is_a_bad_manifest(tmp_path):
    # The pairing the runbook rules out: mail.js runs door.py through exec, and
    # the reader row allows only its two Gmail reads.
    declared = yaml.safe_load(reconcile.MANIFEST.read_text())
    (row,) = [j for j in declared["jobs"] if j["name"] == "needs-you-mail-reader"]
    path, source = "gates/needs-you-mail/mail.js", "scripts/doc-door-gate/mail.js"
    row["trigger"] = {
        "script": f"/home/node/.openclaw/{path}",
        "source": source,
        "install": [{"source": source, "path": path}],
    }
    box = Box(tmp_path, manifest=yaml.safe_dump({**declared, "jobs": [row]}))
    for mode in ("--check", "apply"):
        r = box.run(mode)
        assert r.returncode == 2, r.stdout + r.stderr
        assert (
            "needs-you-mail-reader: trigger scripts/doc-door-gate/mail.js calls exec,"
            " which turn.tools" in r.stderr
        ), r.stderr
    assert box.writes() == []
    assert list(box.state.iterdir()) == []


@pytest.mark.parametrize(
    "allow,include,refused",
    [
        (["read"], None, True),
        (["read"], ["exec"], False),
        (["*"], None, False),
        (None, None, False),
    ],
)
def test_a_hand_made_row_whose_live_tools_do_not_grant_its_gate_is_refused(
    tmp_path, allow, include, refused
):
    # ledger-pulse declares gate.js, which calls exec, and leaves its tools to
    # the live row. A live list without exec, and no tools_include adding it,
    # is drift that apply leaves alone; no list, or "*", grants exec.
    declared = yaml.safe_load(reconcile.MANIFEST.read_text())
    (row,) = [j for j in declared["jobs"] if j["name"] == "ledger-pulse"]
    if include:
        row["turn"]["tools_include"] = include
    box = Box(tmp_path, manifest=yaml.safe_dump({**declared, "jobs": [row]}))
    payload = {"kind": "agentTurn", "message": "Pulse.", "model": MODEL}
    if allow is not None:
        payload["toolsAllow"] = allow
    box.add_raw({"id": "lp1", "name": "ledger-pulse", "payload": payload})
    why = (
        "trigger scripts/finance-pulse-gate/gate.js calls exec, which toolsAllow"
        " ['read'] does not grant"
    )
    r = box.run("apply")
    if refused:
        assert r.returncode == 1, r.stdout + r.stderr
        assert f"skip ledger-pulse: {why}" in r.stdout, r.stdout
        assert [w for w in box.writes() if "lp1" in w] == []
        state, detail = table(box.run("--check"))["ledger-pulse"]
        assert state == "drift" and why in detail, detail
    else:
        assert r.returncode == 0, r.stdout + r.stderr
        gate = (REPO / "scripts/finance-pulse-gate/gate.js").read_text()
        assert box.jobs()["ledger-pulse"]["trigger"] == {"script": gate}


# Two trigger scripts from OpenClaw 2026.12.14's docs
# (docs/automation/cron-jobs/schedules.md, "Event triggers (condition watchers)").
DOCS_CI_GATE = """
const repo = "owner/repo";
const pr = 123;
async function readJson(command) {
  const response = await exec({ command });
  if (response.status !== "completed" || response.exitCode !== 0) {
    // A failed evaluation records only this message, so say what failed in it.
    const output = String(response.message || response.aggregated || "").slice(-200);
    throw new Error("CI observation failed (exit " + response.exitCode + "): " + output);
  }
  return JSON.parse(response.aggregated);
}
const { headRefOid: head } = await readJson(
  "gh pr view " + pr + " --repo " + repo + " --json headRefOid",
);
const pages = await readJson(
  "gh api repos/" + repo + "/commits/" + head + "/check-runs --paginate --slurp",
);
const checks = pages
  .flatMap((page) => page.check_runs)
  .map((check) => ({
    id: check.id,
    name: check.name,
    appId: check.app.id,
    head: check.head_sha,
    status: check.status,
    conclusion: check.conclusion,
  }))
  .sort((a, b) => a.id - b.id);
const commitStatus = await readJson("gh api repos/" + repo + "/commits/" + head + "/status");
const contexts = commitStatus.statuses
  .map((status) => ({
    id: status.id,
    context: status.context,
    state: status.state,
  }))
  .sort((a, b) => a.context.localeCompare(b.context));
const observed = { head, checks, contexts };
const changed = JSON.stringify(observed) !== JSON.stringify(trigger.state);
return {
  fire: changed,
  ...(changed
    ? { message: "PR " + pr + " CI observation changed: " + JSON.stringify(observed) }
    : {}),
  state: observed,
};
"""
DOCS_MCP_GATE = """
const { structuredContent } = await MCP.wisprFlow.searchMeetings({
  since: trigger.state?.cursor,
});
const meetings = structuredContent?.meetings ?? [];
if (meetings.length === 0) return { fire: false };
return {
  fire: true,
  message: `${meetings.length} new meetings`,
  state: { cursor: meetings.at(-1).id },
};
"""


@pytest.mark.parametrize(
    "script,allow,gaps",
    [
        # readJson is the script's own function; its exec is the one tool call.
        (DOCS_CI_GATE, ["exec"], []),
        (DOCS_CI_GATE, ["EXEC"], []),
        (DOCS_CI_GATE, ["read"], ["exec"]),
        (DOCS_CI_GATE, [], ["exec"]),
        # MCP reaches only a server toolsAllow names by prefix, and a "*" or a
        # missing list opens none.
        (DOCS_MCP_GATE, ["wispr-flow__search_meetings"], []),
        (DOCS_MCP_GATE, ["wispr-flow__*"], []),
        (
            DOCS_MCP_GATE,
            ["wispr-flow__list_meetings"],
            ["MCP.wisprFlow.searchMeetings"],
        ),
        (DOCS_MCP_GATE, ["*"], ["MCP.wisprFlow.searchMeetings"]),
        (DOCS_MCP_GATE, None, ["MCP.wisprFlow.searchMeetings"]),
        (
            DOCS_MCP_GATE.replace("MCP.wisprFlow", 'MCP["wispr-flow"]'),
            ["wispr-flow__*"],
            ["MCP other than as MCP.<server>"],
        ),
    ],
)
def test_the_calls_a_trigger_makes_are_read_against_tools_allow(script, allow, gaps):
    assert trigger_tools.trigger_tool_gaps(script, allow) == gaps
