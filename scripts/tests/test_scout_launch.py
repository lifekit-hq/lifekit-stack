"""The same-day launch message (scripts/scout/scout_launch.py, run by scout-fetch.sh).

What this file pins: a run whose new candidates hold a launch (OpenAI Product or
Release, or an "Introducing" / "Meet" title) sends one info envelope to
notify-relay, each launch once; a run without one sends nothing; launches fetched
before the first such run are not announced; a relay failure never fails the
run, is reported once per streak and is retried next run; bullets are cut to 150
characters, links to 3, and link text by its escaped length. The relay is the
stub docker of test_scout_fetch.py.
"""

from __future__ import annotations

from test_scout_fetch import LENS, Env, quiet_notes

# LIS-404 same-day-launches: a launch (OpenAI news in category Product or
# Release, or a web:openai-news / web:claude-articles title starting
# "Introducing" or "Meet") reaches the owner's Telegram the morning it is
# fetched, once, without a model turn.
LAUNCH_LENS = """---
name: scout-lens-launch
status: active
scout: on
---

## Sources
```ini
[DEFAULT]
output = feed2exec.plugins.echo

[web:openai-news]
url = https://x.test/openai.atom
args = web:openai-news https://openai.com/index/meet-skydive 'Meet Skydive' 'summary=Skydive is a fast on-device agent runtime for OpenAI models.' category=Product

[web:claude-articles]
url = https://x.test/claude.atom
args = web:claude-articles https://claude.com/resources/articles/auto-model-router 'Introducing a model router for Claude Enterprise' 'summary=Route each request to the right Claude model automatically.'

[web:customer]
url = https://x.test/customer.atom
args = web:openai-news https://openai.com/business/customer-stories/mixi-codex 'How teams across MIXI build software with Codex' category=Customer
```
"""


def launch_env(tmp_path) -> Env:
    e = Env(tmp_path)
    e.lens("launch", LAUNCH_LENS)
    e.run()  # first sighting: the back catalogue is caught up, not announced
    return e


def test_a_run_with_launches_sends_one_info_message_and_each_launch_only_once(tmp_path):
    e = launch_env(tmp_path)
    assert e.envelopes() == []

    r = e.run(F2E_GROW="1", date="2026-11-17")
    assert r.returncode == 0
    [env] = e.envelopes()
    assert env["level"] == "info" and env["source"] == "scout"
    assert env["headline"] == (
        "2 new launches: Meet Skydive; Introducing a model router for Claude Enterprise"
    )
    assert env["body"].splitlines() == [
        "• Meet Skydive: Skydive is a fast on-device agent runtime for OpenAI models.",
        "• Introducing a model router for Claude Enterprise: Route each request to the right Claude model automatically.",
    ]
    assert [x["url"] for x in env["links"]] == [
        "https://openai.com/index/meet-skydive",
        "https://claude.com/resources/articles/auto-model-router",
    ]
    assert quiet_notes(e) == [] and not [
        n for n in e.notes() if "launch" in n
    ]  # the Inbox hears nothing

    e.run(F2E_GROW="1", date="2026-11-17")  # same candidates, nothing new
    e.run(F2E_GROW="2", date="2026-11-18")  # the same two links again, another day
    assert len(e.envelopes()) == 1


def test_a_run_without_a_launch_sends_nothing(tmp_path):
    e = Env(tmp_path)
    e.lens(
        "launch",
        LAUNCH_LENS.replace("[web:openai-news]", "[web:customer-a]")
        .replace("'Meet Skydive'", "'Skydive pricing'")
        .replace("category=Product", "category=Research")
        .replace(
            "'Introducing a model router for Claude Enterprise'",
            "'A model router for Claude'",
        ),
    )
    e.run()
    e.run(F2E_GROW="1", date="2026-11-17")
    assert e.candidates("2026-11-17")  # items were fetched
    assert e.envelopes() == []


