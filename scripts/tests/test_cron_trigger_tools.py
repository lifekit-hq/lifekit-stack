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


# --- a trigger's exec commands, held to its agent's exec grants ---------------
# The bug: Ledger went to ask on a miss on Dec 23, 2026 with exec grants for the
# vault's log.sh only, so every ledger-pulse tick had the gate's exec denied
# ("exec denied: Automation runs cannot wait for interactive exec approval")
# and the pulse sent nothing; no check read the commands a trigger runs.

PULSE = "python3 /home/node/.openclaw/gates/ledger-pulse/pulse_gate.py check"
WATCH = "python3 /home/node/.openclaw/gates/watch-list/watch.py"
GATE = "scripts/finance-pulse-gate/gate.js"


def pulse_box(tmp_path, row_edit=lambda row: None) -> Box:
    declared = yaml.safe_load(reconcile.MANIFEST.read_text())
    (row,) = [j for j in declared["jobs"] if j["name"] == "ledger-pulse"]
    row_edit(row)
    return Box(tmp_path, manifest=yaml.safe_dump({**declared, "jobs": [row]}))


def agents_as_when_the_pulse_was_denied(tmp_path) -> str:
    """scripts/agents/manifest.yaml with Ledger's grants as they stood from
    Dec 23, 2026: the vault's log.sh, direct or through sh."""
    data = yaml.safe_load((REPO / "scripts/agents/manifest.yaml").read_text())
    (ledger,) = [a for a in data["agents"] if a["name"] == "finance"]
    ledger["exec_grants"] = [
        g
        for g in ledger["exec_grants"]
        if "/home/node/memory/bin/log"
        in g["pattern"] + g["argPattern"].replace("\\", "")
    ]
    assert len(ledger["exec_grants"]) == 2  # a reworded grant finds none
    path = tmp_path / "agents.yaml"
    path.write_text(yaml.safe_dump(data))
    return str(path)


def test_a_trigger_command_its_agents_grants_do_not_cover_is_a_bad_manifest(tmp_path):
    box = pulse_box(tmp_path)
    agents = agents_as_when_the_pulse_was_denied(tmp_path)
    for mode in ("--check", "apply"):
        r = box.run(mode, AGENTS_MANIFEST=agents)
        assert r.returncode == 2, r.stdout + r.stderr
        assert (
            f"ledger-pulse: trigger {GATE} runs {PULSE!r}, {WATCH!r}, which no exec"
            " grant of agent finance in scripts/agents/manifest.yaml covers"
        ) in r.stderr, r.stderr
    assert box.writes() == []
    assert list(box.state.iterdir()) == []


def test_a_row_whose_trigger_runs_exec_names_its_agent(tmp_path):
    # ledger-pulse as declared before this check: a hand-made row naming no agent,
    # so no grants could be read for its gate.
    box = pulse_box(tmp_path, lambda row: row.pop("agent"))
    r = box.run("--check")
    assert r.returncode == 2, r.stdout + r.stderr
    assert (
        f"ledger-pulse: trigger {GATE} runs exec, so the row names its agent"
        in r.stderr
    )


@pytest.mark.parametrize(
    "call",
    [
        "exec({ command: `python3 ${PULSE_GATE} check` })",
        'exec({ command: "python3 " + PULSE_GATE + " check" })',
        "exec({ command: cmd })",
        "exec(cmd)",
    ],
)
def test_an_exec_command_the_check_cannot_read_is_never_taken_as_granted(call):
    # Built at run time, the command is the granted one, so only a check that
    # refuses what it cannot read keeps a denied command out.
    source = (
        'const PULSE_GATE = "/home/node/.openclaw/gates/ledger-pulse/pulse_gate.py";\n'
        "const cmd = `python3 ${PULSE_GATE} check`;\n"
        f"const res = await {call};\n"
        "return { fire: false };\n"
    )
    grants = [{"pattern": "python3", "argPattern": PULSE.split(" ", 1)[1]}]
    assert trigger_tools.trigger_exec_gaps(source, grants) == [
        "an exec command that is not one plain string"
    ]
