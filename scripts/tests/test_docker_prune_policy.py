"""Behaviour of scripts/docker-prune-policy.sh, run as a subprocess against temp paths."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "scripts/docker-prune-policy.sh"
DEPLOY_COMMON = REPO / "scripts/lib/deploy-common.sh"
LIB = REPO / "scripts/lib"


@pytest.fixture
def host(tmp_path):
    """Temp install paths plus stubbed systemctl and docker on PATH."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = tmp_path / "calls.log"
    (bin_dir / "systemctl").write_text(
        f'#!/bin/sh\necho "systemctl $*" >> {log}\n'
        'if [ "$1" = is-enabled ]; then cat "$STATE_DIR/enabled" 2>/dev/null || echo disabled; fi\n'
        'if [ "$1" = enable ]; then echo enabled > "$STATE_DIR/enabled"; fi\n'
    )
    (bin_dir / "docker").write_text(
        f'#!/bin/sh\necho "docker $*" >> {log}\n'
        '[ "$2" != ls ] || exit 0\n'
        '[ "$1" != ps ] || exit 0\n'
        '[ "$1" != "$DOCKER_FAIL" ] || { echo boom >&2; exit 1; }\n'
        'echo "Total reclaimed space: 1GB"\n'
    )
    for stub in bin_dir.iterdir():
        stub.chmod(0o755)
    state = tmp_path / "state"
    state.mkdir()
    env = {
        **os.environ,
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "STATE_DIR": str(state),
        "PRUNE_UNIT_DIR": str(tmp_path / "units"),
        "PRUNE_BIN": str(tmp_path / "usr" / "lifekit-docker-prune.sh"),
        "PRUNE_REPO_COPY": str(SCRIPT),
        "PRUNE_LIB_DIR": str(LIB),
    }

    def run(*args, **extra):
        return subprocess.run(
            ["bash", str(SCRIPT), *args],
            env={**env, **extra},
            capture_output=True,
            text=True,
            check=False,
        )

    def run_installed(*args, **extra):
        return subprocess.run(
            [env["PRUNE_BIN"], *args],
            env={**env, **extra},
            capture_output=True,
            text=True,
            check=False,
        )

    run.installed = run_installed
    run.log = log
    run.tmp = tmp_path
    return run


def test_prune_runs_image_builder_volume_with_the_age_floor_and_keep_label(host):
    result = host("--prune")

    assert result.returncode == 0, result.stderr
    calls = host.log.read_text().splitlines()
    assert [c for c in calls if " prune " in c] == [
        (
            "docker image prune -af --filter until=336h"
            " --filter label!=lifekit.keep=rollback"
        ),
        "docker builder prune -af --filter until=336h",
        # The cap pass without -a: with it, BuildKit deletes shared records the
        # cap does not count and stops above 25 GB (lifekit-vps, 2026-12-24).
        "docker builder prune -f --max-used-space 25000000000",
        "docker volume prune -f",
    ]
    assert "  [image] Total reclaimed space: 1GB" in result.stdout
    assert "[builder]" in result.stdout
    assert "[volume]" in result.stdout


def test_prune_attempts_the_rest_and_fails_when_one_fails(host):
    result = host("--prune", DOCKER_FAIL="image")

    assert result.returncode == 1
    log = host.log.read_text()
    assert "docker builder prune" in log
    assert "docker volume prune" in log


