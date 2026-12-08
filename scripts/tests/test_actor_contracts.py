"""The actor contracts lint (scripts/lint/actor-contracts.py).

What this file pins: an actor (agent, cron row, unit) with no contract fails; a
contract store or path outside the Data flow table fails, and a provisional row in the
allowlist lets it pass; a unit write its contract does not declare fails and passes
once declared; the gateway's vault mount must be read-only, with every read-write path
under it declared by an agent; an agent with no direct file write must deny the file
write tools; a pending write (one a mount blocks) passes as a note only with a follow-up
issue, while it is blocked, and counts as no write for mounts, cron rows or smokes; an
actor defined in another repository (external-contracts.yaml) is checked against the same
vocabulary, read from its repository or a --contract file, and is missing unless its row
still carries `awaiting`; and the smoke definitions name a declared path and a refused one.
The fixtures are a synthetic repo and map; the last tests read this repo itself (no map:
the mount, missing and tools rules only).
"""

from __future__ import annotations

import datetime as dt
import importlib.util
import json
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "scripts/lint/actor-contracts.py"
TODAY = dt.date(2026, 12, 8)

spec = importlib.util.spec_from_file_location("actor_contracts", SCRIPT)
ac = importlib.util.module_from_spec(spec)
sys.modules["actor_contracts"] = ac
spec.loader.exec_module(ac)

MAP = """\
# System map

## Data flow

| Store | Path | Format | Writer | Readers | Exposure | Owning repo |
| --- | --- | --- | --- | --- | --- | --- |
| vault | `/srv/memory` (dsdevq/memory) | md | memory-sync | all | vault | memory |
| learning-record | `/srv/memory/domains/learning/learning.md` (Artefact record) | md table | record.py | learnclaw | vault | memory |
| gauges | `/var/lib/node_exporter/textfile` | prom text | gauge timers | prometheus | api | lifekit-stack |
| fleet-view | `/var/lib/lifekit-fleet` | fleet-status-page.v1 | fleet-publisher | dashboard | publisher | lifekit-stack |
| kit-state | `kit/workspace/state/{deadlines,heartbeat}.json` | json, text | Kit | Kit | private | Kit workspace |
| fm-status | `<home>/state/<task>.status` | text lines | crewmates | firstmate | publisher | firstmate |

## Next section
"""

COMPOSE = """\
services:
  openclaw-gateway:
    image: x
    volumes:
      - ${LIFEKIT_LIFE_DIR:-/srv/memory}:/home/node/memory:ro
      - ${LIFEKIT_LIFE_DIR:-/srv/memory}/domains/learning:/home/node/memory/domains/learning
      - /srv/openclaw/config:/home/node/.openclaw
  openclaw-cli:
    image: x
    volumes:
      - ${LIFEKIT_LIFE_DIR:-/srv/memory}:/home/node/memory:ro
      - ${LIFEKIT_LIFE_DIR:-/srv/memory}/domains/learning:/home/node/memory/domains/learning
"""

MANIFEST = """\
jobs:
  - name: weekly
    agent: learnclaw
    enabled: true
"""

UNIT = """\
[Service]
User=lifekit
ProtectSystem=strict
ReadWritePaths=/var/lib/node_exporter/textfile
ExecStart=/usr/local/bin/gauge.sh /var/lib/node_exporter/textfile
"""


def agent_json(aid: str, deny: list[str] | None = None) -> str:
    tools = {"deny": deny} if deny is not None else {}
    return json.dumps({"agents": {"entries": {aid: {"tools": tools}}}})


LEARNCLAW = """\
## learnclaw

### Reads

| Store | Path | Format |
| --- | --- | --- |
| vault | `/srv/memory` | md |

### Writes

| Store | Path | Format | Writer |
| --- | --- | --- | --- |
| learning-record | `/srv/memory/domains/learning/learning.md` | md table | record.py |
| kit-state | `kit/workspace/state/{deadlines,heartbeat}.json` | json | |

### Never touches

| Store | Path |
| --- | --- |
| vault | `/srv/memory/system` |
"""

