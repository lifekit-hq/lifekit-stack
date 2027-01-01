"""Kit's Monday 08:30 AI brief (ai-brief row): its prompt, its read-only tool list, and the
vault pages and scout folder its prompt reads.

The row is declared in scripts/cron/manifest.yaml and checked by scripts/cron/reconcile.py.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import yaml

REPO = Path(__file__).resolve().parents[2]
MESSAGE = REPO / "scripts/cron/messages/ai-brief.md"


def declared():
    manifest = yaml.safe_load((REPO / "scripts/cron/manifest.yaml").read_text())
    (job,) = [j for j in manifest["jobs"] if j["name"] == "ai-brief"]
    return job


def test_the_brief_reads_the_directory_the_fetch_copies_into():
    """The fetch's host directory is the one mounted where the prompt reads."""
    (read_dir,) = set(re.findall(r"(/\S+)/<YYYY-MM-DD>\.txt", MESSAGE.read_text()))
    compose = yaml.safe_load((REPO / "compose/openclaw/docker-compose.yml").read_text())
    mounts = {}
    for entry in compose["services"]["openclaw-gateway"]["volumes"]:
        spec = re.sub(r"\$\{\w+:-([^}]*)\}", r"\1", entry)
        source, target, *mode = spec.split(":")
        mounts[target] = (source, mode)
    assert mounts[read_dir] == ("/var/lib/lifekit/state/scout-candidates", ["ro"])


def test_the_row_holds_read_and_nothing_else():
    """LIS-542 replaced by LIS-585 (kit-ai-brief-readonly): the brief reads feed titles and
    summaries, which are untrusted, so no exec (all of Kit's grants) and no message tool
    (it could send workspace text out) sits beside the read, as LIS-410 set it."""
    assert declared()["turn"]["tools"] == ["read"]
    assert declared()["delivery"]["channel"] == "telegram"


def test_the_prompt_sends_nothing_itself_and_builds_no_card():
    """The announce delivers the reply; a card script or message call would need a tool the row lacks."""
    text = MESSAGE.read_text()
    for gone in ("card.py", "message tool", "presentation", "relay.sh"):
        assert gone not in text, gone
    assert "NO_REPLY" in text
    assert "AI brief not built:" in text


def test_the_prompts_rich_line_follows_kits_account_setting():
    """Rich messages fold a topic open only where Kit's account has them on, and the run
    cannot read config: the prompt's own line must say what platform.patch.json sets."""
    patch = json.loads(
        (REPO / "compose/openclaw-gateway/platform.patch.json").read_text()
    )
    telegram = patch.get("channels", {}).get("telegram", {})
    rich = bool(
        telegram.get("richMessages")
        or telegram.get("accounts", {}).get("default", {}).get("richMessages")
    )
    line = "Rich messages on Kit's bot account: " + ("on." if rich else "off.")
    assert line in MESSAGE.read_text().splitlines()
    assert "<details><summary>" in MESSAGE.read_text()


def gateway_mounts(service):
    compose = yaml.safe_load((REPO / "compose/openclaw/docker-compose.yml").read_text())
    out = {}
    for entry in compose["services"][service].get("volumes", []):
        spec = re.sub(r"\$\{\w+:-([^}]*)\}", r"\1", entry)
        source, target, *mode = spec.split(":")
        out[target] = (source, mode)
    return out


WORKSPACE = "/home/node/.openclaw/agents/kit/workspace"
PAGES_TXT = REPO / "scripts/vault-pages/pages.txt"


def test_the_vault_pages_are_one_read_only_folder_of_copies_in_kits_workspace():
    """Issue 1096: Kit's file tools stay in its workspace, so the pages are mounted in.
    As one folder of copies, not a file bind per page: a file bind keeps the inode it
    saw, so a page the vault saved by rename stayed old in Kit's view."""
    gateway = gateway_mounts("openclaw-gateway")
    vault_pages = {
        t: m for t, m in gateway.items() if t.startswith(f"{WORKSPACE}/vault-pages")
    }
    assert vault_pages == {
        f"{WORKSPACE}/vault-pages": ("/srv/openclaw/cache/kit-vault-pages", ["ro"])
    }
    # Only the gateway carries them; no other service of the project got them.
    compose = yaml.safe_load((REPO / "compose/openclaw/docker-compose.yml").read_text())
    for name in compose["services"]:
        if name != "openclaw-gateway":
            assert not [t for t in gateway_mounts(name) if "vault-pages" in t], name


def test_kits_file_tools_are_confined():
    """Issue 1096: the row's read cannot open gateway config."""
    kit = json.loads((REPO / "defaults/agents/kit/agent.json").read_text())
    assert kit["agents"]["entries"]["kit"]["tools"]["fs"] == {"workspaceOnly": True}


def test_every_copied_page_has_a_data_flow_row_for_its_workspace_copy():
    allow = yaml.safe_load(
        (REPO / "scripts/lint/data-flow-allowlist.yaml").read_text()
    )["rows"]
    rows = {r["path"] for r in allow if r.get("store") == "vault" and "path" in r}
    lines = PAGES_TXT.read_text().splitlines()
    pages = [x.strip() for x in lines if x.strip() and not x.lstrip().startswith("#")]
    assert pages
    for page in pages:
        name = page.rsplit("/", 1)[-1]
        assert f"/srv/openclaw/config/agents/kit/workspace/vault-pages/{name}" in rows


def test_every_page_the_brief_reads_reaches_kit_through_the_vault_pages():
    """Captain (LIS-404): the brief applies the scout contract and lens pages, so Kit must be able to read them."""
    lines = PAGES_TXT.read_text().splitlines()
    copied = {
        x.strip().rsplit("/", 1)[-1]
        for x in lines
        if x.strip() and not x.lstrip().startswith("#")
    }
    text = MESSAGE.read_text()
    read = {
        name for name in re.findall(r"\b([\w-]+\.md)\b", text) if name != "ai-brief.md"
    }
    assert {"ideas-scout.md", "agentic.md", "harness.md", "web.md"} <= read
    assert read <= copied
    # and the reverse: a copied lens page the prompt never names is a read the prompt denies
    lens_pages = {
        x.strip().rsplit("/", 1)[-1]
        for x in lines
        if x.strip().startswith("system/scout/")
    }
    assert lens_pages <= read
