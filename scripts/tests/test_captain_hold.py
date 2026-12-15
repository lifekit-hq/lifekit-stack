"""Behaviour of scripts/kit-held/captain_hold.py: the Hub wrapper around the
firstmate home's captain-hold primitive, and the text helpers its callers share
(kit_held.py, unrouted.py). Hub is driven against stub `fm-captain-hold.sh` and
`tasks-axi` scripts that keep one hub.json, the way a real home keeps its items.
"""

from __future__ import annotations

import importlib.util
import json
import stat
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "scripts/kit-held/captain_hold.py"

spec = importlib.util.spec_from_file_location("captain_hold", SCRIPT)
hold = importlib.util.module_from_spec(spec)
sys.modules["captain_hold"] = hold
spec.loader.exec_module(hold)

HOLD = """#!{py}
import json, os, sys
s = os.environ["STUB_STATE"] + "/hub.json"
d = json.load(open(s)) if os.path.exists(s) else {{}}
a = sys.argv[1:]
if a[1] == "held-broken":
    print("boom\\nmulti-line", file=sys.stderr)
    sys.exit(9)
if a[0] == "open":
    st = d.get(a[1], {{}}).get("state")
    sys.exit({{"open": 0, "closed": 1, None: 3}}[st])
if a[0] == "hold":
    opt = dict(zip(a[2::2], a[3::2]))
    old = d.get(a[1], {{}})
    d[a[1]] = {{
        "state": "open",
        "title": opt.get("--title", old.get("title")),
        "reason": opt["--reason"],
        "holds": old.get("holds", 0) + 1,
        "home": os.environ["FM_HOME"],
        "cwd": os.getcwd(),
    }}
    json.dump(d, open(s, "w"))
if a[0] == "answer":
    d[a[1]].update(state="closed", decision=open(a[3]).read().strip())
    json.dump(d, open(s, "w"))
"""
TASKS = """#!{py}
import json, os, sys
s = os.environ["STUB_STATE"] + "/hub.json"
d = json.load(open(s))
a = sys.argv[1:]
if a[0] == "update":
    d[a[1]]["title"] = a[3]
    json.dump(d, open(s, "w"))
if a[0] == "reopen":
    d[a[1]]["state"] = "queued"
    d[a[1]].pop("decision", None)
    json.dump(d, open(s, "w"))
if a[0] == "show":
    text = d[a[1]].get("decision")
    body = "Captain hold set: x" if text is None else (
        "Resolution recorded by fm-captain-hold.\\n\\nCaptain decision:\\n" + text)
    print("task:")
    print("  body: " + json.dumps(body))
"""


class Home:
    def __init__(self, tmp: Path, monkeypatch):
        self.state = tmp / "state"
        self.state.mkdir()
        self.home = tmp / "home"
        (self.home / "bin").mkdir(parents=True)
        tasks = tmp / "tasks-axi"
        for path, text in (
            (self.home / "bin/fm-captain-hold.sh", HOLD),
            (tasks, TASKS),
        ):
            path.write_text(text.format(py=sys.executable))
            path.chmod(path.stat().st_mode | stat.S_IEXEC)
        monkeypatch.setenv("STUB_STATE", str(self.state))
        monkeypatch.setenv("TASKS_AXI", str(tasks))
        self.hub = hold.Hub(str(self.home))

    def items(self) -> dict:
        path = self.state / "hub.json"
        return json.loads(path.read_text()) if path.exists() else {}


@pytest.fixture
def home(tmp_path, monkeypatch):
    return Home(tmp_path, monkeypatch)


# ---------------------------------------------------------------- text helpers


@pytest.mark.parametrize(
    ("text", "want"),
    [
        ("plain", "plain"),
        ("  a \n b\t\tc  ", "a b c"),
        ("ctrl\x00\x07chars\x1b[0m", "ctrl chars [0m"),
        ("del\x7fchar", "del char"),
        ("", ""),
    ],
)
def test_one_line_collapses_whitespace_and_control_characters(text, want):
    assert hold.one_line(text) == want