READER = """\
## reader

### Never touches

| Store | Path |
| --- | --- |
| vault | `/srv/memory` |
"""

CRON = """\
## weekly

### Writes

| Store | Path | Format | Writer |
| --- | --- | --- | --- |
| learning-record | `/srv/memory/domains/learning/learning.md` | md table | record.py |
"""

UNIT_CONTRACT = """\
## gauge.service

### Writes

| Store | Path | Format | Writer |
| --- | --- | --- | --- |
| gauges | `/var/lib/node_exporter/textfile` | prom text | gauge.sh |

### Never touches

| Store | Path |
| --- | --- |
| vault | `/srv/memory` |
"""


def put(root: Path, rel: str, text: str) -> Path:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)
    return p


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    put(tmp_path, "compose/openclaw/docker-compose.yml", COMPOSE)
    put(tmp_path, "scripts/cron/manifest.yaml", MANIFEST)
    put(tmp_path, "scripts/cron/data-contract.md", CRON)
    put(tmp_path, "defaults/agents/learnclaw/agent.json", agent_json("learnclaw"))
    put(tmp_path, "defaults/agents/learnclaw/data-contract.md", LEARNCLAW)
    put(
        tmp_path,
        "defaults/agents/reader/agent.json",
        agent_json("reader", ["group:fs", "group:web"]),
    )
    put(tmp_path, "defaults/agents/reader/data-contract.md", READER)
    put(tmp_path, "scripts/gauge/gauge.service", UNIT)
    put(tmp_path, "scripts/gauge/data-contract.md", UNIT_CONTRACT)
    put(tmp_path, "map.md", MAP)
    put(tmp_path, "allow.yaml", "stores: []\n")
    put(tmp_path, "external.yaml", "actors: []\n")
    return tmp_path


def run(repo: Path, capsys, *extra: str) -> tuple[int, str]:
    rc = ac.main(
        [
            "--repo",
            str(repo),
            "--map",
            str(repo / "map.md"),
            "--allowlist",
            str(repo / "allow.yaml"),
            "--today",
            TODAY.isoformat(),
            "--external",
            str(repo / "external.yaml"),
            *extra,
        ]
    )
    return rc, capsys.readouterr().out


def test_a_complete_fleet_passes(repo, capsys):
    rc, out = run(repo, capsys)
    assert rc == 0, out
    assert "actor-contracts: ok" in out
    assert "2 agent(s), 1 cron row(s), 1 unit(s)" in out


def test_an_undeclared_unit_write_fails_then_passes_once_declared(repo, capsys):
    put(
        repo,
        "scripts/gauge/gauge.service",
        UNIT.replace(
            "ReadWritePaths=/var/lib/node_exporter/textfile",
            "ReadWritePaths=/var/lib/node_exporter/textfile /var/lib/lifekit-fleet",
        ),
    )
    rc, out = run(repo, capsys)
    assert rc == 1
    assert (
        "FAIL undeclared: scripts/gauge/gauge.service: ReadWritePaths `/var/lib/lifekit-fleet`"
        in out
    )
    put(
        repo,
        "scripts/gauge/data-contract.md",
        UNIT_CONTRACT.replace(
            "| gauges | `/var/lib/node_exporter/textfile` | prom text | gauge.sh |",
            "| gauges | `/var/lib/node_exporter/textfile` | prom text | gauge.sh |\n"
            "| fleet-view | `/var/lib/lifekit-fleet` | fleet-status-page.v1 | gauge.sh |",
        ),
    )
    rc, out = run(repo, capsys)
    assert rc == 0, out


def test_a_sandbox_wider_than_the_declared_write_fails(repo, capsys):
    put(
        repo,
        "scripts/gauge/data-contract.md",
        UNIT_CONTRACT.replace(
            "`/var/lib/node_exporter/textfile`",
            "`/var/lib/node_exporter/textfile/gauge.prom`",
        ),
    )
    rc, out = run(repo, capsys)
    assert rc == 1
    assert (
        "ReadWritePaths `/var/lib/node_exporter/textfile` is not in its Writes" in out
    )


