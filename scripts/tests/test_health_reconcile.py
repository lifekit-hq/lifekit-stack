"""The health declarations check, its daily alert and their units (issue 1039).

Every value here is made up: real targets, gym days and exercise names live only
on the vault health page. A fake docker answers for the gateway, the wger
database and notify-relay.
"""

from __future__ import annotations

import configparser
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
HEALTH = REPO / "scripts/health"
CHECK = REPO / "scripts/check-health-declarations.sh"
ALERT = HEALTH / "drift-alert.py"

TARGETS = {"calories_kcal": 4321, "protein_g": 287, "fat_g": 93}
GYM = {"Tue": ["Zzz Press", "Zzz Row"], "Sat": ["Zzz Hinge"]}
TARGET_GOALS = {"goal_energy": 4321, "goal_protein": 287, "goal_fat": 93}
VALUES = ["4321", "4322", "287", "93", "Zzz", "Tue", "Sat", "Friday"]

# Answers from files in $FAKE: the wger container ids and what each of the two
# queries returns.
FAKE_DOCKER = """#!/bin/bash
echo "$*" >> "$FAKE/calls"
case "$*" in
  "ps -aq "*project=wger*) cat "$FAKE/wger_all" ;;
  "ps -q "*project=wger*) cat "$FAKE/wger_db" ;;
  "ps -q "*service=notify-relay*) echo relay ;;
  "exec -i -e PGOPTIONS=-c default_transaction_read_only=on db psql "*)
    sql="$(cat)"
    case "$sql" in
      *nutrition_nutritionplan*) cat "$FAKE/plan" ;;
      *) cat "$FAKE/routine" ;;
    esac ;;
  "exec -i relay node -e "*) cat >> "$FAKE/posts"; echo >> "$FAKE/posts"; exit "${RELAY_EXIT:-0}" ;;
  *) echo "unexpected: $*" >&2; exit 9 ;;
esac
"""


NO_GYM = object()


def page(nutrition=TARGETS, gym=GYM) -> str:
    doc = {"nutrition": nutrition} | ({} if gym is NO_GYM else {"gym": gym})
    block = yaml.safe_dump(doc, sort_keys=False)
    return f"# Health\n\nProse.\n\n```yaml health-declared\n{block}```\n\nMore.\n"


class Box:
    """A server on which every copy agrees with the page, until a test edits it."""

    def __init__(self, tmp_path: Path):
        self.root = tmp_path
        self.dir = tmp_path / "fake"
        self.vault = tmp_path / "vault"
        (self.vault / "domains").mkdir(parents=True)
        self.dir.mkdir()
        docker = tmp_path / "docker"
        docker.write_text(FAKE_DOCKER)
        docker.chmod(0o755)
        self.env = {
            **os.environ,
            "DOCKER": str(docker),
            "FAKE": str(self.dir),
            "LIFEKIT_LIFE_DIR": str(self.vault),
        }
        self.env.pop("HEALTH_MANIFEST", None)
        self.page(page())
        self.put(wger_all="db\nweb\n", wger_db="db\n")
        self.plan(goal_energy=4321, goal_protein=287, goal_fat=93)
        self.routine({"Tue - A": ["Zzz Row", "Zzz Press"], "Saturday": ["Zzz Hinge"]})

    def put(self, **files: str) -> None:
        for name, text in files.items():
            (self.dir / name).write_text(text)

    def page(self, text: str) -> None:
        (self.vault / "domains/health.md").write_text(text)

    def plan(self, **goals) -> None:
        row = dict.fromkeys(
            f"goal_{n}" for n in ("energy", "protein", "carbohydrates", "fat", "fiber")
        )
        self.put(plan=json.dumps(row | goals))

    def routine(self, days: dict) -> None:
        rows = [{"name": n, "exercises": e} for n, e in days.items()]
        self.put(routine=json.dumps({"days": rows}))

    def check(self, **env) -> subprocess.CompletedProcess:
        return subprocess.run(
            [str(CHECK)],
            env=self.env | env,
            capture_output=True,
            text=True,
            timeout=60,
        )

    def alert(self, **env) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, str(ALERT)],
            env=self.env | env,
            capture_output=True,
            text=True,
            timeout=60,
        )

    def posts(self) -> list[dict]:
        path = self.dir / "posts"
        if not path.exists():
            return []
        return [json.loads(line) for line in path.read_text().splitlines() if line]

    def assert_no_value(self, *texts: str) -> None:
        # Errors name the page by its path under pytest's numbered temp folder,
        # and pytest-4393 holds "93": the path is masked so only what the script
        # chose to print is checked. A marker, not "", keeps the text on either
        # side from joining into a value.
        for text in texts:
            text = text.replace(str(self.root), "<tmp>")
            for value in VALUES:
                assert value not in text, f"{value!r} printed:\n{text}"


@pytest.fixture
def box(tmp_path):
    return Box(tmp_path)


