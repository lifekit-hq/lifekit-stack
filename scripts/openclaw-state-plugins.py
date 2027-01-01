#!/usr/bin/env python3
"""Which declared state-dir plugins the gateway still needs installed.

Usage: openclaw plugins list --json | openclaw-state-plugins.py <declared> <core>

<declared> is compose/openclaw-gateway/state-plugins.txt (`<id> <package>` per
line, # comments). For each declared plugin the list does not hold at version
<core>, absent or at another version, or holds with its required dependencies missing
(dependencyStatus.requiredInstalled false, which OpenClaw reports as status
"error"; a restored state dir has no node_modules), prints `<id> <package>@<core>`: the spec
scripts/deploy-openclaw.sh installs. Never @latest, which runs ahead of the
pinned core.

With --off-core <core> instead of <declared> <core>, prints `<id> <version>`
for each enabled official plugin whose version is not <core>.

Exits 2 when stdin holds no plugin list. An unreadable list must not read as
"everything installed", nor as "everything missing", which would reinstall
plugins that are fine.

The CLI's stdout can carry JSON log lines beside the list, and the list itself
is an object whose "plugins" key holds the records (its registry.diagnostics is
an array too). So every top-level JSON value is decoded in turn, and the first
object with a "plugins" list of {"id": ...} records, or such a bare list, is the
list.
"""

from __future__ import annotations

import json
import re
import sys


def plugin_records(raw: str) -> list[dict] | None:
    decoder = json.JSONDecoder()
    pos = 0
    while pos < len(raw):
        if raw[pos].isspace():
            pos += 1
            continue
        try:
            value, pos = decoder.raw_decode(raw, pos)
        except ValueError:
            nl = raw.find("\n", pos)
            pos = len(raw) if nl == -1 else nl + 1
            continue
        if isinstance(value, dict):
            value = value.get("plugins")
        if (
            isinstance(value, list)
            and value
            and all(isinstance(p, dict) and "id" in p for p in value)
        ):
            return value
    return None


def declared(text: str) -> list[tuple[str, str]]:
    rows = []
    for line in text.splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            plugin_id, package = line.split()
            rows.append((plugin_id, package))
    return rows


def to_install(
    records: list[dict], rows: list[tuple[str, str]], core: str
) -> list[str]:
    by_id = {p["id"]: p for p in records}
    out = []
    for plugin_id, package in rows:
        record = by_id.get(plugin_id) or {}
        deps = record.get("dependencyStatus") or {}
        if (
            str(record.get("version") or "") != core
            or deps.get("requiredInstalled") is False
        ):
            out.append(f"{plugin_id} {package}@{core}")
    return out


def off_core(records: list[dict], core: str) -> list[str]:
    out = []
    for p in records:
        version = str(p.get("version") or "")
        if (
            p.get("enabled")
            and p.get("origin") in ("bundled", "global")
            and re.match(r"\d{4}\.\d+\.\d+", version)
            and version != core
        ):
            out.append(f"{p['id']} {version}")
    return out


def main(argv: list[str]) -> int:
    declared_path, core = argv[1], argv[2]
    records = plugin_records(sys.stdin.read())
    if records is None:
        print("no plugin list in the input", file=sys.stderr)
        return 2
    if declared_path == "--off-core":
        lines = off_core(records, core)
    else:
        with open(declared_path) as f:
            lines = to_install(records, declared(f.read()), core)
    for line in lines:
        print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