def test_a_not_read_row_pins_no_format(repo, capsys):
    put(
        repo,
        "map.md",
        MAP.replace(
            "| gauges | `/var/lib/node_exporter/textfile` | prom text |",
            "| gauges | `/var/lib/node_exporter/textfile` | not read |",
        ),
    )
    rc, out = run(repo, capsys)
    assert rc == 0, out


def test_an_execstart_store_path_must_be_read_or_written(repo, capsys):
    put(
        repo,
        "scripts/gauge/gauge.service",
        UNIT.replace(
            "gauge.sh /var/lib/node_exporter/textfile\n",
            "gauge.sh /var/lib/node_exporter/textfile --cache /var/lib/lifekit-fleet/c.json\n",
        ),
    )
    rc, out = run(repo, capsys)
    assert rc == 1
    assert "ExecStart path `/var/lib/lifekit-fleet/c.json` is in neither" in out


def test_every_actor_needs_a_contract(repo, capsys):
    (repo / "defaults/agents/reader/data-contract.md").unlink()
    put(repo, "scripts/other/other.service", UNIT)
    put(
        repo,
        "scripts/cron/manifest.yaml",
        MANIFEST + "  - name: daily\n    agent: reader\n",
    )
    put(repo, "scripts/gauge/data-contract.md", UNIT_CONTRACT + "\n## gone.service\n")
    rc, out = run(repo, capsys)
    assert rc == 1
    assert "FAIL missing: defaults/agents/reader: no `## reader` section" in out
    assert (
        "FAIL missing: scripts/other/other.service: no `## other.service` section"
        in out
    )
    assert "row daily has no `## daily` section" in out
    assert "section `gone.service` names no actor beside it" in out


def test_a_store_outside_the_table_fails_unless_provisional(repo, capsys):
    put(
        repo,
        "defaults/agents/learnclaw/data-contract.md",
        LEARNCLAW.replace(
            "| kit-state |",
            "| agent-notes | `/srv/openclaw/config/agents/learnclaw/workspace/memory` | md | |\n| kit-state |",
        ),
    )
    rc, out = run(repo, capsys)
    assert rc == 1
    assert "store `agent-notes` has no Data flow row" in out
    put(
        repo,
        "allow.yaml",
        "rows:\n  - store: agent-notes\n    path: /srv/openclaw/config/agents/{career,learnclaw}/workspace/memory\n"
        "    format: md\n    reason: test\n    remove_by: 2026-12-01\n",
    )
    rc, out = run(repo, capsys)
    assert rc == 0, out
    assert "provisional row EXPIRED (remove by 2026-12-01): agent-notes" in out


def test_a_path_or_format_outside_the_row_fails(repo, capsys):
    put(
        repo,
        "scripts/gauge/data-contract.md",
        UNIT_CONTRACT.replace(
            "| gauges | `/var/lib/node_exporter/textfile` | prom text | gauge.sh |",
            "| gauges | `/var/lib/node_exporter/textfile` | json | gauge.sh |\n"
            "| gauges | `/var/lib/other` | prom text | gauge.sh |",
        ),
    )
    rc, out = run(repo, capsys)
    assert rc == 1
    assert "format `json` is not one row `gauges` names (prom text)" in out
    assert "path `/var/lib/other` is not row `gauges`'s path" in out


def test_the_vault_must_be_read_only_in_the_gateway(repo, capsys):
    put(
        repo,
        "compose/openclaw/docker-compose.yml",
        COMPOSE.replace(":/home/node/memory:ro", ":/home/node/memory", 1),
    )
    rc, out = run(repo, capsys)
    assert rc == 1
    assert (
        "services.openclaw-gateway: the vault /srv/memory is mounted read-write" in out
    )
    assert "services.openclaw-cli" not in out


