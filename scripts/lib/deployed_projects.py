"""Reader of scripts/lib/deployed-projects.json, the one list of deployed projects.

Every reader goes through here so a project is added in one file: the budget
rules renderer, the paging container alerts' test, the disk gauge, the
crew-limits part and the nightly prune's crew container removal.
`python3 scripts/lib/deployed_projects.py projects` prints the compose project
names, one per line, for shell callers.

The `deploys` object holds what scripts/deploy-project.sh and its workflows
need per project; `compose-file <project>` and `files <project>` print them.
`files` is git pathspecs (a folder matches everything under it), the
project's own plus `deploy_common_files`, so a change to the deploy machinery
redeploys every project it deploys.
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


# container-exporter's `oneoff` on a container compose created as a service;
# the paging container alerts and the memory budget rules both select on it.
SERVICE_ONEOFF = 'oneoff="false"'


def declared_service_selector(projects: list[dict] | None = None) -> str:
    """The label matchers every paging docker_container_* selector carries.

    A declared service container is one compose created as a service of a
    listed project: its project is listed and container-exporter's `oneoff`
    reads "false". A `docker run` of a compose-built image inherits the
    project and service labels but reads oneoff empty, and a `compose run`
    reads "true", so crew containers built from a service's image never page.
    A listed project's on-demand services are left out too.
    scripts/docker-prune-policy.sh keeps an exited container that passes the
    project and oneoff test and removes the rest after a day.
    """
    projects = projects or load()
    on_demand = [s for p in projects for s in p.get("on_demand_services", [])]
    matchers = [f'project=~"{project_regex(projects)}"', SERVICE_ONEOFF]
    if on_demand:
        matchers.append(f'service!~"{"|".join(on_demand)}"')
    return ", ".join(matchers)


def groups(key: str, projects: list[dict] | None = None) -> dict[str, list[dict]]:
    """Group name -> its projects, for key `memory_group` or `disk_group`."""
    out: dict[str, list[dict]] = {}
    for p in projects or load():
        out.setdefault(p[key], []).append(p)
    return out


def deploys(path: Path = LIST) -> dict[str, dict]:
    return json.loads(path.read_text())["deploys"]


def deploy_files(project: str, path: Path = LIST) -> list[str]:
    """Git pathspecs whose change means `project` must be deployed."""
    doc = json.loads(path.read_text())
    return doc["deploy_common_files"] + doc["deploys"][project]["files"]


USAGE = "usage: deployed_projects.py projects | deploys | compose-file <project> | files <project>"

if __name__ == "__main__":
    args = sys.argv[1:]
    try:
        if args == ["projects"]:
            print("\n".join(project_names()))
        elif args == ["deploys"]:
            print("\n".join(deploys()))
        elif len(args) == 2 and args[0] == "compose-file":
            print(deploys()[args[1]]["compose_file"])
        elif len(args) == 2 and args[0] == "files":
            print("\n".join(deploy_files(args[1])))
        else:
            sys.exit(USAGE)
    except KeyError:
        sys.exit(f"deployed_projects.py: {args[1]} has no entry under deploys")
