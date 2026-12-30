"""kit-relay's record read, shared by `steps` and `day`, when the app cuts a query.

Intent: the evening journal's fleet lane (`relay.sh day`) and the monthly review's
steps line (`relay.sh steps`) answer from the record even when the app's 250 ms cap
on a panel query stops one attempt. Right after a deploy on 28 Dec 2026, three reads
in a row were refused that way and exited 75, and the next thirty answered: Kit
filed the lane as not read, and the review would have shown steps as not readable.

Intent (a follow-up of that fix): every journal line of steps and day ends with its
cut count, a refused read's too. The evening journal's read of 28 Dec 2026 at 21:31
Dublin time was refused after the app did not answer in 15 s, and its line had no
cuts= field, so the journal lost that read's cuts.

The app's stand-in and its record are test_kit_relay_steps.py's and
test_kit_relay_day.py's; here it also answers the first queries with the refusal the
app sends when it stops one at its cap.
"""

import importlib.util
import re
import time

import pytest
from test_kit_relay import REPO, lines
from test_kit_relay_day import DayRelay, card
from test_kit_relay_steps import work

LENS = REPO / "skills/lens-replies/lens.py"
_spec = importlib.util.spec_from_file_location("lens", LENS)
lens = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(lens)

# What each verb prints for the record below when nothing is cut: one card the
# owner answered and one change merged on 27 Dec, in December's steps.
READS = {
    "day 2026-12-27": {
        "schema": "kit-relay-day.v1",
        "zone": "Europe/Dublin",
        "day": "2026-12-27",
        "cards_answered": 1,
        "changes_merged": 1,
    },
    "steps 2026-12": {
        "schema": "kit-relay-steps.v1",
        "zone": "Europe/Dublin",
        "record_from": "2026-10-20",
        "months": [
            {"month": "2026-12", "closed": 1, "merged": 1, "covered": "whole"},
            {"month": "2026-11", "closed": 0, "merged": 0, "covered": "whole"},
        ],
    },
}


@pytest.fixture
def relay(tmp_path):
    relay = DayRelay(tmp_path)
    relay.cards([card("2026-12-27T21:40:00+00:00", "merge", "Merge when checks pass")])
    relay.record([work("merged", "2026-12-27T19:12:00+00:00")])
    return relay


@pytest.mark.parametrize("cmd", READS)
def test_a_count_the_app_cuts_is_asked_again_until_it_answers(relay, cmd):
    relay.cut(3)
    result = relay.run(cmd)
    assert result.returncode == 0, result.stderr
    assert lines(result) == [READS[cmd]]
    # The same query each time: three cut, the fourth answered.
    asks = [call["argv"] for call in relay.calls()]
    assert len(asks) == 4
    assert all(ask == asks[0] for ask in asks)
    assert relay.logged().splitlines()[-1].endswith(" exit=0 cuts=3")


def test_a_count_read_whole_logs_no_cut(relay):
    result = relay.run("day 2026-12-27")
    assert result.returncode == 0, result.stderr
    assert len(relay.calls()) == 1
    assert relay.logged().splitlines()[-1].endswith(" day day=2026-12-27 exit=0 cuts=0")


def test_a_count_the_app_keeps_cutting_gives_up_before_kits_reader_does(relay):
    relay.cut("every")
    started = time.monotonic()
    result = relay.run("day 2026-12-27")
    took = time.monotonic() - started
    assert result.returncode == 75
    assert result.stdout == b""
    err = result.stderr.decode()
    cuts = len(relay.calls())
    assert cuts > 3
    said = re.fullmatch(
        r"kit-relay: refused: day not read from Infinitary \(the record cut the count"
        rf" {cuts} times in (\d+) s: the query ran past 250 ms and was stopped; narrow it"
        r" with a WHERE or a LIMIT\); try again later\n",
        err,
    )
    assert said, err
    # The relay's 20 s for every attempt of a count.
    assert int(said[1]) <= 20
    assert relay.logged().splitlines()[-1].endswith(f" cuts={cuts}")
    # lens.py day waits this long for the relay, then calls the lane not read
    # with no reason; the relay's own reason reaches the crew instead.
    assert took < lens.READER_SECONDS


@pytest.mark.parametrize("cmd", READS)
@pytest.mark.parametrize("mode", ["sql-refused", "closed", "garbage"])
def test_only_a_cut_is_asked_again(relay, cmd, mode):
    relay.set_mode(mode)
    result = relay.run(cmd)
    assert result.returncode == 75
    assert len(relay.calls()) == 1


@pytest.mark.parametrize(
    "cmd, ending",
    [(cmd, ending) for cmd in READS for ending in ("closed", "sql-refused", "garbage")]
    # An app that does not answer costs the relay's 15 s; day is the read it stopped.
    + [("day 2026-12-27", "stalls")],
)
def test_a_read_refused_after_cuts_logs_them(relay, cmd, ending):
    relay.cut(2, then=ending)
    result = relay.run(cmd)
    assert result.returncode == 75
    assert len(relay.calls()) == 3
    err = result.stderr.decode()
    assert err.startswith("kit-relay: refused: ") and err.endswith("\n"), err
    reason = err.removeprefix("kit-relay: refused: ").removesuffix("\n")
    assert relay.logged().splitlines()[-1] == (
        f"-t kit-relay -p auth.notice -- refused: {reason} cuts=2"
    )


@pytest.mark.parametrize(
    "cmd, sender",
    [("steps 2026-13", ()), ("day 2026-02-30", ()), ("day", ("dashboard",))],
)
def test_a_read_refused_before_it_asks_logs_no_cut(relay, cmd, sender):
    result = relay.run(cmd, sender=sender)
    assert result.returncode == 64
    assert relay.calls() == []
    assert relay.logged().splitlines()[-1].endswith(" cuts=0")