def test_a_read_write_vault_path_needs_an_agent_that_declares_it(repo, capsys):
    put(
        repo,
        "compose/openclaw/docker-compose.yml",
        COMPOSE.replace(
            "      - /srv/openclaw/config:/home/node/.openclaw\n",
            "      - /srv/openclaw/config:/home/node/.openclaw\n"
            "      - /srv/memory/agents/finance/memory:/home/node/.openclaw/agents/finance/workspace/memory\n",
        ),
    )
    rc, out = run(repo, capsys)
    assert rc == 1
    assert "read-write `/srv/memory/agents/finance/memory:" in out
    assert "no agent declares a write there" in out


def test_a_read_write_vault_bind_wider_than_its_write_fails(repo, capsys):
    # Issue 918: binding all of domains/ read-write for one page there leaves every
    # other domains/*.md page writable; the bind is the page's own directory.
    wide = COMPOSE.replace(
        "}/domains/learning:/home/node/memory/domains/learning",
        "}/domains:/home/node/memory/domains",
    )
    put(repo, "compose/openclaw/docker-compose.yml", wide)
    rc, out = run(repo, capsys)
    assert rc == 1
    assert (
        "read-write `/srv/memory/domains:/home/node/memory/domains` is wider than the "
        "vault write it serves: bind only `/srv/memory/domains/learning`"
    ) in out


def test_a_declared_vault_write_the_gateway_mounts_read_only_fails(repo, capsys):
    put(
        repo,
        "compose/openclaw/docker-compose.yml",
        COMPOSE.replace(
            "      - ${LIFEKIT_LIFE_DIR:-/srv/memory}/domains/learning:/home/node/memory/domains/learning\n",
            "",
            1,
        ),
    )
    rc, out = run(repo, capsys)
    assert rc == 1
    assert (
        "declares a vault write `/srv/memory/domains/learning/learning.md` the gateway mounts read-only"
        in out
    )


def test_an_agent_with_no_direct_write_must_deny_the_write_tools(repo, capsys):
    put(repo, "defaults/agents/reader/agent.json", agent_json("reader", ["group:web"]))
    rc, out = run(repo, capsys)
    assert rc == 1
    assert "FAIL tools: defaults/agents/reader/agent.json" in out
    put(
        repo,
        "defaults/agents/reader/agent.json",
        agent_json("reader", ["write", "edit", "apply_patch"]),
    )
    rc, out = run(repo, capsys)
    assert rc == 0, out


def test_a_cron_row_writes_only_what_its_agent_declares(repo, capsys):
    put(
        repo,
        "scripts/cron/data-contract.md",
        CRON + "| gauges | `/var/lib/node_exporter/textfile` | prom text | x |\n",
    )
    rc, out = run(repo, capsys)
    assert rc == 1
    assert (
        "row weekly writes `gauges` `/var/lib/node_exporter/textfile`, which agent learnclaw does not declare"
        in out
    )
    put(
        repo,
        "scripts/cron/manifest.yaml",
        MANIFEST.replace("enabled: true", "enabled: false"),
    )
    rc, out = run(repo, capsys)
    assert rc == 0, out
    assert "paused: scripts/cron/data-contract.md" in out


def test_a_row_without_an_agent_needs_runs_as(repo, capsys):
    put(
        repo,
        "scripts/cron/manifest.yaml",
        "jobs:\n  - name: weekly\n    create: false\n",
    )
    rc, out = run(repo, capsys)
    assert rc == 1
    assert "add `Runs as: <agent>`" in out
    put(
        repo,
        "scripts/cron/data-contract.md",
        CRON.replace("## weekly\n", "## weekly\n\nRuns as: learnclaw\n"),
    )
    rc, out = run(repo, capsys)
    assert rc == 0, out


def test_a_write_under_never_touches_fails(repo, capsys):
    put(
        repo,
        "defaults/agents/learnclaw/data-contract.md",
        LEARNCLAW.replace("`/srv/memory/system`", "`/srv/memory/domains`"),
    )
    rc, out = run(repo, capsys)
    assert rc == 1
    assert (
        "`/srv/memory/domains/learning/learning.md` is under never-touched `/srv/memory/domains`"
        in out
    )