@pytest.mark.parametrize(
    ("key", "want"),
    [
        ("Dentist-Booking", "dentist-booking"),
        ("a b/c_d", "a-b-c-d"),
        ("--edge--", "edge"),
        ("https://x.y/Z?q=1", "https-x-y-z-q-1"),
    ],
)
def test_slug_is_a_lowercase_dash_id(key, want):
    assert hold.slug(key) == want


def test_item_id_numbers_only_the_repeats():
    assert hold.item_id("held-abc", 1) == "held-abc"
    assert hold.item_id("held-abc", 2) == "held-abc-2"
    assert hold.item_id("held-abc", 11) == "held-abc-11"


# ---------------------------------------------------------------- the hub


def test_state_reads_open_closed_and_absent(home):
    assert home.hub.state("held-x") == "absent"
    home.hub.hold("held-x", "Title", "why")
    assert home.hub.state("held-x") == "open"
    home.hub.close("held-x", "done")
    assert home.hub.state("held-x") == "closed"


def test_an_unknown_exit_is_an_error_naming_the_item_and_one_stderr_line(home):
    with pytest.raises(RuntimeError) as err:
        home.hub.state("held-broken")
    text = str(err.value)
    assert "fm-captain-hold open held-broken exit 9" in text
    assert "boom multi-line" in text and "\n" not in text


def test_hold_places_the_reason_and_title_and_runs_in_the_home(home):
    home.hub.hold("held-x", "A title", "the reason")
    item = home.items()["held-x"]
    assert (item["title"], item["reason"]) == ("A title", "the reason")
    assert item["home"] == str(home.home) and item["cwd"] == str(home.home)


def test_hold_without_a_title_keeps_the_items_title(home):
    home.hub.hold("held-x", "A title", "first")
    home.hub.hold("held-x", None, "second")
    item = home.items()["held-x"]
    assert (item["title"], item["reason"], item["holds"]) == ("A title", "second", 2)


def test_a_refused_hold_raises(home):
    with pytest.raises(RuntimeError, match="fm-captain-hold hold held-broken exit 9"):
        home.hub.hold("held-broken", "t", "r")


def test_close_records_why_in_place_of_the_owners_words(home):
    home.hub.hold("held-x", "t", "r")
    home.hub.close("held-x", "Already filed")
    item = home.items()["held-x"]
    assert item["state"] == "closed" and item["decision"] == "Already filed"
    assert home.hub.decision("held-x") == "Already filed"


def test_decision_is_none_while_the_owner_has_not_answered(home):
    home.hub.hold("held-x", "t", "r")
    assert home.hub.decision("held-x") is None


def test_decision_returns_the_newest_recorded_answer(home):
    home.hub.hold("held-x", "t", "r")
    home.hub.close("held-x", "approve")
    assert home.hub.decision("held-x") == "approve"


def test_reopen_puts_a_closed_item_back_under_its_hold_with_a_new_reason(home):
    home.hub.hold("held-x", "t", "first")
    home.hub.close("held-x", "approve")
    home.hub.reopen("held-x", "second")
    item = home.items()["held-x"]
    assert item["state"] == "open" and item["reason"] == "second"
    assert "decision" not in item


def test_retitle_updates_the_title(home):
    home.hub.hold("held-x", "t (seen 1x)", "r")
    home.hub.retitle("held-x", "t (seen 2x)")
    assert home.items()["held-x"]["title"] == "t (seen 2x)"


def test_tasks_axi_is_split_like_a_command_line(tmp_path, monkeypatch):
    monkeypatch.setenv("TASKS_AXI", "node /opt/tasks axi")
    assert hold.Hub(str(tmp_path)).tasks == ["node", "/opt/tasks", "axi"]
    monkeypatch.delenv("TASKS_AXI")
    assert hold.Hub(str(tmp_path)).tasks == ["tasks-axi"]
