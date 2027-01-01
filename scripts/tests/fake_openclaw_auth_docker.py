#!/usr/bin/env python3
"""A fake `docker` for scripts/openclaw-auth (auth-mode.sh, spend_guard.py).

test_openclaw_auth.py's module docstring says what it serves. Its state lives in
the directory STATE_DIR names: config.json, the canned answers (profiles, probe,
usage) and the flag files the tests drop there; every call is appended to _calls.
"""

import json
import os
import pathlib
import sys

state = os.environ["STATE_DIR"]
args = sys.argv[1:]
with open(f"{state}/_calls", "a") as log:
    log.write(" ".join(args) + "\n")


def load(name, default=None):
    try:
        with open(f"{state}/{name}") as f:
            return json.load(f)
    except FileNotFoundError:
        return default


def save(name, value):
    with open(f"{state}/{name}", "w") as f:
        json.dump(value, f)


def merge(dst, patch):
    for key, value in patch.items():
        if value is None:
            dst.pop(key, None)
        elif isinstance(value, dict):
            merge(dst.setdefault(key, {}), value)
        else:
            dst[key] = value


def flag(name):
    return os.path.exists(f"{state}/{name}")


# Startup: an OpenClaw 2026.12.14 container is healthy while the gateway is still
# starting, and this fake then refuses every gateway call but a config read, as
# the live gateway refused a patch and a reload.
# _start_pending holds how many /startupz probes after a start or restart answer
# "starting" ("always": it never finishes); _starting counts them down.
def start():
    if flag("_start_pending"):
        save("_starting", load("_start_pending"))


def starting():
    return load("_starting", 0) == "always" or load("_starting", 0) > 0


def probe_startupz():
    if load("_starting", 0) != "always" and starting():
        save("_starting", load("_starting") - 1)
        return False
    return not starting()


def schema_errors(config):
    # the slice of the live schema the rollback bug hit: every auth profile is a
    # complete object with a provider and a mode from the enum
    errors = []
    for pid, prof in config.get("auth", {}).get("profiles", {}).items():
        if not isinstance(prof, dict) or not isinstance(prof.get("provider"), str):
            errors.append(f"auth.profiles.{pid}.provider undefined")
        elif prof.get("mode") not in ("api_key", "aws-sdk", "oauth", "token"):
            errors.append(f"auth.profiles.{pid}.mode invalid")
    return errors


if args[0] == "compose":
    sub = args[args.index("openclaw") + 1 :]
    if "stop" in sub:
        open(f"{state}/_stopped", "w").close()
    elif "up" in sub:
        if os.path.exists(f"{state}/_up_fails"):
            sys.exit(1)
        os.remove(f"{state}/_stopped")
        start()
    elif "run" in sub:
        if flag("_offline_fails"):
            print("boom", file=sys.stderr)
            sys.exit(1)
        if "--dry-run" not in sub:
            profiles = load("profiles", {})
            for agent in load("plan_agents", []):
                profiles.setdefault(agent, {})["profile"] = True
            save("profiles", profiles)
    else:
        sys.exit(3)
elif args[0] == "ps":
    if not flag("_no_container"):
        print("cid123")
elif args[0] == "restart":
    start()
elif args[0] == "inspect":
    print("unhealthy" if flag("_unhealthy") else "healthy")