PENDING = """\

### Pending writes

| Store | Path | Format | Writer | Reason |
| --- | --- | --- | --- | --- |
| vault | `/srv/memory/log.md` | md | bin/log.sh | blocked: the vault is mounted read-only (issue 917) |
"""


def test_a_pending_vault_write_passes_as_a_note_and_fails_once_it_is_a_write(
    repo, capsys
):
    put(repo, "defaults/agents/reader/data-contract.md", READER + PENDING)
    rc, out = run(repo, capsys)
    assert rc == 0, out
    assert (
        "pending: defaults/agents/reader/data-contract.md:13: vault `/srv/memory/log.md`"
        in out
    )
    assert ac.main(["--repo", str(repo), "--smokes"]) == 0
    smokes = {s["agent"]: s for s in json.loads(capsys.readouterr().out)}
    assert smokes["reader"]["allowed"] is None

    put(
        repo,
        "defaults/agents/reader/data-contract.md",
        READER + PENDING.replace("### Pending writes", "### Writes"),
    )
    rc, out = run(repo, capsys)
    assert rc == 1
    assert (
        "declares a vault write `/srv/memory/log.md` the gateway mounts read-only"
        in out
    )


def test_a_pending_write_needs_an_issue_and_must_be_blocked(repo, capsys):
    put(
        repo,
        "defaults/agents/reader/data-contract.md",
        READER + PENDING.replace(" (issue 917)", ""),
    )
    rc, out = run(repo, capsys)
    assert rc == 1
    assert "pending write `/srv/memory/log.md` names no follow-up issue" in out

    put(
        repo,
        "defaults/agents/reader/data-contract.md",
        READER
        + PENDING.replace("/srv/memory/log.md", "/srv/memory/domains/learning/log.md"),
    )
    rc, out = run(repo, capsys)
    assert rc == 1
    assert (
        "pending vault write `/srv/memory/domains/learning/log.md` is under a read-write mount"
        in out
    )


def test_a_pending_write_unlocks_no_mount_and_covers_no_cron_write(repo, capsys):
    put(repo, "defaults/agents/reader/data-contract.md", READER + PENDING)
    put(
        repo,
        "compose/openclaw/docker-compose.yml",
        COMPOSE.replace(
            "      - /srv/openclaw/config:/home/node/.openclaw\n",
            "      - /srv/openclaw/config:/home/node/.openclaw\n"
            "      - /srv/memory/log.md:/home/node/memory/log.md\n",
        ),
    )
    rc, out = run(repo, capsys)
    assert rc == 1
    assert (
        "read-write `/srv/memory/log.md:/home/node/memory/log.md` is under the vault"
        in out
    )

    put(repo, "compose/openclaw/docker-compose.yml", COMPOSE)
    put(
        repo,
        "scripts/cron/data-contract.md",
        CRON.replace("## weekly\n", "## weekly\n\nRuns as: reader\n").replace(
            "| learning-record | `/srv/memory/domains/learning/learning.md` | md table | record.py |\n",
            "| vault | `/srv/memory/log.md` | md | bin/log.sh |\n",
        ),
    )
    put(repo, "scripts/cron/manifest.yaml", "jobs:\n  - name: weekly\n")
    rc, out = run(repo, capsys)
    assert rc == 1
    assert (
        "row weekly writes `vault` `/srv/memory/log.md`, which agent reader does not declare"
        in out
    )
    put(
        repo,
        "scripts/cron/data-contract.md",
        "## weekly\n\nRuns as: reader\n" + PENDING,
    )
    rc, out = run(repo, capsys)
    assert rc == 0, out
    assert "pending: scripts/cron/data-contract.md" in out