def test_agreement_exits_0(box):
    r = box.check()
    assert r.returncode == 0, r.stdout + r.stderr
    assert [line.split()[-1] for line in r.stdout.splitlines()] == ["ok"] * 2
    assert r.stderr == ""
    box.assert_no_value(r.stdout)


def test_a_nutrition_only_block_skips_the_gym_check(box):
    box.page(page(gym=NO_GYM))
    box.put(routine="Zzz 4321")
    r = box.check()
    assert r.returncode == 0, r.stdout + r.stderr
    assert "wger routine           ok     skipped: the page declares no gym\n" in (
        r.stdout
    )
    assert r.stdout.count(" ok") == 2
    box.assert_no_value(r.stdout, r.stderr)


def test_a_nutrition_only_block_still_reports_nutrition_drift(box):
    box.page(page(gym=NO_GYM))
    box.plan(goal_energy=4321, goal_protein=4322, goal_fat=93)
    r = box.check()
    assert r.returncode == 1, r.stdout + r.stderr
    assert "wger nutrition plan    drift  goal_protein differs\n" in r.stdout
    box.assert_no_value(r.stdout, r.stderr)


def test_a_target_no_copy_holds_is_accepted_on_the_page(box):
    # Intent: the health page keeps its sugar and saturated-fat targets after the
    # cutover to wger, whose plan has no goal for either.
    box.page(page(nutrition=TARGETS | {"sugar_g": 4322, "sat_fat_g": 4322}))
    r = box.check()
    assert r.returncode == 0, r.stdout + r.stderr
    box.assert_no_value(r.stdout, r.stderr)


@pytest.mark.parametrize(
    ("plan", "expected"),
    [
        ({"goal_energy": 4321, "goal_fat": 93}, "goal_protein not set"),
        (TARGET_GOALS | {"goal_fiber": 4322}, "goal_fiber not on the page"),
        (TARGET_GOALS | {"goal_fat": "93"}, "goal_fat differs"),
    ],
)
def test_wger_plan_drift(box, plan, expected):
    box.plan(**plan)
    r = box.check()
    assert r.returncode == 1, r.stdout + r.stderr
    assert expected in r.stdout
    box.assert_no_value(r.stdout, r.stderr)


def test_a_wger_plan_goal_that_differs_is_drift(box):
    box.plan(goal_energy=4321, goal_protein=4322, goal_fat=93)
    r = box.check()
    assert r.returncode == 1, r.stdout + r.stderr
    assert "wger nutrition plan    drift  goal_protein differs\n" in r.stdout
    assert "wger.py nutrition <plan.json>" in r.stdout
    box.assert_no_value(r.stdout, r.stderr)


@pytest.mark.parametrize(
    ("days", "expected"),
    [
        (
            {"Tue": ["Zzz Press", "Zzz Row"]},
            "days: a gym day of the page has no training day",
        ),
        (
            {"Tue": GYM["Tue"], "Sat": GYM["Sat"], "Friday": ["Zzz Curl"]},
            "days: a training day is not a gym day of the page",
        ),
        (
            {"Tue": GYM["Tue"], "Sat": GYM["Sat"], "Push": ["Zzz Curl"]},
            "days: a training day names no weekday",
        ),
        (
            {"Tue": GYM["Tue"], "Sat": ["Zzz Other"]},
            "exercises of gym day 2 in the block differ",
        ),
    ],
)
def test_wger_routine_drift(box, days, expected):
    box.routine(days)
    r = box.check()
    assert r.returncode == 1, r.stdout + r.stderr
    assert f"wger routine           drift  {expected}\n" in r.stdout
    assert "wger.py routine routines/gym.json --replace" in r.stdout
    box.assert_no_value(r.stdout, r.stderr)


@pytest.mark.parametrize(
    "files",
    [{"plan": "", "routine": ""}, {"wger_all": "", "wger_db": ""}],
    ids=["no current plan or routine", "no wger on this box"],
)
def test_a_copy_that_does_not_exist_agrees(box, files):
    box.put(**files)
    r = box.check()
    assert r.returncode == 0, r.stdout + r.stderr
    assert r.stdout.count("no such copy here") == 2


@pytest.mark.parametrize(
    "files",
    [
        {"wger_db": ""},
        {"plan": "Zzz 4321"},
        {"routine": '{"days": [{"Zzz": 4321}]}'},
    ],
    ids=[
        "wger database stopped",
        "plan answer",
        "routine answer",
    ],
)
def test_a_copy_that_cannot_be_read_exits_3(box, files):
    box.put(**files)
    r = box.check()
    assert r.returncode == 3, r.stdout + r.stderr
    assert "error  could not check:" in r.stdout
    box.assert_no_value(r.stdout, r.stderr)


def test_drift_wins_over_a_copy_that_cannot_be_read(box):
    box.put(routine='{"days": [{"Zzz": 4321}]}')
    box.plan(goal_energy=4322)
    r = box.check()
    assert r.returncode == 1, r.stdout + r.stderr
    assert "could not check" in r.stdout and "goal_energy differs" in r.stdout
    box.assert_no_value(r.stdout, r.stderr)


