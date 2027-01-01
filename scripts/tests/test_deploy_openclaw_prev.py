"""The rollback image the build phase of scripts/deploy-openclaw.sh keeps.

On a version change the deploy pins the running gateway image before the
build and makes lifekit-openclaw:prev from the pin with the keep label the
nightly prune skips (openclaw_tag_prev in scripts/lib/deploy-common.sh).
These tests use test_deploy_openclaw.py's docker stub and `env` fixture; the
stub's `docker build` gives the new image the id `labelled` names and keeps
its Dockerfile for `built_from`.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
import test_deploy_openclaw as deploy

# pytest finds a fixture by module attribute; importing it by name trips ruff F811.
env = deploy.env
build_phase = deploy.build_phase
image_tags = deploy.image_tags
labelled = deploy.labelled
built_from = deploy.built_from

# The shared docker stub answers `backup create` with success and no file. This
# wrapper goes in front of it for this module: it writes the archive the backup
# was asked for (even when it then fails, as a killed run leaves a partial one),
# fails the first $BACKUP_FAILS calls, and records the image compose was told to run.
BACKUP_DOCKER = """#!/bin/sh
case " $* " in
  *" backup create "*)
    out="${*#*--output }"; out="${out%% *}"
    touch "$OPENCLAW_BACKUP_DIR/${out##*/}"
    echo "$OPENCLAW_GATEWAY_IMAGE" > "$OPENCLAW_BACKUP_DIR.image"
    n=$(cat "$OPENCLAW_BACKUP_DIR.calls" 2>/dev/null || echo 0); echo $((n + 1)) > "$OPENCLAW_BACKUP_DIR.calls"
    printf '%s\\n' "$*" >> "$DOCKER_CALL_LOG"
    [ "$n" -ge "${BACKUP_FAILS:-0}" ] || { echo "verify failed" >&2; exit 1; }
    exit 0 ;;