def test_smokes_name_a_declared_path_and_a_refused_one(repo, capsys):
    rc = ac.main(["--repo", str(repo), "--smokes"])
    smokes = {s["agent"]: s for s in json.loads(capsys.readouterr().out)}
    assert rc == 0
    learnclaw = smokes["learnclaw"]
    assert learnclaw["class"] == "agent" and learnclaw["mechanism"] == "mount"
    assert learnclaw["allowed"]["path"] == "/home/node/memory/domains/learning"
    assert learnclaw["refused"]["path"] == "/home/node/memory/system"
    assert learnclaw["refused"]["command"].startswith(
        "docker exec openclaw-openclaw-gateway-1 sh -c "
    )
    assert smokes["reader"]["allowed"] is None
    gauge = smokes["gauge"]
    assert gauge["class"] == "unit" and gauge["mechanism"] == "fs-sandbox"
    assert "--uid=lifekit" in gauge["allowed"]["command"]
    assert (
        "ReadWritePaths=/var/lib/node_exporter/textfile" in gauge["allowed"]["command"]
    )
    assert gauge["refused"]["path"] == "/srv/memory"
    assert gauge["user"] == "lifekit"
    assert gauge["read_write_paths"] == ["/var/lib/node_exporter/textfile"]
    # A cron row probes its own write in the gateway, as its agent, against
    # its agent's never-touched path (issue 918: one smoke per actor class).
    weekly = smokes["weekly"]
    assert weekly["class"] == "cron" and weekly["runs_as"] == "learnclaw"
    assert weekly["allowed"]["path"] == "/home/node/memory/domains/learning"
    assert weekly["refused"]["path"] == learnclaw["refused"]["path"]
    for s in (learnclaw, weekly, gauge):
        for side in ("allowed", "refused"):
            argv = shlex.split(s[side]["command"])
            assert argv[-4:] == ["-c", ac.PROBE_SH, "sh", s[side]["path"]]


def test_a_unit_smoke_refuses_a_never_path_outside_its_own_sandbox(repo, capsys):
    # The unit may write the whole vault, so a refused probe under it would
    # land (exit 0) every run: the smoke takes the next never path instead.
    put(
        repo,
        "scripts/gauge/gauge.service",
        UNIT + "ReadWritePaths=/srv/memory\n",
    )
    put(
        repo,
        "scripts/gauge/data-contract.md",
        UNIT_CONTRACT.replace(
            "| gauges | `/var/lib/node_exporter/textfile` | prom text | gauge.sh |",
            "| gauges | `/var/lib/node_exporter/textfile` | prom text | gauge.sh |\n"
            "| vault | `/srv/memory` | md | gauge.sh |",
        ).replace(
            "| vault | `/srv/memory` |\n",
            "| learning-record | `/srv/memory/domains/learning/learning.md` |\n"
            "| fleet-view | `/var/lib/lifekit-fleet` |\n",
        ),
    )
    ac.main(["--repo", str(repo), "--smokes"])
    gauge = {s["agent"]: s for s in json.loads(capsys.readouterr().out)}["gauge"]
    assert "/srv/memory" in gauge["read_write_paths"]
    assert gauge["refused"]["path"] == "/var/lib/lifekit-fleet"


def test_this_repo_unit_smokes_refuse_a_path_their_sandbox_does_not_grant(capsys):
    assert ac.main(["--repo", str(REPO), "--smokes"]) == 0
    units = [s for s in json.loads(capsys.readouterr().out) if s["class"] == "unit"]
    assert units

    def under(path, roots):
        return any(path == p or path.startswith(p.rstrip("/") + "/") for p in roots)

    for s in units:
        refused = s["refused"]["path"]
        granted = under(refused, s["read_write_paths"])
        assert not granted or under(refused, s["read_only_paths"]), s
    flush = {s["agent"]: s for s in units}["lifekit-vault-log-flush"]
    # Issue 959: the unit may write the vault but not the learning record's
    # directory, so the smoke probes that directory and expects a refusal.
    assert flush["read_only_paths"] == ["/srv/memory/domains/learning"]
    assert flush["refused"]["path"] == "/srv/memory/domains/learning"
    argv = shlex.split(flush["refused"]["command"])
    assert "ReadOnlyPaths=/srv/memory/domains/learning" in argv


