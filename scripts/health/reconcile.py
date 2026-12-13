#!/usr/bin/env python3
"""One declared-and-live check for every copy of a health-page value (issue 1039).

The vault health page holds one fenced block with the numeric targets, the gym
days and the exercise names as wger spells them. manifest.yaml beside this file
names every copy of those values and how to read it. --check compares each copy
with the block and writes nothing.

This repo is public and deploy logs with it, so the output names copies, fields
and the fixing command and NEVER a value: no number, gym day or exercise name,
and no line of the page, of a command's output or of a parser's message (each of
those can quote one).

Usage: reconcile.py --check
Exit codes: 0 every copy agrees (a copy that does not exist agrees), 1 drift,
2 usage or a bad manifest, 3 the check could not run. Drift wins over 3 when
both happen; the table names every copy either way.

deploy.sh runs it on every deploy (scripts/check-health-declarations.sh), and
drift-alert.py beside this file runs it daily, since a page edit triggers no
deploy (docs/runbook.md, "Health declarations check"). DOCKER, HEALTH_MANIFEST
and LIFEKIT_LIFE_DIR (the vault) override the defaults for tests.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
GATEWAY_LIB = HERE.parent / "lib" / "openclaw-gateway.sh"
READERS = ("nutrition-claw", "wger-goals", "wger-routine")
WEEKDAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
FULL_WEEKDAYS = tuple(
    f"{d}day" for d in ("mon", "tues", "wednes", "thurs", "fri", "satur", "sun")
)
EXEC_TIMEOUT = 120


class BadManifest(Exception):
    pass


class Unavailable(Exception):
    """The check cannot run. The message must hold no value."""


def docker() -> str:
    return os.environ.get("DOCKER", "docker")


def load_manifest(path: Path) -> dict:
    try:
        doc = yaml.safe_load(path.read_text())
        source, copies = doc["source"], doc["copies"]
        if not all(isinstance(source[k], str) and source[k] for k in ("page", "fence")):
            raise BadManifest("source needs a `page` and a `fence`")
        for key in ("project", "service", "database", "user"):
            if not isinstance(doc["wger"][key], str):
                raise BadManifest(f"wger.{key} must be a string")
        if not isinstance(copies, list) or not copies:
            raise BadManifest("copies must be a non-empty list")
        for copy in copies:
            name, reader = copy["name"], copy["reader"]
            if reader not in READERS:
                raise BadManifest(f"{name}: unknown reader {reader!r}")
            needs = {
                "nutrition-claw": ("command", "fields", "fix"),
                "wger-goals": ("query", "fields", "fix"),
                "wger-routine": ("query", "fix"),
            }[reader]
            missing = [k for k in needs if not copy.get(k)]
            if missing:
                raise BadManifest(f"{name}: missing {', '.join(missing)}")
    except (OSError, yaml.YAMLError, KeyError, TypeError) as exc:
        raise BadManifest(f"{path}: {exc!r}") from None
    return doc


def target_keys(manifest: dict) -> set[str]:
    return {key for c in manifest["copies"] for key in c.get("fields", {}).values()}


def is_number(value: object) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool)


def load_declaration(manifest: dict) -> dict:
    """The one fenced block of the health page: {"nutrition": {key: number},
    "gym": {weekday: [exercise name]} or None}. `gym` is optional: None when the
    block has no such key."""
    vault = Path(os.environ.get("LIFEKIT_LIFE_DIR") or "/srv/memory")
    page = vault / manifest["source"]["page"]
    fence = manifest["source"]["fence"]
    try:
        text = page.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise Unavailable(f"cannot read {page} ({type(exc).__name__})") from None
    blocks = re.findall(
        rf"^```[ \t]*yaml[ \t]+{re.escape(fence)}[ \t]*\n(.*?)^```[ \t]*$",
        text,
        re.M | re.S,
    )
    if len(blocks) != 1:
        raise Unavailable(
            f"{page} must hold one ```yaml {fence} block, found {len(blocks)}"
        )
    try:
        doc = yaml.safe_load(blocks[0])
    except yaml.YAMLError:
        raise Unavailable(f"the {fence} block on {page} is not valid YAML") from None
    keys = sorted(target_keys(manifest))
    nutrition = doc.get("nutrition") if isinstance(doc, dict) else None
    gym = doc.get("gym") if isinstance(doc, dict) else None
    if not (
        isinstance(nutrition, dict)
        and nutrition
        and set(nutrition) <= set(keys)
        and all(is_number(v) for v in nutrition.values())
    ):
        raise Unavailable(
            f"the {fence} block needs `nutrition:` with numbers under {', '.join(keys)}"
        )
    # A key that is there must be usable: only a missing one skips the gym copies.
    if "gym" in doc and not (
        isinstance(gym, dict)
        and gym
        and set(gym) <= set(WEEKDAYS)
        and all(
            isinstance(v, list) and v and all(isinstance(n, str) and n for n in v)
            for v in gym.values()
        )
    ):
        raise Unavailable(
            f"the {fence} block needs `gym:` with a list of exercise names under each "
            "of its days, written Mon..Sun"
        )
    return {"nutrition": nutrition, "gym": gym}


# --- reading the copies ------------------------------------------------------


def run(argv: list[str], what: str, stdin: str | None = None) -> str:
    """argv's stdout. Its output is never passed on: it can quote a value."""
    try:
        res = subprocess.run(
            argv,
            input=stdin,
            capture_output=True,
            text=True,
            timeout=EXEC_TIMEOUT,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired, UnicodeDecodeError) as exc:
        raise Unavailable(f"{what}: {type(exc).__name__}") from None
    if res.returncode != 0:
        raise Unavailable(f"{what}: exit {res.returncode} (run it by hand to see why)")
    return res.stdout