esac
exec "$STUB_DOCKER" "$@"
"""


@pytest.fixture(autouse=True)
def _backup_docker(env, tmp_path):
    wrap = tmp_path / "backup-bin"
    wrap.mkdir()
    (wrap / "docker").write_text(BACKUP_DOCKER)
    (wrap / "docker").chmod(0o755)
    path = env["PATH"]
    env["STUB_DOCKER"] = str(Path(path.split(":")[0]) / "docker")
    env["PATH"] = f"{wrap}:{path}"
    env["OPENCLAW_BACKUP_DIR"] = str(tmp_path / "backups")


def test_build_keeps_the_running_image_as_prev_across_the_build_that_moves_local(env):
    # The 2026-10-07 failure: `compose build` re-tags :local to the new image,
    # and under the containerd store the running image is then unaddressable
    # by id. The pin tag taken before the build is what :prev is built from.
    r = build_phase(env)
    assert r.returncode == 0, r.stdout + r.stderr
    calls = Path(env["DOCKER_CALL_LOG"]).read_text().splitlines()
    pin = next(
        i
        for i, c in enumerate(calls)
        if c == "tag sha256:f6e77bf93da9000000000000 lifekit-openclaw:pin"
    )
    build = next(
        i for i, c in enumerate(calls) if c.endswith(" build openclaw-gateway")
    )
    promote = calls.index("build -q -t lifekit-openclaw:prev -")
    stop = next(
        i for i, c in enumerate(calls) if "stop openclaw-cli openclaw-gateway" in c
    )
    assert pin < build < promote < stop
    prev = labelled(env["RUN_IMAGE"])
    assert built_from(env, prev) == (
        "FROM lifekit-openclaw:pin\nLABEL lifekit.keep=rollback\n"
    )
    # The pin is the running image's last tag, which docker keeps while the
    # gateway container uses it.
    assert image_tags(env) == {
        "lifekit-openclaw:local": env["NEW_IMAGE"],
        "lifekit-openclaw:prev": prev,
        "lifekit-openclaw:pin": env["RUN_IMAGE"],
    }


def test_build_stops_before_the_gateway_when_prev_cannot_be_built(env):
    r = build_phase(env, {"STAMP_FAILS": "1", "PREV_IMAGE": "0ld0ld0ld0ld"})
    assert r.returncode == 1, r.stdout + r.stderr  # `exit 1` leaves the shell
    assert "could not build lifekit-openclaw:prev" in r.stderr
    assert "gateway was not touched" in r.stderr
    calls = Path(env["DOCKER_CALL_LOG"]).read_text()
    assert " stop " not in calls
    assert "doctor --fix" not in calls
    assert "rmi 0ld0ld0ld0ld" not in calls.splitlines()
    assert image_tags(env)["lifekit-openclaw:prev"] == "0ld0ld0ld0ld"


def test_build_promotion_drops_the_image_the_old_prev_pointed_to(env):
    r = build_phase(env, {"PREV_IMAGE": "0ld0ld0ld0ld"})
    assert r.returncode == 0, r.stdout + r.stderr
    assert image_tags(env)["lifekit-openclaw:prev"] == labelled(env["RUN_IMAGE"])
    assert "rmi 0ld0ld0ld0ld" in Path(env["DOCKER_CALL_LOG"]).read_text().splitlines()


def test_build_without_a_version_change_leaves_no_pin_and_prev_alone(env):
    # A same-version rebuild that yields the same image id: :local still tags
    # it, so the pin goes. :prev is never retagged.
    r = build_phase(
        env,
        {
            "RUNNING_VER": "2026.9.5",
            "PREV_IMAGE": "0ld0ld0ld0ld",
            "NEW_IMAGE": "f6e77bf93da9",
        },
    )
    assert r.returncode == 0, r.stdout + r.stderr
    tags = image_tags(env)
    assert "lifekit-openclaw:pin" not in tags
    assert tags["lifekit-openclaw:prev"] == "0ld0ld0ld0ld"
    assert "lifekit-openclaw:prev" not in " ".join(
        c
        for c in Path(env["DOCKER_CALL_LOG"]).read_text().splitlines()
        if c.startswith("tag ")
    )


def test_build_without_a_version_change_cannot_untag_the_image_a_container_uses(env):
    # A same-version rebuild with a new image id: the pin is the running
    # image's last tag, docker refuses to drop it, and the deploy goes on.
    # The next deploy removes it once the recreated gateway has moved off.
    r = build_phase(env, {"RUNNING_VER": "2026.9.5", "PREV_IMAGE": "0ld0ld0ld0ld"})
    assert r.returncode == 0, r.stdout + r.stderr
    assert "rc=0" in r.stdout.splitlines()
    tags = image_tags(env)
    assert tags["lifekit-openclaw:pin"] == env["RUN_IMAGE"]
    assert tags["lifekit-openclaw:prev"] == "0ld0ld0ld0ld"


def test_build_clears_a_stale_pin_before_pinning_again(env):
    state = Path(env["IMG_STATE"])
    state.mkdir()
    (state / "lifekit-openclaw_pin").write_text("57a1e57a1e57")
    r = build_phase(env)
    assert r.returncode == 0, r.stdout + r.stderr
    tags = image_tags(env)
    assert tags["lifekit-openclaw:pin"] == env["RUN_IMAGE"]
    assert tags["lifekit-openclaw:prev"] == labelled(env["RUN_IMAGE"])


def test_build_stops_before_the_gateway_when_the_running_image_cannot_be_pinned(env):
    # The box after 2026-10-07: :local already holds the new build, so the
    # running image has no tag and `docker tag` cannot reach it. No rollback
    # image means no swap.
    r = build_phase(env, {"RUN_UNADDRESSABLE": "1"})
    assert r.returncode == 1, r.stdout + r.stderr  # `exit 1` leaves the shell
    assert "cannot be pinned" in r.stderr
    assert "gateway was not touched" in r.stderr
    calls = Path(env["DOCKER_CALL_LOG"]).read_text()
    assert " stop " not in calls
    assert "doctor --fix" not in calls
    assert "lifekit-openclaw:prev" not in " ".join(
        c for c in calls.splitlines() if c.startswith("tag ")
    )


def test_build_accepts_an_existing_prev_of_the_running_version_when_unpinnable(env):
    # The one-time recovery: the operator rebuilt the running version and
    # tagged it :prev; the deploy keeps it and carries on with the swap.
    r = build_phase(
        env,
        {
            "RUN_UNADDRESSABLE": "1",
            "PREV_IMAGE": "9a9a9a9a9a9a",
            "PREV_VER": "2026.9.4",
        },
    )
    assert r.returncode == 0, r.stdout + r.stderr
    assert "rc=0" in r.stdout.splitlines()
    assert "keeping existing :prev (OpenClaw 2026.9.4)" in r.stdout
    assert image_tags(env)["lifekit-openclaw:prev"] == "9a9a9a9a9a9a"
    assert "doctor --fix --non-interactive" in Path(env["DOCKER_CALL_LOG"]).read_text()


def test_build_refuses_an_unpinnable_image_when_prev_is_another_version(env):
    r = build_phase(
        env,
        {
            "RUN_UNADDRESSABLE": "1",
            "PREV_IMAGE": "9a9a9a9a9a9a",
            "PREV_VER": "2026.9.3",
        },
    )
    assert r.returncode == 1, r.stdout + r.stderr
    assert "prev is 2026.9.3, not 2026.9.4" in r.stderr
    assert "doctor --fix" not in Path(env["DOCKER_CALL_LOG"]).read_text()


def test_build_with_no_gateway_container_stops_on_a_version_change(env):
    # RUNNING_VER cannot come from nowhere in production; the stub reports one
    # regardless, which is what a bump with an unreadable container looks like.
    r = build_phase(env, {"NO_GATEWAY": "1"})
    assert r.returncode == 1, r.stdout + r.stderr
    assert "cannot be pinned" in r.stderr


def test_a_version_change_takes_a_full_verified_backup_before_the_gateway_stops(env):
    # Not --only-config: that archive holds openclaw.json alone and is no
    # rollback point. The archive goes outside the state dir, and backup create
    # runs while the old gateway still serves.
    backups = Path(env["OPENCLAW_BACKUP_DIR"])
    r = build_phase(env)
    assert r.returncode == 0, r.stdout + r.stderr
    calls = Path(env["DOCKER_CALL_LOG"]).read_text().splitlines()
    backup = next(i for i, c in enumerate(calls) if " backup create " in c)
    stop = next(
        i for i, c in enumerate(calls) if "stop openclaw-cli openclaw-gateway" in c
    )
    doctor = next(
        i for i, c in enumerate(calls) if "doctor --fix --non-interactive" in c
    )
    assert backup < stop < doctor
    assert "--only-config" not in calls[backup]
    assert "--verify" in calls[backup]
    assert "--no-include-workspace" in calls[backup]
    # The release being left writes the archive the :prev restore reads.
    assert Path(f"{backups}.image").read_text().strip() == "lifekit-openclaw:prev"
    assert f"-v {backups}:/backups" in calls[backup]
    assert "--output /backups/openclaw-full-2026.9.4-to-2026.9.5-" in calls[backup]
    assert len(list(backups.glob("openclaw-full-2026.9.4-to-2026.9.5-*.tar.gz"))) == 1


def test_a_failed_backup_stops_the_deploy_with_the_gateway_untouched(env):
    r = build_phase(env, {"BACKUP_FAILS": "2"})
    assert r.returncode != 0
    assert "Refusing to migrate without a rollback point" in r.stderr
    calls = Path(env["DOCKER_CALL_LOG"]).read_text()
    assert " stop " not in calls
    assert "doctor --fix" not in calls
    assert not list(Path(env["OPENCLAW_BACKUP_DIR"]).glob("openclaw-full-*"))


def test_only_the_last_two_full_backups_are_kept(env):
    backups = Path(env["OPENCLAW_BACKUP_DIR"])
    backups.mkdir()
    for n, name in enumerate(("a", "b", "c")):
        f = backups / f"openclaw-full-old-{name}.tar.gz"
        f.write_text("")
        os.utime(f, (1_000_000 + n, 1_000_000 + n))
    other = backups / "restore-keep-me"
    other.mkdir()
    assert build_phase(env).returncode == 0
    names = sorted(p.name for p in backups.iterdir())
    assert "openclaw-full-old-a.tar.gz" not in names
    assert "openclaw-full-old-b.tar.gz" not in names
    assert "openclaw-full-old-c.tar.gz" in names
    assert "restore-keep-me" in names
    assert len([n for n in names if n.startswith("openclaw-full-2026")]) == 1


def test_a_backup_that_fails_once_is_retried_once(env):
    # OpenClaw's backup docs: a file changing mid-backup can fail the command.
    r = build_phase(env, {"BACKUP_FAILS": "1"})
    assert r.returncode == 0, r.stdout + r.stderr
    calls = Path(env["DOCKER_CALL_LOG"]).read_text().splitlines()
    assert len([c for c in calls if " backup create " in c]) == 2
    assert len(list(Path(env["OPENCLAW_BACKUP_DIR"]).glob("openclaw-full-2026*"))) == 1


def test_the_gateway_service_image_is_the_variable_the_backup_sets():
    # The backup runs on :prev only because compose reads this variable.
    compose = (deploy.REPO / "compose/openclaw/docker-compose.yml").read_text()
    gateway = compose.split("\n  openclaw-gateway:\n", 1)[1].split(
        "\n  openclaw-cli:", 1
    )[0]
    assert "    image: ${OPENCLAW_GATEWAY_IMAGE:-lifekit-openclaw:local}\n" in gateway
