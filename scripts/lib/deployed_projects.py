"""Reader of scripts/lib/deployed-projects.json, the one list of deployed projects.

Every reader goes through here so a project is added in one file: the budget
rules renderer, the stopped-container alert's test, the disk gauge and the
crew-limits part. `python3 scripts/lib/deployed_projects.py projects` prints
the compose project names, one per line, for shell callers.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

LIST = Path(__file__).resolve().with_name("deployed-projects.json")


def load(path: Path = LIST) -> list[dict]:
    projects = json.loads(path.read_text())["projects"]
    names = [p["project"] for p in projects]
    if len(names) != len(set(names)):
        raise ValueError(f"{path}: a project is listed twice")
    return projects


def project_names(projects: list[dict] | None = None) -> list[str]:
    return [p["project"] for p in (projects or load())]


def project_regex(projects: list[dict] | None = None) -> str:
    """The `project=~"..."` alternation, in file order, anchored by PromQL."""
    return "|".join(project_names(projects))


def groups(key: str, projects: list[dict] | None = None) -> dict[str, list[dict]]:
    """Group name -> its projects, for key `memory_group` or `disk_group`."""
    out: dict[str, list[dict]] = {}
    for p in projects or load():
        out.setdefault(p[key], []).append(p)
    return out


if __name__ == "__main__":
    if sys.argv[1:] == ["projects"]:
        print("\n".join(project_names()))
    else:
        sys.exit("usage: deployed_projects.py projects")