# A docker stand-in that keeps images in a JSON file and applies the `until`
# and `label!=` filters the way dockerd does (ANDed: an image is removed only
# when no container uses it, it is older than `until`, and it lacks the
# label), so the tests check what survives, not just the command line.
FAKE_DOCKER = r"""#!/usr/bin/env python3
import json, os, sys
state = os.environ["STATE"]
args = sys.argv[1:]
with open(state + "/calls", "a") as f:
    f.write(" ".join(args) + "\n")
images = json.load(open(state + "/images.json"))
def filters():
    return [args[i + 1] for i, a in enumerate(args) if a == "--filter"]
def old(i, f):
    return i["age_h"] > int(f.removeprefix("until=").removesuffix("h"))
def has(i, f):
    key, _, val = f.partition("=")
    return i["labels"].get(key) == val
if args[:2] == ["image", "ls"]:
    shown = images
    for f in filters():
        if f == "reference=*:prev":
            shown = [i for i in shown if any(t.endswith(":prev") for t in i["tags"])]
        elif f == "dangling=true":
            shown = [i for i in shown if not i["tags"]]
        elif f.startswith("label="):
            shown = [i for i in shown if has(i, f.removeprefix("label="))]
        elif f.startswith("until="):
            shown = [i for i in shown if old(i, f)]
        else:
            sys.exit(97)
    for i in shown:
        if "{{.ID}}" in args:
            print(i["id"])
        else:
            for t in i["tags"]:
                print(t)
elif args[:3] == ["ps", "-aq", "--filter"] and args[3].startswith("ancestor="):
    for i in images:
        if i["id"] == args[3].removeprefix("ancestor=") and i["used"]:
            print("c0ffee")
elif args == ["ps", "-aq", "--filter", "status=exited"]:
    for c in json.load(open(state + "/containers.json")):
        if c["status"] == "exited":
            print(c["id"][:12])
elif args[:4] == ["inspect", "--type", "container", "--format"]:
    # Renders the template constructs the script uses, as dockerd does; a
    # listed container removed since is an error line and exit 1, as in 29.8.
    import re
    by_id = {c["id"][:12]: c for c in json.load(open(state + "/containers.json"))}
    gone = []
    for cid in args[5:]:
        c = by_id.get(cid)
        if c is None or c.get("removed_since_listed"):
            gone.append(cid)
            continue
        line = args[4]
        line = line.replace("{{.Id}}", c["id"]).replace("{{.Name}}", "/" + c["name"])
        line = line.replace("{{.State.FinishedAt}}", c["finished"])
        line = re.sub(r'\{\{with index \.Config\.Labels "([^"]+)"\}\}\{\{\.\}\}\{\{end\}\}',
                      lambda m: c["labels"].get(m[1], ""), line)
        assert "{{" not in line, line
        print(line)
    for cid in gone:
        print("Error response from daemon: No such container: " + cid, file=sys.stderr)
    sys.exit(1 if gone else 0)
elif args[0] == "rm":
    cs = json.load(open(state + "/containers.json"))
    json.dump([c for c in cs if c["id"] != args[1]], open(state + "/containers.json", "w"))
    print(args[1])
elif args[0] == "rmi":
    target = [i for i in images if i["id"] == args[1]]
    if not target or target[0]["used"] or target[0]["tags"]:
        sys.exit(1)
    images.remove(target[0])
    json.dump(images, open(state + "/images.json", "w"))
    print("Deleted: " + args[1])
elif args[:2] == ["image", "inspect"]:
    for i in images:
        if args[-1] in i["tags"]:
            print(i["labels"].get("lifekit.keep", ""))
elif args[:3] == ["image", "prune", "-af"]:
    def removed(i):
        if i["used"]:
            return False
        for f in filters():
            if f.startswith("until="):
                if not old(i, f):
                    return False
            elif f.startswith("label!="):
                if has(i, f.removeprefix("label!=")):
                    return False
            else:
                sys.exit(98)
        return True
    images[:] = [i for i in images if not removed(i)]
    json.dump(images, open(state + "/images.json", "w"))
    print("Total reclaimed space: 1GB")
elif args[0] == "build":
    # Dockerfile on stdin: FROM a tag in the store, then LABEL key=value lines.
    # The new image starts as old as its source, so a test reads it as it
    # stands once the age floor has passed.
    lines = sys.stdin.read().splitlines()
    ref = next(l.split()[1] for l in lines if l.startswith("FROM "))
    src = next(i for i in images if ref in i["tags"])
    labels = dict(src["labels"])
    for l in lines:
        if l.startswith("LABEL "):
            key, _, val = l.split(None, 1)[1].partition("=")
            labels[key] = val
    tag = args[args.index("-t") + 1]
    for i in images:
        if tag in i["tags"]:
            i["tags"].remove(tag)
    images.append({"id": "built-from-" + src["id"], "tags": [tag],
                   "labels": labels, "used": False, "age_h": src["age_h"]})
    json.dump(images, open(state + "/images.json", "w"))
    print("sha256:built-from-" + src["id"])
elif args[:2] in (["builder", "prune"], ["volume", "prune"]):
    print("Total reclaimed space: 0B")
elif args[:2] == ["volume", "ls"]:
    if os.path.exists(state + "/volume-ls-fails"):
        sys.exit(1)
    if args[2:] != ["--filter", "dangling=true", "--format", "{{.Name}}"]:
        sys.exit(1)
    for v in json.load(open(state + "/volumes.json")):
        if v["dangling"]:
            print(v["name"])
elif args[:2] == ["volume", "inspect"]:
    for v in json.load(open(state + "/volumes.json")):
        if v["name"] == args[-1]:
            print(v["project"])
elif args[:2] == ["volume", "rm"]:
    vols = json.load(open(state + "/volumes.json"))
    json.dump([v for v in vols if v["name"] != args[2]], open(state + "/volumes.json", "w"))
    print(args[2])
else:
    sys.exit(99)
"""