def test_an_openai_item_in_category_product_is_a_launch_whatever_its_title(tmp_path):
    e = Env(tmp_path)
    e.lens(
        "launch",
        LAUNCH_LENS.replace("'Meet Skydive'", "'GPT-Live-1.2 is rolling out'")
        .replace(
            "https://claude.com/resources/articles/auto-model-router",
            "https://claude.com/x",
        )
        .replace(
            "'Introducing a model router for Claude Enterprise'", "'Router notes'"
        ),
    )
    e.run()
    e.run(F2E_GROW="1", date="2026-11-17")
    [env] = e.envelopes()
    assert env["headline"] == "new launch: GPT-Live-1.2 is rolling out"


def test_a_launch_fetched_before_the_first_message_run_is_not_announced(tmp_path):
    e = Env(tmp_path)
    e.lens(
        "empty", LENS.replace("scout: on", "scout: off")
    )  # a lens dir with nothing to fetch
    old = e.state / "candidates/2026-12-15.txt"
    old.parent.mkdir(parents=True)
    old.write_text(
        "harness\tweb:openai-news https://openai.com/index/meet-skydive 'Meet Skydive'\n"
    )
    e.run(date="2026-12-16")
    assert (
        e.envelopes() == []
    )  # the back catalogue before the deploy is recorded as sent

    (e.state / "candidates/2026-12-17.txt").write_text(
        "harness\tweb:openai-news https://openai.com/index/meet-skydive 'Meet Skydive'\n"
        "harness\tweb:openai-news https://openai.com/index/meet-next 'Meet Next' 'summary=A new thing.'\n"
    )
    e.run(date="2026-12-17")
    [env] = e.envelopes()
    assert env["headline"] == "new launch: Meet Next"


def test_a_relay_failure_never_fails_the_fetch_and_the_launch_is_sent_next_run(
    tmp_path,
):
    e = launch_env(tmp_path)
    r = e.run(F2E_GROW="1", date="2026-11-17", RELAY_FAIL="1")
    assert r.returncode == 0
    assert e.envelopes() == []
    assert "launch message not sent" in r.stderr
    assert [n for n in e.notes() if "scout-launch-failed-2026-11-17" in n]
    e.run(F2E_GROW="1", date="2026-11-17", RELAY_FAIL="1")
    assert (
        len([n for n in e.notes() if "scout-launch-failed" in n]) == 1
    )  # once per streak

    e.run(
        date="2026-11-18"
    )  # the relay is back; no new item, the launches are still unsent
    [env] = e.envelopes()
    assert env["headline"].startswith("2 new launches: Meet Skydive")
    e.run(date="2026-11-19")
    assert len(e.envelopes()) == 1


def test_a_long_summary_is_cut_to_150_characters_and_at_most_3_links_are_sent(tmp_path):
    e = Env(tmp_path)
    old = e.state / "candidates/2026-12-15.txt"
    old.parent.mkdir(parents=True)
    old.write_text("x\tweb:openai-news https://openai.com/index/seed 'Meet Seed'\n")
    e.run(date="2026-12-16")
    long = "word " * 60
    (e.state / "candidates/2026-12-17.txt").write_text(
        "".join(
            f"h\tweb:claude-articles https://claude.com/a/{n} 'Introducing {n}' 'summary={long}'\n"
            for n in range(4)
        )
    )
    e.run(date="2026-12-17")
    [env] = e.envelopes()
    bullets = env["body"].splitlines()
    assert len(bullets) == 4 and all(len(b) <= 152 for b in bullets)  # "• " plus 150
    assert bullets[0].endswith("…")
    assert len(env["links"]) == 3
    assert env["headline"].startswith("4 new launches: Introducing 0; Introducing 1")


def test_a_link_text_is_cut_by_its_escaped_length(tmp_path):
    # notify-relay counts the 100-character limit of a link's text after HTML escaping.
    e = Env(tmp_path)
    old = e.state / "candidates/2026-12-15.txt"
    old.parent.mkdir(parents=True)
    old.write_text("x\tweb:openai-news https://openai.com/index/seed 'Meet Seed'\n")
    e.run(date="2026-12-16")
    title = "Introducing " + "R&D " * 24
    (e.state / "candidates/2026-12-17.txt").write_text(
        f"h\tweb:claude-articles https://claude.com/a/1 '{title}'\n"
    )
    e.run(date="2026-12-17")
    [env] = e.envelopes()
    text = env["links"][0]["text"]
    assert len(text.replace("&", "&amp;")) <= 100 and text.endswith("…")