def test_a_unit_smoke_probes_a_never_path_its_read_only_paths_narrow(repo, capsys):
    put(
        repo,
        "scripts/gauge/gauge.service",
        UNIT
        + "ReadWritePaths=/srv/memory\nReadOnlyPaths=-/srv/memory/domains/learning\n",
    )
    put(
        repo,
        "scripts/gauge/data-contract.md",
        UNIT_CONTRACT.replace(
            "| gauges | `/var/lib/node_exporter/textfile` | prom text | gauge.sh |",
            "| gauges | `/var/lib/node_exporter/textfile` | prom text | gauge.sh |\n"
            "| vault | `/srv/memory` | md | gauge.sh |",
        ).replace(
            "| vault | `/srv/memory` |\n",
            "| learning-record | `/srv/memory/domains/learning/learning.md` |\n"
            "| fleet-view | `/var/lib/lifekit-fleet` |\n",
        ),
    )
    ac.main(["--repo", str(repo), "--smokes"])
    gauge = {s["agent"]: s for s in json.loads(capsys.readouterr().out)}["gauge"]
    assert gauge["read_only_paths"] == ["/srv/memory/domains/learning"]
    assert gauge["refused"]["path"] == "/srv/memory/domains/learning"


def test_a_paused_cron_row_has_no_smoke(repo, capsys):
    put(repo, "scripts/cron/manifest.yaml", MANIFEST.replace("true", "false"))
    ac.main(["--repo", str(repo), "--smokes"])
    smokes = {s["agent"]: s for s in json.loads(capsys.readouterr().out)}
    assert "weekly" not in smokes and "learnclaw" in smokes


# --- actors defined in another repository --------------------------------------

WORKER = """\
## worker

### Writes

| Store | Path | Format | Writer |
| --- | --- | --- | --- |
| fm-status | `<home>/state/<task>.status` | text lines | |

### Never touches

| Store | Path |
| --- | --- |
| vault | `/srv/memory` |
"""

REGISTRY = """\
actors:
  - actor: worker
    repo: {repo}
    path: data-contract.md
"""

AWAITING = """\
    awaiting:
      reason: the table lands there (issue 919)
      remove_by: {due}
"""


def test_an_external_contract_is_checked_against_the_same_vocabulary(repo, capsys):
    put(repo, "external.yaml", REGISTRY.format(repo="owner/worker"))
    worker = put(repo, "worker.md", WORKER)
    rc, out = run(repo, capsys, "--contract", f"worker={worker}")
    assert rc == 0, out
    assert "1 external actor(s); 5 contract(s)" in out

    put(
        repo,
        "worker.md",
        WORKER.replace(
            "| fm-status |",
            "| fm-scratch | `<home>/data/<task>/scratch` | md | |\n| fm-status |",
        ),
    )
    rc, out = run(repo, capsys, "--contract", f"worker={worker}")
    assert rc == 1
    assert (
        f"FAIL vocabulary: {worker}:7: store `fm-scratch` has no Data flow row" in out
    )

    put(repo, "worker.md", WORKER + "\n## other\n")
    rc, out = run(repo, capsys, "--contract", f"worker={worker}")
    assert rc == 1
    assert "section `other` names no actor beside it" in out


def test_an_external_actor_without_its_table_fails_unless_awaiting(repo, capsys):
    put(repo, "external.yaml", REGISTRY.format(repo="owner/worker"))
    empty = put(repo, "worker.md", "# nothing yet\n")
    rc, out = run(repo, capsys, "--contract", f"worker={empty}")
    assert rc == 1
    assert "FAIL missing: owner/worker:data-contract.md: no `## worker` section" in out

    gone = repo / "gone"
    put(
        repo,
        "external.yaml",
        REGISTRY.format(repo=gone) + AWAITING.format(due="2026-12-01"),
    )
    rc, out = run(repo, capsys)
    assert rc == 0, out
    assert (
        "awaiting EXPIRED (remove by 2026-12-01): external worker "
        f"({gone}:data-contract.md) - the table lands there (issue 919)"
    ) in out


