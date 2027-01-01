#!/usr/bin/env python3
"""A fake `docker` for scripts/agents/reconcile.py: one gateway container, `gw`.

Its config is the JSON file FAKE_CONFIG, read and written the way the
`openclaw` commands the reconciler runs see it (OpenClaw 2026.12.2):

  config get <dotted path> --json   the value; an absent path fails with
                                    "Config path not found" ("... is valid but
                                    unset" with FAKE_UNSET_PHRASE)
  config patch --stdin              merges objects, replaces arrays
  agents list --json --bindings     one row per agents.entries key: id,
                                    workspace, model (primary), bindings (the
                                    count of FAKE_CONFIG's "bindings" naming it)
  approvals get --json              {"file": {"agents": {id: {"allowlist": [...]}}}}
                                    from FAKE_CONFIG's "_approvals" {id: [pattern or
                                    {pattern, argPattern}]}
  approvals allowlist add --agent <id> <pattern>   idempotent
  approvals set --gateway --stdin   replaces "_approvals" with the document's
                                    allowlists; a document that carries the client's
                                    "socket" is refused, as policy never holds it

Every argv is appended to FAKE_CALLS (JSON lines). FAKE_NO_GATEWAY: `ps` finds
nothing; FAKE_TWO_GATEWAYS: it finds two; FAKE_GET_FAIL: every config read
fails as a closed gateway does; FAKE_PATCH_FAIL: config patch fails; FAKE_SET_FAIL: approvals set fails;
FAKE_NOISE: log lines before each JSON answer. `policy check --agent <id> --json`
answers FAKE_POLICY's JSON (a findings list); FAKE_POLICY_DOWN: the plugin is not allowed,
so it answers nothing; with no FAKE_POLICY it answers no findings. It never runs the real docker.
"""

import json
import os
import sys
from pathlib import Path

args = sys.argv[1:]
env = os.environ.get
if env("FAKE_CALLS"):
    with open(env("FAKE_CALLS"), "a") as fh:
        fh.write(json.dumps(args) + "\n")
if args[:1] == ["ps"]:
    if env("FAKE_NO_GATEWAY"):
        sys.exit(0)
    names = "--format" in args
    print("openclaw-gateway-1" if names else "gw")
    if env("FAKE_TWO_GATEWAYS"):
        print("openclaw-gateway-twin" if names else "gw2")
    sys.exit(0)
assert args[:1] == ["exec"], args
a = args[1:]
if a[:1] == ["-i"]:
    a = a[1:]
assert a[:2] == ["gw", "openclaw"], a
cmd = a[2:]
path = Path(env("FAKE_CONFIG"))
cfg = json.loads(path.read_text())


def answer(value):
    if env("FAKE_NOISE"):
        print("[gateway] noise before the JSON")
    print(json.dumps(value, indent=2))
    sys.exit(0)


def merge(into, patch):
    for k, v in patch.items():
        if isinstance(v, dict) and isinstance(into.get(k), dict):
            merge(into[k], v)
        else:
            into[k] = v


if cmd[:2] == ["config", "get"]:
    if env("FAKE_GET_FAIL"):
        print("gateway closed (1006): connection refused", file=sys.stderr)
        sys.exit(1)
    node = cfg
    for k in cmd[2].split("."):
        if not isinstance(node, dict) or k not in node:
            why = "is valid but unset" if env("FAKE_UNSET_PHRASE") else "not found"
            print(f"Config path {why}: {cmd[2]}", file=sys.stderr)
            sys.exit(1)
        node = node[k]
    answer(node)
if cmd[:2] == ["config", "patch"]:
    if env("FAKE_PATCH_FAIL"):
        print("config patch refused", file=sys.stderr)
        sys.exit(1)
    merge(cfg, json.load(sys.stdin))
    path.write_text(json.dumps(cfg))
    sys.exit(0)
if cmd[:2] == ["agents", "list"]:
    rows = []
    for i, e in (cfg.get("agents", {}).get("entries") or {}).items():
        m = e.get("model")
        rows.append(
            {
                "id": i,
                "workspace": e.get("workspace"),
                "model": m.get("primary") if isinstance(m, dict) else m,
                "bindings": sum(b.get("agentId") == i for b in cfg.get("bindings", [])),
                "isDefault": False,
            }
        )
    answer(rows)
if cmd[:2] == ["approvals", "get"]:
    agents = {
        i: {"allowlist": [p if isinstance(p, dict) else {"pattern": p} for p in ps]}
        for i, ps in cfg.get("_approvals", {}).items()
    }
    answer({"path": "/x", "file": {"version": 1, "agents": agents}})
if cmd[:3] == ["approvals", "allowlist", "add"]:
    agent = cmd[cmd.index("--agent") + 1]
    rows = cfg.setdefault("_approvals", {}).setdefault(agent, [])
    if cmd[-1] not in rows:
        rows.append(cmd[-1])
    path.write_text(json.dumps(cfg))
    sys.exit(0)
if cmd[:2] == ["approvals", "set"]:
    if env("FAKE_SET_FAIL"):
        print("approvals set refused", file=sys.stderr)
        sys.exit(1)
    doc = json.load(sys.stdin)
    assert "socket" not in doc, doc
    cfg["_approvals"] = {
        i: [
            r["pattern"] if set(r) == {"pattern"} else r for r in v.get("allowlist", [])
        ]
        for i, v in (doc.get("agents") or {}).items()
    }
    path.write_text(json.dumps(cfg))
    sys.exit(0)
if cmd[:2] == ["policy", "check"]:
    if env("FAKE_POLICY_DOWN"):
        print(
            'The `openclaw policy` command is unavailable because `plugins.allow` excludes "policy".',
            file=sys.stderr,
        )
        sys.exit(1)
    clean = {"ok": True, "checksRun": 68, "findings": []}
    answer(
        json.loads(Path(env("FAKE_POLICY")).read_text())
        if env("FAKE_POLICY")
        else clean
    )
sys.exit(f"fake gateway: unexpected {cmd}")
