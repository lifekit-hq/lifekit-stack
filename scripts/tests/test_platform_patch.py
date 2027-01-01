"""Invariants of compose/openclaw-gateway/platform.patch.json (no Docker, no network).

The file is applied to the production gateway by deploy.sh, so the bounds the
inbound hooks were authorized under are pinned here rather than left to review:
secrets only as ${VAR} references, a dedicated hook token, the allowed agents,
ids-only templates, and no listener beyond the gateway's loopback publish. The
plugin allowlist and the agent-memory and read-only Google Workspace bounds of
the openclaw compose project (lifekit-stack#175) are pinned the same way.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from urllib.parse import urlparse

import pytest

REPO = Path(__file__).resolve().parents[2]
PATCH = json.loads((REPO / "compose/openclaw-gateway/platform.patch.json").read_text())
COMPOSE = (REPO / "compose/openclaw/docker-compose.yml").read_text()
HOOKS = PATCH["hooks"]
ENV_REF = re.compile(r"\$\{([A-Z][A-Z0-9_]*)\}")


def strings(node):
    if isinstance(node, dict):
        for value in node.values():
            yield from strings(value)
    elif isinstance(node, list):
        for value in node:
            yield from strings(value)
    elif isinstance(node, str):
        yield node


def service_block(name: str) -> str:
    match = re.search(
        rf"^  {name}:\n(.*?)(?=^  [a-z][a-z0-9-]*:\n|\Z)", COMPOSE, re.M | re.S
    )
    assert match, f"no {name} service in docker-compose.yml"
    return match.group(1)


def test_hook_token_is_a_dedicated_env_reference():
    ref = ENV_REF.fullmatch(HOOKS["token"])
    assert ref, "hooks.token must be a ${VAR} reference, never a literal"
    assert (
        ref.group(1) != "OPENCLAW_GATEWAY_TOKEN"
    ), "the gateway token must not be reused"


def test_hook_path_is_not_in_git():
    assert ENV_REF.fullmatch(HOOKS["path"]), "a path committed to the repo is guessable"


def test_audio_transcription_is_pinned_to_the_baked_base_model():
    # Unset, OpenClaw auto-detects whisper and runs its default turbo model
    # (~1.6 GB of weights), which has OOM-killed a process in the gateway
    # container; the image bakes only `base`.
    models = PATCH["tools"]["media"]["models"]
    audio = [m for m in models if "audio" in m.get("capabilities", [])]
    assert len(audio) == 1
    entry = audio[0]
    assert entry["type"] == "cli" and entry["command"] == "whisper"
    args = entry["args"]
    assert args[args.index("--model") + 1] == "base"
    assert not any(re.search(r"turbo|large", a) for a in args)
    assert args[-1] == "{{AttachmentPath}}"


def test_code_mode_is_authored_on_the_quickjs_executor():
    # Absent tools.codeMode means "auto" on the node:vm executor, which is not a
    # security boundary; Kit reads untrusted mail, so the executor is pinned to
    # the hardened QuickJS one and the activation is authored so a version bump
    # cannot silently change the tool surface.
    assert PATCH["tools"]["codeMode"] == {"enabled": "auto", "executor": "quickjs"}


def test_session_maintenance_retires_trash_archives_only():
    # The usage-cost cache refresh reads every `*.deleted` / `*.reset` archive and
    # throws on an oversized one every ten minutes (lifekit-stack#780), so the
    # trash archives are retired after 14 days. Only "enforce" mode applies
    # resetArchiveRetention. It also applies pruneAfter, maxEntries and
    # maxDiskBytes, so pruneAfter is long enough that age pruning never acts in
    # practice, and the other two stay at defaults the live sessions are far under.
    maintenance = PATCH["session"]["maintenance"]
    assert maintenance == {
        "mode": "enforce",
        "resetArchiveRetention": "14d",
        "pruneAfter": "365d",
        # Cold storage forks a Node child per agent every minute on the lean
        # resource profile, which stalls the gateway (LIS-162).
        "coldStorage": {"enabled": False},
    }


# What each hook mapping may do. The session mode is what the mapping was
# authorized under, and the fields are the only payload values its template may
# splice in. The account is the Telegram account bound to the mapping's agent
# (host state: `openclaw agents list --bindings`), which its reply must go out on.
MAPPING_BOUNDS = {
    "finance-sentry-companion": {
        "agent": "finance",
        "mode": "isolated",
        "fields": {"kind", "eventId"},
        "account": "finance",
    },
}
# The agents the direct /hooks/agent endpoint may target besides the mappings':
# scripts/ask-agent/ask-agent.sh asks finance or kit a question there.
DIRECT_AGENTS = {"finance", "kit"}


def test_hooks_reach_only_the_authorized_agents():
    assert HOOKS.get("allowRequestSessionKey", False) is False
    assert HOOKS["mappings"], "hooks enabled with no mapping"
    assert {m["id"] for m in HOOKS["mappings"]} == set(MAPPING_BOUNDS)
    assert sorted(HOOKS["allowedAgentIds"]) == sorted(
        {b["agent"] for b in MAPPING_BOUNDS.values()} | DIRECT_AGENTS
    )
    for mapping in HOOKS["mappings"]:
        bounds = MAPPING_BOUNDS[mapping["id"]]
        assert mapping["agentId"] == bounds["agent"]
        assert mapping["sessionMode"] == bounds["mode"]
        assert mapping.get("allowUnsafeExternalContent", False) is False
        assert "transform" not in mapping


def test_persistent_mappings_use_a_static_session_key_of_their_own_agent():
    # A persistent turn lands in a long-lived conversation, so its key is fixed
    # in the file: never derived from the payload, always the mapping's agent.
    for mapping in HOOKS["mappings"]:
        if mapping["sessionMode"] != "persistent":
            assert "sessionKey" not in mapping
            continue
        key = mapping["sessionKey"]
        assert "{{" not in key
        assert key.startswith(f"agent:{mapping['agentId']}:")


def test_templates_interpolate_identifiers_only():
    # finance-sentry constitution, Principle VII: the hook carries ids only, so
    # no free-text payload field may be spliced into the agent's prompt.
    for mapping in HOOKS["mappings"]:
        allowed = MAPPING_BOUNDS[mapping["id"]]["fields"]
        for key in ("messageTemplate", "textTemplate", "sessionKey", "to"):
            fields = set(re.findall(r"\{\{\s*([^}\s]+)\s*\}\}", mapping.get(key, "")))
            assert fields <= allowed, f"{key} interpolates {fields}"


def test_delivering_mappings_reply_from_their_own_agents_bot():
    # Ledger's finance-sentry alerts reached the owner from Kit's bot. A mapping
    # has no account field (OpenClaw 2026.12.14 hooks.mappings), and a recipient
    # pinned with `to` goes out on Telegram's default account, Kit's, whatever
    # agent ran the turn. With no `to`, the gateway sends from the account bound
    # to the mapping's agent, to that account's defaultTo.
    accounts = PATCH["channels"]["telegram"]["accounts"]
    delivering = [m for m in HOOKS["mappings"] if m.get("deliver")]
    assert delivering, "expected the finance-sentry mapping to deliver"
    for mapping in delivering:
        assert mapping["channel"] == "telegram", mapping["id"]
        assert "to" not in mapping, f"{mapping['id']} would reply from the default bot"
        account = accounts[MAPPING_BOUNDS[mapping["id"]]["account"]]
        assert ENV_REF.fullmatch(
            account.get("defaultTo", "")
        ), f"{mapping['id']}: its agent's account has no ${{VAR}} defaultTo to deliver to"


def test_no_chat_id_literal():
    # docs/PRIVATE.md: chat ids never land in the repo.
    assert not [s for s in strings(PATCH) if re.fullmatch(r"-?\d{5,}", s)]


def test_every_env_reference_reaches_the_gateway_and_the_cli():
    refs = {name for s in strings(PATCH) for name in ENV_REF.findall(s)}
    assert refs, "expected ${VAR} references in the patch"
    for service in ("openclaw-gateway", "openclaw-cli"):
        block = service_block(service)
        for name in refs:
            assert re.search(
                rf"^\s+{name}: \$\{{", block, re.M
            ), f"{service} lacks {name}"


def test_gateway_publishes_loopback_only():
    block = service_block("openclaw-gateway")
    ports = re.search(r"^    ports:\n((?:\s+- .*\n)+)", block, re.M)
    assert ports, "openclaw-gateway has no ports block"
    published = re.findall(r'- "?([^"\n]+)"?', ports.group(1))
    assert published and all(p.startswith("127.0.0.1:") for p in published), published


def test_no_heartbeat_keys_the_2026_11_9_schema_rejects():
    # 2026.11.9 retired agents.defaults.heartbeat and agents.entries.<id>.heartbeat
    # (doctor --fix migrates them into automation jobs); config patch would
    # re-add them and the gateway would read the config as invalid.
    assert "heartbeat" not in PATCH["agents"]["defaults"]
    assert "entries" not in PATCH["agents"]


# Model providers something routes to: every agent's model is anthropic/*
# through the claude-cli backend, and the openai auth profile stays allowed.
# Any other provider plugin stays out of the allowlist, and so does codex:
# no agent, fallback or cron runs on the codex agent runtime.
ROUTED_PROVIDERS = {"anthropic", "openai"}
UNROUTED_PROVIDERS = {"codex", "google", "kie", "ollama", "openrouter", "vllm", "xai"}
# Kit's session notes are the one agent memory in the vault; Ledger's stay in its
# workspace since issue 801 (the vault is read-only in the gateway).
MEMORY_AGENTS = ("kit",)


def test_plugin_allowlist_keeps_what_the_stack_runs():
    allow = PATCH["plugins"]["allow"]
    assert len(allow) == len(set(allow)), "duplicate ids in plugins.allow"
    required = ROUTED_PROVIDERS | {"telegram", "memory-core"}
    assert required <= set(allow), required - set(allow)
    # An enabled entry left off the allowlist would silently never load.
    enabled = {
        k for k, v in PATCH["plugins"]["entries"].items() if v and v.get("enabled")
    }
    assert enabled <= set(allow), enabled - set(allow)
    assert not UNROUTED_PROVIDERS & set(allow)


def test_openai_is_pinned_off_the_codex_runtime():
    # A provider runtime naming codex makes the gateway auto-enable the codex
    # plugin that plugins.allow leaves out ("codex agent runtime configured"),
    # and every model-runtime publication (secrets reload, models.list, each
    # agent turn) then copies codex's ~3,800-file package tree on the main
    # thread: 20-47 s stalls that timed out the deploy's secrets reload, smoke
    # turn and gateway scrape. Omitted, OpenAI on its official endpoint defaults
    # to the codex harness, so the runtime is pinned to openclaw, not deleted.
    assert PATCH["models"]["providers"]["openai"]["agentRuntime"] == {"id": "openclaw"}


def test_bundle_a_audit_keys():
    # lifekit-stack#530: the bootstrap limit that stops AGENTS.md truncation,
    # no web-search provider pinned (#1034: Claude native search), the broken
    # lossless-claw slot removed, a stable hook session key, the reading door
    # (re-enabled for learnclaw's daily problem, #594, on its own token), and
    # every default model on 5.5 (Kit's Opus is a per-agent host-state setting,
    # never a default).
    defaults = PATCH["agents"]["defaults"]
    assert defaults["bootstrapMaxChars"] == 24000
    assert PATCH["tools"]["web"]["search"]["provider"] is None
    # The legacy extension relay auth window is closed; the desktop node's
    # extension uses relay auth v2.
    assert PATCH["browser"]["extensionRelay"]["allowLegacyAuth"] is False
    assert "duckduckgo" not in PATCH["plugins"]["allow"]
    assert PATCH["plugins"]["slots"] == {"contextEngine": None}
    for dropped in ("lossless-claw", "codex", "browser-automation", "duckduckgo"):
        assert PATCH["plugins"]["entries"][dropped] is None
    assert HOOKS["defaultSessionKey"]
    reading = PATCH["channels"]["telegram"]["accounts"]["reading"]
    assert reading["enabled"] is True
    assert reading["botToken"]["id"] == "learning-bot-token"
    sonnet = "anthropic/claude-sonnet-5-5"
    assert defaults["model"]["primary"] == sonnet
    assert defaults["subagents"]["model"] == sonnet
    assert set(defaults["modelPolicy"]["allow"]) == {
        sonnet,
        "anthropic/claude-opus-5-5",
    }


def test_kit_tools_come_from_profile_and_groups():
    # Kit's tools are OpenClaw's own profile plus its tool groups, not a list of
    # tool names. group:ui carries browser, group:nodes carries nodes and computer;
    # the global tools.allow list, kept, still holds computer out until it is added.
    kit = json.loads((REPO / "defaults/agents/kit/agent.json").read_text())
    tools = kit["agents"]["entries"]["kit"]["tools"]
    assert tools["profile"] == "coding"
    groups = {t for t in tools["alsoAllow"] if t.startswith("group:")}
    assert groups == {
        "group:ui",
        "group:nodes",
        "group:web",
        "group:media",
        "group:messaging",
    }
    # agents_list is in no group and not in the coding profile; Kit used it before.
    assert "agents_list" in tools["alsoAllow"]


def test_gateway_runtime_hints_are_set():
    env = compose_services()["openclaw-gateway"]["environment"]
    assert env["NODE_COMPILE_CACHE"] == "/var/tmp/openclaw-compile-cache"
    assert env["OPENCLAW_NO_RESPAWN"] == "1"


def test_dreaming_stays_off():
    # The vault is the one memory store: memory-core's dreaming would promote
    # agent notes into MEMORY.md, which holds a pointer only.
    dreaming = PATCH["plugins"]["entries"]["memory-core"]["config"]["dreaming"]
    assert dreaming == {"enabled": False}


def compose_services() -> dict:
    yaml = pytest.importorskip("yaml")
    return yaml.safe_load(COMPOSE)["services"]


def volumes(service: str) -> list[str]:
    return compose_services()[service]["volumes"]


def test_agent_memory_lives_in_the_vault():
    for service in ("openclaw-gateway", "openclaw-cli"):
        mounts = volumes(service)
        for agent in MEMORY_AGENTS:
            want = (
                f"${{LIFEKIT_LIFE_DIR:-/srv/memory}}/agents/{agent}/memory:"
                f"/home/node/.openclaw/agents/{agent}/workspace/memory"
            )
            assert want in mounts, f"{service} lacks the {agent} memory mount"
        assert not [m for m in mounts if "agents/finance/memory" in m]
        assert "${LIFEKIT_LIFE_DIR:-/srv/memory}:/home/node/memory:ro" in mounts
        # MEMORY.md stays in the workspace; a single-file bind does not
        # survive a rename-replace.
        assert not [m for m in mounts if "MEMORY.md" in m]


def test_retired_wiki_vault_mount_is_gone():
    for service in ("openclaw-gateway", "openclaw-cli"):
        assert not [m for m in volumes(service) if "/.openclaw/wiki" in m]


def test_retired_devclaw_agent_wiring_is_gone():
    # The devclaw OpenClaw agent is retired: no memory mount, and no gateway
    # env for its Telegram account, and the devclaw MCP bearer is gone too.
    for service in ("openclaw-gateway", "openclaw-cli"):
        assert not [m for m in volumes(service) if "agents/devclaw" in m]
        env = compose_services()[service].get("environment", {})
        assert not [k for k in env if k.startswith("DEVCLAW_")]


def test_workshop_approval_policy_stays_retired():
    # OpenClaw 2026.10.5 retired Skill Workshop proposals and removed
    # skills.workshop.approvalPolicy from the schema; the dry run rejects it.
    assert "workshop" not in PATCH.get("skills", {})


def test_bot_tokens_are_sops_refs_or_dropped():
    # A disabled account keeps no ref (null deletes it): a Telegram channel
    # restart stops disabled accounts too, and an unresolved ref there turns
    # the restart into a gateway restart (runbook, "Telegram bot tokens").
    accounts = PATCH["channels"]["telegram"]["accounts"]
    assert accounts["default"]["botToken"] is not None
    for name, account in accounts.items():
        token = account["botToken"]
        assert token is None or (
            token["source"] == "exec" and token["provider"] == "sops"
        ), name


def test_google_workspace_mcp_exposes_send_and_manage_event_as_its_only_write_tools():
    svc = compose_services()["google-workspace-mcp"]
    env = svc["environment"]
    # A non-empty TOOLS puts --tools in the start command, and the server then
    # runs in full mode and ignores permissions. It must stay an empty literal.
    assert env["TOOLS"] == ""
    # --read-only / --tools are mutually exclusive with permissions; neither
    # key may come back alongside it.
    assert "WORKSPACE_MCP_READ_ONLY" not in env
    assert "WORKSPACE_MCP_TOOLS" not in env
    # Literals, so widening the consent is a reviewed compose change, not an
    # env-file edit. Drive is read-only here: every fleet Drive write goes
    # through google-workspace-mcp-fleet.
    assert env["WORKSPACE_MCP_PERMISSIONS"] == (
        "gmail:send drive:readonly calendar:full "
        "docs:readonly sheets:readonly tasks:readonly"
    )
    # The write tools that gmail:send and calendar:full pull in (cumulative
    # levels); manage_event is the one calendar writer left.
    assert env["WORKSPACE_MCP_DISABLED_TOOLS"].split(",") == [
        "draft_gmail_message",
        "manage_gmail_label",
        "modify_gmail_message_labels",
        "batch_modify_gmail_message_labels",
        "get_drive_shareable_link",
        "create_calendar",
        "manage_out_of_office",
        "manage_focus_time",
    ]
    # Nothing wider than send for Gmail, full only for Calendar, and no other
    # service above readonly.
    levels = dict(p.split(":") for p in env["WORKSPACE_MCP_PERMISSIONS"].split())
    assert levels == {
        "gmail": "send",
        "drive": "readonly",
        "calendar": "full",
        "docs": "readonly",
        "sheets": "readonly",
        "tasks": "readonly",
    }
    # 2.x binds loopback by default; the gateway reaches it over the network.
    assert env["WORKSPACE_MCP_HOST"] == "0.0.0.0"
    assert env["WORKSPACE_MCP_SESSION_IDLE_TIMEOUT"] == "0"
    # Download links are built on the name the gateway reaches the service by.
    assert env["WORKSPACE_EXTERNAL_URL"] == "http://google-workspace-mcp:8000"
    for key in (
        "TOOLS",
        "WORKSPACE_MCP_PERMISSIONS",
        "WORKSPACE_MCP_DISABLED_TOOLS",
        "WORKSPACE_MCP_HOST",
        "WORKSPACE_MCP_SESSION_IDLE_TIMEOUT",
        "WORKSPACE_EXTERNAL_URL",
    ):
        assert "${" not in str(env[key])
    assert svc["image"] == "ghcr.io/taylorwilsdon/google_workspace_mcp:2.1.0"


DEFAULT_REF = re.compile(r"\$\{\w+:-([^}]*)\}")
# The paths of Kit's failed sends, under its workspace: a Telegram photo by OpenClaw's
# staged copy ("Inbound attachments are staged into media/inbound/*",
# docs/gateway/config-agents/sandbox.md in the gateway image), a chat photo by the copy
# the claude-cli runtime handed Kit (imagePathScope "workspace",
# docs/gateway/cli-backends.md), and Kit's renamed copy of it in the scratch folder
# OpenClaw tells agents to keep output files in (docs/gateway/sandboxing/
# workspace-access.md; the name here is not the real one).
KIT_SENT_PATHS = [
    (
        "media/inbound/openclaw-staged-2a3bcc11-c01d-45ea-8fd0-584836d996b6/"
        "input-3d9a8424-c2f1-403d-ad75-0f0bd1ebdb21.jpg"
    ),
    (
        ".openclaw-cli-images/"
        "0ca63e87bed114b4b57042116d4568dbfe39a479588aba294a45fc67d4ca236f.jpg"
    ),
    ".openclaw/tmp/mail/tag.jpg",
]


def host_path(service: str, container_path: str) -> tuple[str, list[str]]:
    """Where a service's binds put container_path on the host, and that bind's
    options. The deepest bind wins, as Docker mounts it last."""
    best = None
    for entry in volumes(service):
        source, target, *options = DEFAULT_REF.sub(r"\1", entry).split(":")
        if container_path != target and not container_path.startswith(target + "/"):
            continue
        if best is None or len(target) > len(best[1]):
            best = (source, target, options)
    assert best, f"{service} mounts nothing at {container_path}"
    source, target, options = best
    return source + container_path[len(target) :], options


@pytest.mark.parametrize("sent", KIT_SENT_PATHS)
def test_kit_connector_reads_a_file_at_the_path_kit_attaches_it_by(sent):
    # Kit's sends of a chat photo failed with "Path does not exist ... Paths
    # resolve on the MCP server's filesystem": Kit named the file by the gateway's
    # path, which Kit's connector could not see. Upstream reads a `path`
    # attachment only under its attachment store or ALLOWED_FILE_DIRS.
    yaml = pytest.importorskip("yaml")
    manifest = yaml.safe_load((REPO / "scripts/agents/manifest.yaml").read_text())
    (kit,) = [a for a in manifest["agents"] if a["name"] == "kit"]
    photo = f"{kit['workspace']}/{sent}"
    env = compose_services()["google-workspace-mcp"]["environment"]
    allowed = env["ALLOWED_FILE_DIRS"].split(":")
    assert [d for d in allowed if photo.startswith(d.rstrip("/") + "/")], allowed
    gateway_file, _ = host_path("openclaw-gateway", photo)
    connector_file, options = host_path("google-workspace-mcp", photo)
    assert connector_file == gateway_file
    assert "ro" in options


def test_fleet_connector_is_drive_only_create_only_with_its_own_identity():
    services = compose_services()
    kit, svc = services["google-workspace-mcp"], services["google-workspace-mcp-fleet"]
    env = svc["environment"]
    assert env["TOOLS"] == ""
    assert "WORKSPACE_MCP_READ_ONLY" not in env
    assert "WORKSPACE_MCP_TOOLS" not in env
    # Drive alone: no Gmail, Calendar, Docs, Sheets or Tasks surface at all.
    assert env["WORKSPACE_MCP_PERMISSIONS"] == "drive:full"
    # Create only: every other Drive write is blocked by name.
    assert env["WORKSPACE_MCP_DISABLED_TOOLS"].split(",") == [
        "update_drive_file",
        "manage_drive_access",
        "set_drive_file_permissions",
        "get_drive_shareable_link",
        "copy_drive_file",
        "import_to_google_doc",
        "import_to_google_sheets",
        "import_to_google_slides",
    ]
    for key in (
        "TOOLS",
        "WORKSPACE_MCP_PERMISSIONS",
        "WORKSPACE_MCP_DISABLED_TOOLS",
        "WORKSPACE_MCP_HOST",
        "WORKSPACE_MCP_SESSION_IDLE_TIMEOUT",
        "WORKSPACE_EXTERNAL_URL",
    ):
        assert "${" not in str(env[key])
    assert env["WORKSPACE_MCP_HOST"] == "0.0.0.0"
    assert env["WORKSPACE_EXTERNAL_URL"] == "http://google-workspace-mcp-fleet:8000"
    assert svc["image"] == kit["image"]
    assert svc["labels"]["lifekit.contract"] == "none"
    # Its own client, account and token store: nothing shared with Kit's.
    for key in ("GOOGLE_OAUTH_CLIENT_ID", "GOOGLE_OAUTH_CLIENT_SECRET"):
        assert env[key] == "${FLEET_" + key + ":-}"
    assert env["USER_GOOGLE_EMAIL"] == "${FLEET_GOOGLE_EMAIL:-}"
    (fleet_vol,) = svc["volumes"]
    (kit_vol,) = [
        v
        for v in kit["volumes"]
        if v.endswith(":/home/app/.google_workspace_mcp/credentials")
    ]
    assert fleet_vol.split(":")[0] != kit_vol.split(":")[0]
    assert fleet_vol.split(":")[0] == "/srv/google-workspace-mcp-fleet/credentials"
    # Internal only, like Kit's connector.
    assert "ports" not in svc and svc["expose"] == ["8000"]


def test_searxng_plugin_points_at_the_compose_searxng_and_its_json_api():
    # Kit's web_search comes from the searxng plugin querying the `searxng`
    # service (docs/runbook.md, "Web search through SearXNG"). A baseUrl that
    # names another host or port, or settings without the JSON format, leave
    # the provider configured but every search failing. The stack takes no
    # ingress beyond loopback binds, so the instance publishes no host port.
    yaml = pytest.importorskip("yaml")
    entry = PATCH["plugins"]["entries"]["searxng"]
    url = urlparse(entry["config"]["webSearch"]["baseUrl"])
    svc = compose_services()[url.hostname]
    assert svc["image"].startswith("searxng/searxng:")
    assert svc["expose"] == [str(url.port)]
    assert "ports" not in svc
    (mount,) = svc["volumes"]
    source, target, mode = mount.split(":")
    assert (target, mode) == ("/etc/searxng/settings.yml", "ro")
    settings = yaml.safe_load((REPO / "compose/openclaw" / source).read_text())
    assert "json" in settings["search"]["formats"]


def test_every_declared_state_dir_plugin_is_allowed_and_enabled_here():
    # The deploy installs compose/openclaw-gateway/state-plugins.txt with
    # --no-enable and leaves turning each one on to this patch; one it does
    # not enable would sit installed and unused.
    declared = [
        line.split()[0]
        for line in (REPO / "compose/openclaw-gateway/state-plugins.txt")
        .read_text()
        .splitlines()
        if line.split("#", 1)[0].strip()
    ]
    assert "searxng" in declared
    entries = PATCH["plugins"]["entries"]
    for plugin_id in declared:
        assert plugin_id in PATCH["plugins"]["allow"], plugin_id
        assert entries[plugin_id]["enabled"] is True, plugin_id


def test_code_safety_suppressions_pin_name_and_count():
    """LIS-207: OpenClaw lists every critical pattern of a plugin or skill in one finding and
    matches detailIncludes as a substring, so an entry must name its plugin in quotes and pin
    the critical count, or a second pattern would be hidden too."""
    entries = [
        e
        for e in PATCH["security"]["audit"]["suppressions"]
        if e["checkId"] in ("plugins.code_safety", "skills.code_safety")
    ]
    assert entries
    for e in entries:
        assert re.fullmatch(r'"[a-z0-9][a-z0-9._-]*"', e.get("titleIncludes", "")), e
        assert re.fullmatch(
            r"found [1-9][0-9]* critical issue\(s\)", e.get("detailIncludes", "")
        ), e


def test_exec_approvals_reach_the_owner_on_telegram_only():
    # SCR-131 approvals: Kit's off-list exec commands ask on Telegram and the
    # owner is the only approver. The id is the gateway's own env var, never a
    # literal personal id in git, and the compose file must hand it over.
    ea = PATCH["channels"]["telegram"]["execApprovals"]
    assert ea["enabled"] is True
    assert ea["approvers"] == ["${LIFEKIT_TELEGRAM_CHAT}"]
    assert ea["target"] == "dm"
    for name in ("openclaw-gateway", "openclaw-cli"):
        assert "LIFEKIT_TELEGRAM_CHAT" in compose_services()[name]["environment"], name


def test_skill_installs_go_through_the_pinned_list_policy():
    """Only the manifest's pinned ClawHub skills install; bundled skills the gateway cannot run are off."""
    policy = PATCH["security"]["installPolicy"]
    assert policy["enabled"] is True and policy["targets"] == ["skill"]
    command = Path(policy["exec"]["command"])
    assert command.name == "install-policy.py"
    assert str(command.parent) in policy["exec"]["trustedDirs"]
    # The bundled clawhub skill would teach agents the CLI, which skips the policy.
    allow = PATCH["skills"]["allowBundled"]
    assert "clawhub" not in allow and len(allow) == len(set(allow))
    # career and finance keep these two on their allowlists (runbook, per-agent lists)
    assert {"github", "skill-creator"} <= set(allow)


def test_extra_skill_dirs_are_pinned_so_a_deploy_resets_a_hand_added_one():
    """The unlisted-skill check trusts openclaw-extra, which also carries skills.load.extraDirs."""
    dirs = PATCH["skills"]["load"]["extraDirs"]
    assert dirs and all(d.startswith("/home/node/.claude/plugins/cache/") for d in dirs)


def test_telegram_streaming_keeps_working_notes_out_of_the_reply():
    # Intent: the owner's ask that Kit's chat replies stay short, answer first.
    # On a scratch gateway (OpenClaw 2026.12.14, Claude CLI runtime) the model's
    # sentence before a tool call was the headline of the progress draft, which
    # the gateway deleted once the reply or the error notice landed; with "off"
    # it was glued into the reply. "partial" and "block" showed it in a preview,
    # deleted the same way. Progress is Telegram's default, pinned so neither a
    # hand edit nor an upstream default puts the notes back into replies.
    assert PATCH["channels"]["telegram"]["streaming"] == {"mode": "progress"}