elif args[0] == "exec":
    rest = args[1:]
    while rest[0] in ("-i", "-e"):
        rest = rest[2:] if rest[0] == "-e" else rest[1:]
    assert rest[0] == "cid123", rest
    rest = rest[1:]
    if flag("_exec_refused"):
        print(
            "Error response from daemon: container cid123 is restarting, wait until the container is running",
            file=sys.stderr,
        )
        sys.exit(1)
    if rest[0] == "python3":  # key-probe.py on stdin
        sys.stdin.read()
        print(
            json.dumps({"result": (load("probe") or "ok"), "http": 200, "detail": ""})
        )
    elif rest[:2] == ["node", "-e"] and "/startupz" in rest[2]:
        sys.exit(0 if probe_startupz() else 1)
    elif rest[0] == "openclaw" and starting() and rest[1:3] != ["config", "get"]:
        # What a still-starting gateway answered live: the patch on the deploy of
        # PR 867, the reload on the deploy of 042a669.
        print(
            "Cannot admit config patch: The state owner has no Gateway listener"
            if rest[1:3] == ["config", "patch"]
            else "secrets.reload was superseded by a newer config write",
            file=sys.stderr,
        )
        sys.exit(1)
    elif rest[0] == "node":  # usage-extract.mjs on stdin
        sys.stdin.read()
        if flag("_usage_fails"):
            print("no such table: transcript_events", file=sys.stderr)
            sys.exit(1)
        for rec in load("usage", []):
            print(json.dumps(rec))
    elif rest[0] == "sh":
        sys.stdin.read()
    elif rest[0] == "rm":
        pass
    elif rest[0] == "openclaw":
        cmd = rest[1:]
        config = load("config.json")
        agents_gets = sum(
            1 for ln in open(f"{state}/_calls") if "config get agents" in ln
        )
        if cmd[:2] == ["config", "get"] and (
            flag("_config_refused")
            or (flag("_config_refused_after_mode") and agents_gets > 1)
        ):
            print(
                "Error response from daemon: container cid123 is restarting, wait until the container is running",
                file=sys.stderr,
            )
            sys.exit(1)
        if (cmd[:2] == ["config", "get"] and flag("_reads_fail")) or (
            cmd[:2] == ["models", "status"] and flag("_status_fails")
        ):
            print("gateway busy", file=sys.stderr)
            sys.exit(1)
        if (
            cmd[:2] == ["config", "get"]
            and flag("_reads_fail_once")
            and not flag("_failed_" + cmd[2])
        ):
            open(f"{state}/_failed_{cmd[2]}", "w").close()
            print("slow SQLite transaction", file=sys.stderr)
            sys.exit(1)
        if cmd[:3] == ["config", "get", "auth"] and flag("_auth_unset"):
            print(
                "Config path is valid but unset: auth. The runtime default applies.",
                file=sys.stderr,
            )
            sys.exit(1)
        if cmd[:2] == ["config", "get"]:
            print(json.dumps(config[cmd[2]]))
        elif cmd[:2] == ["config", "patch"]:
            patch = json.load(sys.stdin)
            if flag("_patch_rejects"):
                print("schema error", file=sys.stderr)
                sys.exit(1)
            candidate = json.loads(json.dumps(config))
            merge(candidate, patch)
            errors = schema_errors(candidate)
            if errors:
                print("schema error: " + "; ".join(errors), file=sys.stderr)
                sys.exit(1)
            if "--dry-run" not in cmd:
                merge(config, patch)
                save("config.json", config)
                if flag("_restart_hint"):
                    print("Restart the gateway to apply.")
        elif cmd[:2] == ["models", "status"]:
            agent = cmd[cmd.index("--agent") + 1]
            profiles = load("profiles", {})
            info = profiles.get(agent, {})
            ids = ["openai:me"] + (["anthropic:api-key"] if info.get("profile") else [])
            print(
                json.dumps(
                    {
                        "auth": {
                            "oauth": {"profiles": [{"profileId": i} for i in ids]},
                            "unusableProfiles": [
                                {"profileId": "anthropic:api-key", "reason": r}
                                for r in info.get("disabled", [])
                            ],
                        }
                    }
                )
            )
        elif cmd[:2] == ["secrets", "apply"]:
            if flag("_secrets_fail"):
                sys.exit(1)
            if flag("_busy") and "--dry-run" not in cmd and not flag("_stopped"):
                print(
                    "OpenClaw state database is busy. A running Gateway can hold this ownership until it stops",
                    file=sys.stderr,
                )
                sys.exit(1)
            if "--dry-run" not in cmd:
                profiles = load("profiles", {})
                for agent in load("plan_agents", []):
                    profiles.setdefault(agent, {})["profile"] = True
                save("profiles", profiles)
        elif cmd[:2] == ["secrets", "reload"]:
            if flag("_reload_fails"):
                sys.exit(1)
        elif cmd[:2] == ["sessions", "delete"]:
            # The live gateway's answer (OpenClaw 2026.12.14): a session it deleted,
            # or with _delete_unreachable one it could not reach.
            answers = pathlib.Path(__file__).parent / "fixtures/openclaw-session-delete"
            if flag("_delete_unreachable"):
                print((answers / "unreachable.txt").read_text())
                sys.exit(1)
            answer = json.loads((answers / "deleted.json").read_text())
            answer["results"][0]["key"] = cmd[2]
            print(json.dumps(answer, indent=2))
        elif cmd[0] == "agent":
            agent = cmd[cmd.index("--agent") + 1]
            if cmd[cmd.index("--thinking") + 1] == "off":
                # claude-opus-5-5 on the direct runtime: "Thinking level off is not supported"
                print(json.dumps({"status": "error"}))
                sys.exit(1)
            model = config["agents"]["entries"][agent]["model"]
            model = model if isinstance(model, str) else model["primary"]
            models = (
                config["agents"]["entries"][agent].get("models")
                or config["agents"]["defaults"]["models"]
            )
            runtime = models[model]["agentRuntime"]["id"]
            provider = "anthropic" if runtime == "openclaw" else "claude-cli"
            if flag("_dies_on_turn"):
                # the heap crash: the gateway goes down mid-turn and stops taking patches
                for name in ("_unhealthy", "_patch_rejects"):
                    open(f"{state}/{name}", "w").close()
                print(json.dumps({"status": "error"}))
            elif flag("_turn_fails_on_" + provider):
                print(json.dumps({"status": "error"}))
            else:
                print(
                    json.dumps(
                        {
                            "status": "ok",
                            "result": {
                                "meta": {"executionTrace": {"winnerProvider": provider}}
                            },
                        }
                    )
                )
        else:
            sys.exit(3)
    else:
        sys.exit(3)
else:
    sys.exit(3)
