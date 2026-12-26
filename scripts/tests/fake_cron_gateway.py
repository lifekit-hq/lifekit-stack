#!/usr/bin/env python3
"""A fake `docker` for scripts/cron/reconcile.py: one gateway whose cron store is
a JSON file. It answers `ps` and `exec <gw> openclaw cron list|add|edit|enable|
disable|rm` the way the OpenClaw CLI stores the flags reconcile.py sends, and
`cron scratch <id> --json` the way OpenClaw 2026.12.14 prints it. Scratch lives
in the store's "scratch" map by job id, which `cron list` leaves out as the real
one does; the fake refuses scratch writes, which reconcile.py never makes.

Environment: FAKE_STORE (the {"jobs": [...]} file), FAKE_CALLS (each argv is
appended as a JSON line), FAKE_STATE (the host dir behind /home/node/.openclaw,
for --trigger-script), FAKE_NO_GATEWAY=1 (ps lists nothing), FAKE_LIST_FAILS=1
(cron list exits 1), FAKE_SCRATCH_FAILS=1 (cron scratch exits 1).
"""

import json
import os
import sys
import uuid

CONTAINER_STATE = "/home/node/.openclaw"


def load() -> dict:
    with open(os.environ["FAKE_STORE"]) as f:
        return json.load(f)


def save(store: dict) -> None:
    with open(os.environ["FAKE_STORE"], "w") as f:
        json.dump(store, f)


def apply_flags(job: dict, args: list[str]) -> None:
    payload = job.setdefault("payload", {})
    delivery = job.setdefault("delivery", {})
    i = 0
    while i < len(args):
        flag = args[i]
        val = args[i + 1] if i + 1 < len(args) else None
        takes = True
        if flag == "--name":
            job["name"] = val
        elif flag == "--display-name":
            job["displayName"] = val
        elif flag == "--description":
            job["description"] = val
        elif flag == "--cron":
            job["schedule"] = {"kind": "cron", "expr": val}
        elif flag == "--tz":
            job["schedule"]["tz"] = val
        elif flag == "--every":
            n, unit = int(val[:-1]), val[-1]
            job["schedule"] = {
                "kind": "every",
                "everyMs": n * {"s": 1000, "m": 60000, "h": 3600000}[unit],
                "anchorMs": 1,
            }
        elif flag == "--agent":
            job["agentId"] = val
        elif flag == "--session":
            job["sessionTarget"] = val
        elif flag == "--message":
            if payload.get("kind") != "agentTurn":
                payload.clear()
                payload["kind"] = "agentTurn"
            payload["message"] = val
        elif flag == "--model":
            payload["model"] = val
        elif flag == "--tools":
            payload["toolsAllow"] = val.split(",")
        elif flag == "--timeout-seconds":
            payload["timeoutSeconds"] = int(val)
        elif flag == "--command-argv":
            if payload.get("kind") != "command":
                payload.clear()
                payload["kind"] = "command"
            payload["argv"] = json.loads(val)
        elif flag == "--no-output-timeout-seconds":
            payload["noOutputTimeoutSeconds"] = int(val)
        elif flag == "--output-max-bytes":
            payload["outputMaxBytes"] = int(val)
        elif flag == "--channel":
            delivery["channel"] = val
        elif flag == "--account":
            delivery["accountId"] = val
        elif flag == "--to":
            delivery["to"] = val
        elif flag.startswith("--failure-alert-"):
            key = {
                "after": "after",
                "mode": "mode",
                "channel": "channel",
                "account-id": "accountId",
                "to": "to",
            }[flag.removeprefix("--failure-alert-")]
            job.setdefault("failureAlert", {})[key] = (
                int(val) if key == "after" else val
            )
        elif flag == "--trigger-script":
            host = os.path.join(
                os.environ["FAKE_STATE"], os.path.relpath(val, CONTAINER_STATE)
            )
            with open(host) as f:
                job["trigger"] = {"script": f.read()}
        else:
            takes = False
            if flag == "--exact":
                job["schedule"]["staggerMs"] = 0
            elif flag == "--clear-session-key":
                job.pop("sessionKey", None)
            elif flag == "--light-context":
                payload["lightContext"] = True
            elif flag == "--no-light-context":
                payload["lightContext"] = False
            elif flag == "--announce":
                delivery["mode"] = "announce"
            elif flag == "--no-deliver":
                delivery["mode"] = "none"
            elif flag == "--no-best-effort-deliver":
                delivery["bestEffort"] = False
            elif flag in ("--clear-channel", "--clear-to", "--clear-account"):
                delivery.pop(
                    {
                        "--clear-channel": "channel",
                        "--clear-to": "to",
                        "--clear-account": "accountId",
                    }[flag],
                    None,
                )
            elif flag == "--failure-alert":
                job.setdefault("failureAlert", {})
            elif flag == "--clear-trigger":
                job.pop("trigger", None)
            elif flag == "--json":
                pass
            else:
                sys.exit(f"fake openclaw: unknown flag {flag}")
        i += 2 if takes else 1


def main(argv: list[str]) -> int:
    with open(os.environ["FAKE_CALLS"], "a") as f:
        f.write(json.dumps(argv) + "\n")
    if argv[:1] == ["ps"]:
        if not os.environ.get("FAKE_NO_GATEWAY"):
            print("gw1")
        return 0
    if (
        argv[:2] != ["exec", "gw1"]
        or argv[2:3] != ["openclaw"]
        or argv[3:4] != ["cron"]
    ):
        sys.exit(f"fake docker: refused {argv[:4]}")
    verb, rest = argv[4], argv[5:]
    store = load()
    jobs = store["jobs"]
    if verb == "list":
        if os.environ.get("FAKE_LIST_FAILS"):
            print("gateway unreachable", file=sys.stderr)
            return 1
        print("[plugins] a log line before the JSON")
        print(json.dumps({k: v for k, v in store.items() if k != "scratch"}))
        return 0
    if verb == "add":
        job = {"enabled": True, "sessionTarget": "isolated"}
        apply_flags(job, rest)
        # OpenClaw gives a job a UUID, and the grant on the digest's `cron runs <id>`
        # accepts only that shape; derived from the name so every run is the same.
        job["id"] = str(uuid.uuid5(uuid.NAMESPACE_URL, f"cron-job/{job['name']}"))
        jobs.append(job)
        save(store)
        print(json.dumps(job))
        return 0
    job = next((j for j in jobs if j["id"] == rest[0]), None)
    if job is None:
        sys.exit(f"fake openclaw: no job {rest[0]}")
    if verb == "scratch":
        if rest[1:] != ["--json"]:
            sys.exit(f"fake openclaw: scratch {rest[1:]} is not a read")
        if os.environ.get("FAKE_SCRATCH_FAILS"):
            print("gateway unreachable", file=sys.stderr)
            return 1
        held = (store.get("scratch") or {}).get(job["id"])
        print("[plugins] a log line before the JSON")
        print(
            json.dumps(
                {
                    "scratch": held,
                    "currentRevision": held["revision"] if held else 0,
                    "maxBytes": 262144,
                }
            )
        )
        return 0
    if verb == "edit":
        apply_flags(job, rest[1:])
    elif verb in ("enable", "disable"):
        job["enabled"] = verb == "enable"
    elif verb == "rm":
        jobs.remove(job)
    else:
        sys.exit(f"fake openclaw: unknown verb {verb}")
    save(store)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
