"""The same-day launch message (scripts/scout/scout_launch.py, run by scout-fetch.sh).

What this file pins: a run whose new candidates hold a launch (OpenAI Product or
Release, an OpenAI, Anthropic or Google "Introducing" / "Meet" title, or a lab's
agent repository trending on GitHub) sends one info envelope to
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
        "2 new from the labs: Meet Skydive; Introducing a model router for Claude Enterprise"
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
    assert env["headline"] == "new from the labs: GPT-Live-1.2 is rolling out"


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
    assert env["headline"] == "new from the labs: Meet Next"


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
    assert env["headline"].startswith("2 new from the labs: Meet Skydive")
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
    assert env["headline"].startswith(
        "4 new from the labs: Introducing 0; Introducing 1"
    )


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


# The owner learned of NVIDIA's open computer agent NOCA from social media, not
# from the scout: a lab's agent repository on GitHub's trending page, and a Google
# lab launch, reach the owner the morning they are fetched, like an OpenAI or
# Anthropic launch. Lines as scout_echo.py prints them from the real feeds
# (GitHubTrendingRSS daily, Google DeepMind and Google AI blogs, read 2026-12-29);
# NOCA's summary is its repository description on GitHub.
NOCA = (
    "harness\tgh:trending https://github.com/NVIDIA/NOCA NVIDIA/NOCA "
    "'summary=NVIDIA Open Computer Agent (NOCA): a computer-use agent and CLI for "
    "desktop, browser, and terminal workflows on isolated target machines.'\n"
)
NOT_SENT = (
    # a lab repository whose words are not about agent work
    "harness\tgh:trending https://github.com/NVIDIA/warp NVIDIA/warp 'summary=A Python "
    "framework for GPU-accelerated simulation, robotics, and machine learning. "
    "https://nvidia.github.io/warp/stable/ NVIDIA Warp Documentation | Changelog Warp is a "
    "Python framework for GPU-accel\u2026'\n"
    "harness\tgh:trending https://github.com/google/or-tools google/or-tools "
    "'summary=Google'\"'\"'s Operations Research tools: https://developers.google.com/optimization/ "
    "OR-Tools - Google Optimization Tools Google'\"'\"'s software suite for combinatorial "
    "optimization. Table of Contents About OR\u2026'\n"
    # an agent repository of no lab: the Monday brief judges it, no same-morning message
    "harness\tgh:trending https://github.com/Panniantong/Agent-Reach Panniantong/Agent-Reach "
    "'summary=Give your AI agent eyes to see the entire internet. Read & search Twitter, "
    "Reddit, YouTube, GitHub, Bilibili, XiaoHongShu \u2014 one CLI, zero API fees.'\n"
    # a Google lab post that is not a launch
    "harness\tweb:google-deepmind https://deepmind.google/blog/dedicated-cryptanalysis-"
    "safeguards-for-gemini/ 'Dedicated cryptanalysis safeguards for Gemini'\n"
)
GOOGLE_LAUNCHES = (
    "harness\tweb:google-deepmind https://deepmind.google/blog/introducing-gemini-helium/ "
    "'Introducing Gemini Helium'\n"
    "harness\tweb:google-ai https://blog.google/innovation-and-ai/technology/health/"
    "embeddinggemma-biomed/ 'Introducing EmbeddingGemma for Biomedicine' "
    "'summary=EmbeddingGemma for Biomedicine' 'category=Google DeepMind'\n"
)


def sent_for(tmp_path, lines: str) -> list[dict]:
    """The envelopes a run sends for one day of candidate `lines`, after a first run."""
    e = Env(tmp_path)
    old = e.state / "candidates/2026-12-15.txt"
    old.parent.mkdir(parents=True)
    old.write_text("x\tweb:openai-news https://openai.com/index/seed 'Meet Seed'\n")
    e.run(date="2026-12-16")  # the first run records the files before it as sent
    (e.state / "candidates/2026-12-17.txt").write_text(lines)
    assert e.run(date="2026-12-17").returncode == 0
    return e.envelopes()


def test_a_labs_agent_repository_trending_on_github_is_sent_the_same_morning(tmp_path):
    [env] = sent_for(tmp_path, NOT_SENT + NOCA)
    assert env["headline"] == "new from the labs: NVIDIA/NOCA"
    [line] = env["body"].splitlines()  # its cut is the long-summary test's
    assert line.startswith(
        "\u2022 NVIDIA/NOCA, trending on GitHub: NVIDIA Open Computer Agent (NOCA): a "
        "computer-use agent"
    )
    assert [x["url"] for x in env["links"]] == ["https://github.com/NVIDIA/NOCA"]


def test_other_trending_repositories_and_google_posts_that_are_no_launch_send_nothing(
    tmp_path,
):
    assert sent_for(tmp_path, NOT_SENT) == []


def test_a_google_lab_title_starting_introducing_is_a_launch(tmp_path):
    [env] = sent_for(tmp_path, GOOGLE_LAUNCHES)
    assert env["headline"] == (
        "2 new from the labs: Introducing Gemini Helium; "
        "Introducing EmbeddingGemma for Biomedicine"
    )
