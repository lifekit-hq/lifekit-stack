"""What .github/dependabot.yml tracks, matched the way Dependabot matches it.

Dependabot names a Docker image by its path without the registry host:
ghcr.io/openclaw/openclaw is openclaw/openclaw (GitHub's options reference,
"dependency-name (ignore)", and the bump commit of pull request #1000). It
matches `allow`, `ignore` and group patterns as globs with `*`. An ignore that
names versions or update types still lets other versions through, and a group
takes a dependency its patterns match unless an exclude pattern matches it too.
"""

from __future__ import annotations

import fnmatch


def covers(entry: dict, directory: str) -> bool:
    dirs = [entry.get("directory")] + entry.get("directories", [])
    return any(d and fnmatch.fnmatch(directory, d) for d in dirs)


def tracks(entry: dict, directory: str, name: str) -> bool:
    if entry["package-ecosystem"] not in ("docker", "docker-compose"):
        return False
    if not covers(entry, directory):
        return False
    allowed = [
        a["dependency-name"] for a in entry.get("allow", []) if "dependency-name" in a
    ]
    if allowed and not any(fnmatch.fnmatch(name, a) for a in allowed):
        return False
    ignored = [
        i["dependency-name"]
        for i in entry.get("ignore", [])
        if "versions" not in i and "update-types" not in i
    ]
    return not any(fnmatch.fnmatch(name, i) for i in ignored)


def groups_taking(entry: dict, name: str) -> list[str]:
    taken = []
    for group, rule in (entry.get("groups") or {}).items():
        if any(fnmatch.fnmatch(name, p) for p in rule.get("patterns", [])) and not any(
            fnmatch.fnmatch(name, p) for p in rule.get("exclude-patterns", [])
        ):
            taken.append(group)
    return taken