def image(tag, *, days, keep=False, used=False, id=None):
    return {
        "id": id or tag,
        "tags": [tag] if tag else [],
        "labels": {"lifekit.keep": "rollback"} if keep else {},
        "used": used,
        "age_h": days * 24,
    }


@pytest.fixture
def images(tmp_path):
    bin_dir = tmp_path / "fakebin"
    bin_dir.mkdir()
    (bin_dir / "docker").write_text(FAKE_DOCKER)
    (bin_dir / "docker").chmod(0o755)

    def go(stock, volumes=(), list_fails=False, prev_from=None, containers=(), lib=LIB):
        (tmp_path / "volumes.json").write_text(json.dumps(list(volumes)))
        (tmp_path / "containers.json").write_text(json.dumps(list(containers)))
        if list_fails:
            (tmp_path / "volume-ls-fails").write_text("")
        (tmp_path / "images.json").write_text(json.dumps(stock))
        (tmp_path / "calls").write_text("")
        env = {
            **os.environ,
            "PATH": f"{bin_dir}:{os.environ['PATH']}",
            "STATE": str(tmp_path),
            "PRUNE_LIB_DIR": str(lib),
        }
        if prev_from:
            # The deploy's own step that makes :prev on a version bump.
            stamp = subprocess.run(
                [
                    "bash",
                    "-c",
                    f'source {DEPLOY_COMMON} && openclaw_tag_prev "$1"',
                    "_",
                    prev_from,
                ],
                env=env,
                capture_output=True,
                text=True,
                check=False,
            )
            assert stamp.returncode == 0, stamp.stderr
        result = subprocess.run(
            ["bash", str(SCRIPT), "--prune"],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        left = [i["id"] for i in json.loads((tmp_path / "images.json").read_text())]
        calls = (tmp_path / "calls").read_text().splitlines()
        return result, left, calls

    go.containers_left = lambda: [
        c["name"] for c in json.loads((tmp_path / "containers.json").read_text())
    ]
    return go


def test_old_rollback_image_survives_while_old_unlabelled_image_goes(images):
    result, left, _ = images(
        [
            image("lifekit-openclaw:prev", days=30, keep=True),
            image("lifekit-openclaw:local", days=30, used=True),
            image("old/thing:1", days=30),
            image("fresh/thing:1", days=3),
        ]
    )

    assert result.returncode == 0, result.stderr
    assert left == [
        "lifekit-openclaw:prev",
        "lifekit-openclaw:local",
        "fresh/thing:1",
    ]


def test_prev_the_deploy_makes_survives_while_old_gateway_test_tags_go(images):
    # The image the old gateway ran, pinned and made :prev by the deploy, and
    # gateway builds under other tags, none of them labelled by their build.
    result, left, calls = images(
        [
            image("lifekit-openclaw:pin", days=30, id="sha256:oldgateway"),
            image("lifekit-openclaw:local", days=30, used=True),
            image("lifekit-openclaw:rehearse", days=30),
            image("lifekit-openclaw:fix-test", days=3),
        ],
        prev_from="lifekit-openclaw:pin",
    )

    assert result.returncode == 0, result.stderr
    assert "build -q -t lifekit-openclaw:prev -" in calls
    assert left == [
        "lifekit-openclaw:local",
        "lifekit-openclaw:fix-test",
        "built-from-sha256:oldgateway",
    ]


def test_old_untagged_labelled_image_goes_while_tagged_and_used_ones_stay(images):
    result, left, calls = images(
        [
            image("lifekit-openclaw:prev", days=30, keep=True),
            image(None, days=30, keep=True, id="sha256:oldgateway"),
            image(None, days=30, keep=True, used=True, id="sha256:stoppedgateway"),
            image(None, days=3, keep=True, id="sha256:recentgateway"),
        ]
    )

    assert result.returncode == 0, result.stderr
    assert left == [
        "lifekit-openclaw:prev",
        "sha256:stoppedgateway",
        "sha256:recentgateway",
    ]
    assert "rmi sha256:oldgateway" in calls


def test_unlabelled_prev_is_refused_not_pruned(images):
    result, left, calls = images(
        [image("lifekit-openclaw:prev", days=30), image("old/thing:1", days=30)]
    )

    assert result.returncode == 1
    assert "lifekit-openclaw:prev" in result.stderr
    assert left == ["lifekit-openclaw:prev", "old/thing:1"]
    assert not any(c.startswith("image prune") for c in calls)
    assert any(c.startswith("builder prune") for c in calls)
    assert "volume prune -f" in calls


def test_crew_test_volumes_go_while_owned_and_used_volumes_stay(images):
    # Names all match CREW_VOLUME_RE, so each "stays" case fails if its own check breaks.
    volumes = [
        {"name": "fs-1229-nuget", "dangling": True, "project": ""},
        {"name": "nugetcache-p8", "dangling": True, "project": ""},
        {"name": "fs-1230-nuget", "dangling": False, "project": ""},
        {"name": "nugetcache-x", "dangling": True, "project": "xui"},
        {
            "name": "devclaw-toolchains-devclaw-d6048d57",
            "dangling": True,
            "project": "",
        },
    ]
    result, _, calls = images(
        [image("lifekit-openclaw:prev", days=1, keep=True)], volumes
    )

    assert result.returncode == 0, result.stderr
    assert "volume rm fs-1229-nuget" in calls
    assert "volume rm nugetcache-p8" in calls
    assert "volume rm fs-1230-nuget" not in calls
    assert "volume rm nugetcache-x" not in calls
    assert "volume rm devclaw-toolchains-devclaw-d6048d57" not in calls


def test_crew_volume_listing_failure_fails_the_prune(images, tmp_path):
    result, _, calls = images(
        [image("lifekit-openclaw:prev", days=1, keep=True)],
        [{"name": "fs-1229-nuget", "dangling": True, "project": ""}],
        list_fails=True,
    )

    assert result.returncode == 1
    assert not any(c.startswith("volume rm") for c in calls)


def container(name, labels, *, hours_ago, status="exited", **extra):
    finished = datetime.now(timezone.utc) - timedelta(hours=hours_ago)
    return {
        "id": hashlib.sha256(name.encode()).hexdigest(),
        "name": name,
        "status": status,
        # dockerd's own form: nanoseconds and a Z
        "finished": finished.strftime("%Y-%m-%dT%H:%M:%S.%f") + "123Z",
        "labels": labels,
        **extra,
    }


def compose_service(project, service):
    """The labels of a container `docker compose up` created as a service."""
    return {
        "com.docker.compose.project": project,
        "com.docker.compose.service": service,
        "com.docker.compose.oneoff": "False",
    }


# Intent (SCR-598): exited crew containers outside the declared projects are
# removed by the nightly prune; a declared service's container never is. The
# names are leftovers SCR-589's audit found on lifekit-vps.
def test_exited_crew_containers_go_while_service_recent_and_kept_ones_stay(images):
    containers = [
        # a docker run of the compose-built gateway image inherits its labels
        container(
            "scratch-gw-91a3a528-tap1-1798369246",
            {
                "com.docker.compose.project": "openclaw",
                "com.docker.compose.service": "openclaw-gateway",
                "com.docker.compose.version": "5.4.0",
            },
            hours_ago=30,
        ),
        container("rehearse-cron-112355-gw", {}, hours_ago=30),
        container(
            "openclaw-openclaw-cli-run-0867ab12",
            {
                **compose_service("openclaw", "openclaw-cli"),
                "com.docker.compose.oneoff": "True",
            },
            hours_ago=30,
        ),
        container(
            "lockrepro-openclaw-gateway-1",
            compose_service("lockrepro", "openclaw-gateway"),
            hours_ago=30,
        ),
        # a declared service stopped for a month stays
        container("wger-web-1", compose_service("wger", "web"), hours_ago=720),
        # finished 2 hours ago: its task may still read it
        container("busy_dirac", {}, hours_ago=2),
        container("scr266-oc-test", {"lifekit.keep": "debugging"}, hours_ago=30),
        container("mail-probe-dev", {}, hours_ago=30, status="running"),
        # listed, then removed by its owner before the inspect
        container("tmp-lis252-mock", {}, hours_ago=30, removed_since_listed=True),
    ]
    result, _, calls = images(
        [image("lifekit-openclaw:prev", days=1, keep=True)], containers=containers
    )

    assert result.returncode == 0, result.stderr
    assert images.containers_left() == [
        "wger-web-1",
        "busy_dirac",
        "scr266-oc-test",
        "mail-probe-dev",
        "tmp-lis252-mock",
    ]
    # Before the image prune, so an image only a crew container held goes tonight.
    removals = [i for i, c in enumerate(calls) if c.startswith("rm ")]
    assert max(removals) < calls.index(
        "image prune -af --filter until=336h --filter label!=lifekit.keep=rollback"
    )


def test_crew_container_removal_refuses_without_the_project_list(images, tmp_path):
    no_list = tmp_path / "lib-without-the-list"
    no_list.mkdir()
    (no_list / "docker-inspect-listed.sh").write_text(
        (LIB / "docker-inspect-listed.sh").read_text()
    )
    result, _, calls = images(
        [image("lifekit-openclaw:prev", days=1, keep=True)],
        containers=[container("rehearse-cron-112355-gw", {}, hours_ago=30)],
        lib=no_list,
    )

    assert result.returncode == 1
    assert "refusing crew container removal" in result.stderr
    assert images.containers_left() == ["rehearse-cron-112355-gw"]
    assert "volume prune -f" in calls


def test_apply_installs_units_then_check_passes(host):
    assert host("--check").returncode == 1

    result = host()
    assert result.returncode == 0, result.stderr

    timer = host.tmp / "units" / "lifekit-docker-prune.timer"
    assert "OnCalendar=*-*-* 03:30:00" in timer.read_text()
    installed = host.tmp / "usr" / "lifekit-docker-prune.sh"
    assert os.access(installed, os.X_OK)
    assert "systemctl enable --now lifekit-docker-prune.timer" in host.log.read_text()
    assert host("--check").returncode == 0


def test_check_flags_a_stale_installed_copy(host):
    host()
    (host.tmp / "usr" / "lifekit-docker-prune.sh").write_text("#!/bin/sh\n")

    result = host("--check")

    assert result.returncode == 1
    assert "does not match the repository content" in result.stdout


# The bug: the installed copy's own --check compared the file with itself, so it
# read "matches" after the installed copy had drifted from the repository.
def test_installed_copy_check_reports_drift_from_the_repository_copy(host):
    host()
    installed = host.tmp / "usr" / "lifekit-docker-prune.sh"
    with installed.open("a") as f:
        f.write("# a line the repository copy does not have\n")

    result = host.installed("--check")

    assert result.returncode == 1, result.stdout
    assert (
        f"  {installed}: present but does not match the repository content"
        in result.stdout
    )


def test_installed_copy_without_a_repository_copy_cannot_check_but_still_prunes(host):
    host()
    missing = str(host.tmp / "no-checkout" / "docker-prune-policy.sh")

    check = host.installed("--check", PRUNE_REPO_COPY=missing)
    pruned = host.installed("--prune", PRUNE_REPO_COPY=missing)

    assert check.returncode == 2, check.stdout
    assert f"no repository copy at {missing}" in check.stderr
    assert "matches" not in check.stdout
    assert pruned.returncode == 0, pruned.stderr
    assert (
        "docker builder prune -f --max-used-space 25000000000" in host.log.read_text()
    )


def test_install_run_from_the_installed_copy_writes_the_repository_copy(host):
    host()
    installed = host.tmp / "usr" / "lifekit-docker-prune.sh"
    with installed.open("a") as f:
        f.write("# a line the repository copy does not have\n")

    result = host.installed()

    assert result.returncode == 0, result.stderr
    assert installed.read_bytes() == SCRIPT.read_bytes()