def test_awaiting_does_not_excuse_a_broken_draft(repo, capsys):
    put(
        repo,
        "external.yaml",
        REGISTRY.format(repo="owner/worker") + AWAITING.format(due="2027-02-26"),
    )
    empty = put(repo, "worker.md", "# nothing yet\n")
    rc, out = run(repo, capsys, "--contract", f"worker={empty}")
    assert rc == 1
    assert f"no `## worker` section in {empty}" in out

    typo = repo / "wroker.md"
    rc, out = run(repo, capsys, "--contract", f"worker={typo}")
    assert rc == 1
    assert f"FAIL missing: owner/worker:data-contract.md: cannot read {typo}:" in out


def test_an_external_contract_is_read_from_its_repository(repo, tmp_path, capsys):
    src = tmp_path / "worker-repo"
    git = ["git", "-C", str(src), "-c", "user.name=t", "-c", "user.email=t@t"]
    subprocess.run(["git", "init", "-q", "-b", "main", str(src)], check=True)
    put(src, "README.md", "x\n")
    subprocess.run(git + ["add", "-A"], check=True)
    subprocess.run(git + ["commit", "-q", "-m", "init"], check=True)
    url = src.as_uri()
    put(
        repo,
        "external.yaml",
        REGISTRY.format(repo=url) + AWAITING.format(due="2027-02-26"),
    )
    rc, out = run(repo, capsys)
    assert rc == 0, out
    assert f"[{url}:data-contract.md does not exist]" in out

    put(src, "data-contract.md", WORKER)
    subprocess.run(git + ["add", "-A"], check=True)
    subprocess.run(git + ["commit", "-q", "-m", "contract"], check=True)
    rc, out = run(repo, capsys)
    assert rc == 0, out
    assert "external worker: its contract is in place, drop `awaiting`" in out

    put(repo, "external.yaml", REGISTRY.format(repo=str(tmp_path / "gone")))
    rc, out = run(repo, capsys)
    assert rc == 1
    assert "FAIL missing: " in out and "cannot read " in out


def test_a_contract_override_must_name_an_external_actor(repo, capsys):
    rc = ac.main(
        [
            "--repo",
            str(repo),
            "--map",
            str(repo / "map.md"),
            "--allowlist",
            str(repo / "allow.yaml"),
            "--external",
            str(repo / "external.yaml"),
            "--contract",
            f"nobody={repo / 'map.md'}",
        ]
    )
    assert rc == 2


# --- this repo ---------------------------------------------------------------


def test_this_repo_gives_every_actor_a_contract_and_keeps_the_vault_read_only():
    fleet = ac.load_fleet(REPO)
    fails = [
        f
        for f in ac.check(fleet, [])
        if f.startswith(("missing:", "mount:", "tools:", "never:"))
    ]
    assert fails == []


def test_this_repo_registers_firstmate_workers_and_devclaw_sessions():
    fetched = []

    def fetch(repo, ref, path):
        fetched.append((repo, ref, path))
        return None

    ext, orphans = ac.load_external(ac.EXTERNAL, {}, TODAY, fetch)
    assert sorted(ext) == ["devclaw-session", "firstmate-worker"]
    assert orphans == []
    assert ("lifekit-hq/devclaw", "main", "devclaw/data-contract.md") in fetched
    assert ("dsdevq/fleet-policy", "main", "data-contract.md") in fetched
    # firstmate-worker's table is live, so a missing one fails; devclaw's has not landed.
    assert ext["firstmate-worker"].awaiting == ""
    assert ext["devclaw-session"].awaiting


def test_this_repo_gateway_mounts_the_vault_read_only_with_one_write_path():
    mounts = ac.gateway_mounts(REPO)["openclaw-gateway"]
    vault = [m for m in mounts if m[0].startswith("/srv/memory")]
    assert ("/srv/memory", "/home/node/memory", True) in vault
    assert sorted(m[0] for m in vault if not m[2]) == [
        "/srv/memory/agents/kit/memory",
        "/srv/memory/domains/learning",
    ]