@pytest.mark.parametrize(
    "text",
    [
        "# Health\n\nZzz 4321\n",
        page() + page(),
        "```yaml health-declared\nnutrition: {calories_kcal: 4321\n```\n",
        page(nutrition={"calories_kcal": "4321 Zzz"}),
        page(nutrition={"Zzz": 4321}),
        page(gym={"Tue": "Zzz Press"}),
        page(gym={"Zzz": ["Zzz Press"]}),
        page(gym="Zzz Press"),
        page(gym=None),
    ],
    ids=[
        "no block",
        "two blocks",
        "yaml",
        "not a number",
        "key",
        "list",
        "day",
        "gym type",
        "empty gym",
    ],
)
def test_an_unusable_page_exits_3_without_quoting_it(box, text):
    box.page(text)
    r = box.check()
    assert r.returncode == 3, r.stdout + r.stderr
    assert "could not check:" in r.stderr and "health-declared" in r.stderr
    box.assert_no_value(r.stdout, r.stderr)


def test_a_value_in_the_temp_folder_path_is_not_a_leak(tmp_path):
    # Bug: a run whose temp folder was pytest-4393 failed the unusable-page
    # cases on "93" in the page path, though no value had leaked.
    box = Box(tmp_path / "pytest-4393")
    box.page("# Health\n\nZzz 4321\n")
    r = box.check()
    assert r.returncode == 3, r.stdout + r.stderr
    assert "pytest-4393/vault/domains/health.md" in r.stderr
    box.assert_no_value(r.stdout, r.stderr)


def test_a_missing_page_exits_3(box):
    (box.vault / "domains/health.md").unlink()
    r = box.check()
    assert r.returncode == 3 and "cannot read" in r.stderr


def test_bad_manifest_and_usage_exit_2(box, tmp_path):
    bad = tmp_path / "bad.yaml"
    bad.write_text("copies: []\n")
    r = box.check(HEALTH_MANIFEST=str(bad))
    assert r.returncode == 2 and "bad manifest" in r.stderr
    r = subprocess.run(
        [sys.executable, str(HEALTH / "reconcile.py")], capture_output=True, text=True
    )
    assert r.returncode == 2 and "usage:" in r.stderr


# --- the daily alert ---------------------------------------------------------


def test_alert_is_silent_on_agreement(box):
    r = box.alert()
    assert r.returncode == 0, r.stdout + r.stderr
    assert box.posts() == []


def test_alert_sends_one_message_on_drift(box):
    box.plan(**TARGET_GOALS | {"goal_protein": 4322})
    r = box.alert()
    assert r.returncode == 0, r.stdout + r.stderr
    [env] = box.posts()
    assert env["level"] == "act" and env["source"] == "host"
    assert env["headline"] == "Health values drifted: wger nutrition plan"
    assert "goal_protein differs" in env["detail"]
    assert len(env["action"]) <= 400
    box.assert_no_value(json.dumps(env), r.stdout, r.stderr)


def test_alert_fails_the_unit_when_it_cannot_check_or_deliver(box):
    box.put(wger_db="")
    r = box.alert()
    assert r.returncode == 1 and "exit 3" in r.stderr and box.posts() == []
    box.put(wger_db="db\n")
    box.plan(**TARGET_GOALS | {"goal_protein": 4322})
    r = box.alert(RELAY_EXIT="1")
    assert r.returncode == 1 and "not delivered" in r.stderr


# --- the units ---------------------------------------------------------------


def read_unit(path: Path) -> configparser.ConfigParser:
    unit = configparser.ConfigParser(interpolation=None, strict=False)
    unit.optionxform = str
    unit.read(path)
    return unit


@pytest.mark.parametrize("enable", [False, True])
def test_installer_writes_the_units_and_enables_only_on_request(tmp_path, enable):
    calls = tmp_path / "systemctl.log"
    systemctl = tmp_path / "systemctl"
    systemctl.write_text(f'#!/bin/sh\necho "$*" >> {calls}\n')
    systemctl.chmod(0o755)
    root = tmp_path / "root"
    env = {
        **os.environ,
        "INSTALL_ROOT": str(root),
        "SYSTEMCTL": str(systemctl),
        "REPO_DIR": "/srv/lifekit-stack",
        "LIFEKIT_USER": "deployer",
        "ENABLE": "1" if enable else "",
    }
    subprocess.run(
        ["bash", str(HEALTH / "install-health-declarations.sh")], env=env, check=True
    )
    units = root / "etc/systemd/system"
    service = read_unit(units / "lifekit-health-declarations.service")
    assert service["Service"]["User"] == "deployer"
    assert service["Service"]["ExecStart"] == (
        "/usr/bin/python3 /srv/lifekit-stack/scripts/health/drift-alert.py"
    )
    timer = read_unit(units / "lifekit-health-declarations.timer")
    assert timer["Timer"]["OnCalendar"].startswith("*-*-* ")
    assert timer["Timer"]["Persistent"] == "true"
    assert ("enable --now" in calls.read_text()) is enable