def gateway_id() -> str:
    res = subprocess.run(
        [
            "bash",
            "-c",
            'source "$1" && openclaw_gateway_id',
            "gateway",
            str(GATEWAY_LIB),
        ],
        capture_output=True,
        text=True,
        timeout=EXEC_TIMEOUT,
        check=False,
    )
    if res.returncode != 0:
        # The helper's own message: container names, never a value.
        raise Unavailable(res.stderr.strip() or "cannot find the gateway container")
    if not res.stdout.strip():
        raise Unavailable("no running OpenClaw gateway container")
    return res.stdout.strip()


def wger_query(manifest: dict, query: str) -> object:
    """The one JSON value the query returns, or None: no row, or no wger here."""
    wger = manifest["wger"]
    project = f"label=com.docker.compose.project={wger['project']}"
    if not run([docker(), "ps", "-aq", "--filter", project], "docker ps").strip():
        return None
    ids = run(
        [
            docker(),
            "ps",
            "-q",
            "--filter",
            project,
            "--filter",
            f"label=com.docker.compose.service={wger['service']}",
            "--filter",
            "label=com.docker.compose.oneoff=False",
        ],
        "docker ps",
    ).split()
    if len(ids) != 1:
        raise Unavailable(
            f"{len(ids)} running {wger['service']} containers in compose project "
            f"{wger['project']}, expected one"
        )
    out = run(
        [
            docker(),
            "exec",
            "-i",
            "-e",
            "PGOPTIONS=-c default_transaction_read_only=on",
            ids[0],
            "psql",
            "-U",
            wger["user"],
            "-d",
            wger["database"],
            "-X",
            "-q",
            "-A",
            "-t",
            "-v",
            "ON_ERROR_STOP=1",
        ],
        "psql in the wger database",
        stdin=query,
    ).strip()
    if not out:
        return None
    try:
        return json.loads(out)
    except ValueError:
        raise Unavailable("psql in the wger database did not answer JSON") from None


# --- comparing ---------------------------------------------------------------


def compare_goals(declared: dict, live: dict, fields: dict) -> list[tuple[str, str]]:
    """[(copy field, "differs" | "not set" | "not on the page")]."""
    out = []
    for field, key in fields.items():
        want, have = declared.get(key), live.get(field)
        if want is None and have is None:
            continue
        if want is None:
            out.append((field, "not on the page"))
        elif have is None:
            out.append((field, "not set"))
        elif not is_number(have) or have != want:
            out.append((field, "differs"))
    return out


def nutrition_claw_fix(copy: dict, drift: list[tuple[str, str]], declared: dict) -> str:
    command = copy["command"][0]
    sets = [
        f"--{f.replace('_', '-')} <{copy['fields'][f]} on the page>"
        for f, why in drift
        if why != "not on the page" and copy["fields"][f] in declared
    ]
    steps = [f"{command} goals set {' '.join(sets)}"] if sets else []
    steps += [
        f"{command} goals delete --nutrient {f.replace('_', '-')}"
        for f, why in drift
        if why == "not on the page"
    ]
    return f"{copy['fix']}: {'; '.join(steps)}"


def check_nutrition_claw(manifest: dict, copy: dict, declared: dict):
    out = run(
        [docker(), "exec", gateway_id(), *copy["command"]],
        "nutrition-claw goals get",
    )
    try:
        goals = yaml.safe_load(out)["goals"]
    except (yaml.YAMLError, KeyError, TypeError):
        raise Unavailable("nutrition-claw goals get: unexpected output") from None
    # No goals at all is a sentence in place of the mapping: every declared field
    # is then missing, which is drift.
    if isinstance(goals, str):
        goals = {}
    if not isinstance(goals, dict):
        raise Unavailable("nutrition-claw goals get: unexpected output")
    drift = compare_goals(declared["nutrition"], goals, copy["fields"])
    fix = nutrition_claw_fix(copy, drift, declared["nutrition"]) if drift else ""
    return [f"{f} {why}" for f, why in drift], fix


def check_wger_goals(manifest: dict, copy: dict, declared: dict):
    plan = wger_query(manifest, copy["query"])
    if plan is None:
        return None
    if not isinstance(plan, dict):
        raise Unavailable("the wger nutrition plan query answered an unexpected shape")
    drift = compare_goals(declared["nutrition"], plan, copy["fields"])
    return [f"{f} {why}" for f, why in drift], copy["fix"]


def weekday(day_name: str) -> str | None:
    """ "Mon - Back" or "monday" -> "Mon": wger days carry no weekday field."""
    word = re.match(r"[A-Za-z]*", day_name.strip()).group(0).lower()
    for short, full in zip(WEEKDAYS, FULL_WEEKDAYS, strict=True):
        if word in (short.lower(), full):
            return short
    return None


def check_wger_routine(manifest: dict, copy: dict, declared: dict):
    gym = declared["gym"]
    if gym is None:
        return "skipped: the page declares no gym"
    routine = wger_query(manifest, copy["query"])
    if routine is None:
        return None
    live: dict[str, list[str]] = {}
    unnamed = False
    try:
        for day in routine["days"]:
            name = weekday(day["name"])
            if name is None:
                unnamed = True
            else:
                live.setdefault(name, []).extend(day["exercises"])
    except (KeyError, TypeError, AttributeError):
        raise Unavailable(
            "the wger routine query answered an unexpected shape"
        ) from None
    drift = []
    if unnamed:
        drift.append("days: a training day names no weekday")
    if set(gym) - set(live):
        drift.append("days: a gym day of the page has no training day")
    if set(live) - set(gym):
        drift.append("days: a training day is not a gym day of the page")
    # A day is named by its position in the block: its weekday is a value.
    drift += [
        f"exercises of gym day {n} in the block differ"
        for n, (day, names) in enumerate(gym.items(), 1)
        if day in live and sorted(names) != sorted(live[day])
    ]
    return drift, copy["fix"]


CHECKS = {
    "nutrition-claw": check_nutrition_claw,
    "wger-goals": check_wger_goals,
    "wger-routine": check_wger_routine,
}


def check(manifest: dict, declared: dict) -> int:
    drifted = broken = False
    for copy in manifest["copies"]:
        try:
            result = CHECKS[copy["reader"]](manifest, copy, declared)
        except Unavailable as exc:
            broken = True
            print(f"{copy['name']:<22} error  could not check: {exc}")
            continue
        except Exception as exc:  # noqa: BLE001 - a traceback can quote a value
            broken = True
            print(f"{copy['name']:<22} error  could not check: {type(exc).__name__}")
            continue
        if result is None:
            print(f"{copy['name']:<22} ok     no such copy here")
            continue
        if isinstance(result, str):
            print(f"{copy['name']:<22} ok     {result}")
            continue
        drift, fix = result
        if not drift:
            print(f"{copy['name']:<22} ok")
            continue
        drifted = True
        print(f"{copy['name']:<22} drift  {', '.join(drift)}")
        print(f"    fix: {' '.join(fix.split())}")
    return 1 if drifted else 3 if broken else 0


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if args != ["--check"]:
        print("usage: reconcile.py --check", file=sys.stderr)
        return 2
    try:
        manifest = load_manifest(
            Path(os.environ.get("HEALTH_MANIFEST") or HERE / "manifest.yaml")
        )
        return check(manifest, load_declaration(manifest))
    except BadManifest as exc:
        print(f"bad manifest: {exc}", file=sys.stderr)
        return 2
    except Unavailable as exc:
        print(f"could not check: {exc}", file=sys.stderr)
        return 3


if __name__ == "__main__":
    sys.exit(main())
