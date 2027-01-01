"""The mail-gate gateway plugin and its ensure script (docs/runbook.md, "Mail gate").

Intent: the owner's choices (LIS-703, Dec 29): a mail to the owner's own address or a
merchant's support desk on the trusted list needs no Send tap; any other address needs
one Send tap on Kit's ask, which names every such address, and that one tap covers the
whole job's mail to them for an hour in the chat where Kit asked. A reply-all that
takes its addresses from the thread is refused; the check covers every agent.

The plugin is loaded in node against a stand-in plugin API that keeps its two
hooks; each step plays one hook event. An answered ask_user result is built the
way OpenClaw 2026.12.14's ask_user builds it (`answeredResult`): the text
`<header>: <labels>` and details `{status: "answered", answers: {answers:
{<question id>: [labels]}}}`, the shape `question.resolve` takes. The ask is the
needs-you skill's reply ask as `needs_you.py reply` writes it.
"""

from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import tempfile
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
PLUGIN = REPO / "compose/openclaw-gateway/plugins/mail-gate"
ENSURE = REPO / "scripts/ensure-mail-gate.sh"
PATCH = json.loads((REPO / "compose/openclaw-gateway/platform.patch.json").read_text())
NODE = shutil.which("node")
needs_node = pytest.mark.skipif(NODE is None, reason="node is not installed")

# Plays steps against the plugin: [hook, event, ctx, nowMs]; prints each result.
RUNNER = r"""
const [plugin, steps] = process.argv.slice(1);
const hooks = {};
const realNow = Date.now;
(await import(plugin)).default.register({
  on: (name, fn) => { hooks[name] = fn; },
  logger: { info() {}, warn() {} },
});
const out = [];
for (const [hook, event, ctx, now] of JSON.parse(steps)) {
  Date.now = now === null ? realNow : () => now;
  out.push((await hooks[hook](event, ctx)) ?? null);
}
process.stdout.write(JSON.stringify(out));
"""

KIT = {"agentId": "kit", "sessionKey": "agent:kit:main"}
T0 = 1_798_020_000_000
MINUTE = 60_000
ADDRESS = "ana@example.com"
QUESTION = (
    "Reply to Ana <ana@example.com> — Ana's lease? Proposed reply: Friday works. "
    "// See you then. (call reply-18f3a0b1c2d3e4f5)"
)
SEND = "google-workspace__send_gmail_message"


def ask(answer, question=QUESTION, qid="reply_18f3", tool="ask_user", **q):
    """One finished ask_user call; answer None is a question nobody answered."""
    params = {
        "questions": [
            {
                "id": qid,
                "header": "Mail reply",
                "question": question,
                "options": [{"label": "Send (Recommended)"}, {"label": "Skip"}],
                **q,
            }
        ]
    }
    if answer is None:
        details = {"status": "no_answer"}
        text = "The user did not answer.\n\n" + json.dumps(details)
    else:
        details = {"status": "answered", "answers": {"answers": {qid: [answer]}}}
        text = f"Mail reply: {answer}\n\n" + json.dumps(details)
    result = {"content": [{"type": "text", "text": text}], "details": details}
    return {"toolName": tool, "params": params, "result": result}


def send(to=f"Ana <{ADDRESS}>", tool=SEND, **params):
    return {
        "toolName": tool,
        "params": {
            "user_google_email": "owner@example.com",
            "to": to,
            "subject": "Re: Ana's lease",
            "body": "Friday works.\nSee you then.",
            "thread_id": "18f3a0b1c2d3e4a9",
            **params,
        },
    }


def after(event, ctx=KIT, now=T0):
    return ["after_tool_call", event, ctx, now]


def before(event, ctx=KIT, now=T0 + MINUTE):
    return ["before_tool_call", event, ctx, now]


# The trusted list the owner keeps in the state folder, one address per line: the
# owner's own address and a merchant's support desk, with a note after each.
LISTED = (
    "owner@example.com  # the owner's own address\n"
    "support@shop.example  # a merchant the owner ordered from\n"
)


def play(*steps, listed=LISTED):
    """Plays the steps; listed None leaves the list absent, so nothing is trusted."""
    with tempfile.TemporaryDirectory() as folder:
        listing = Path(folder) / "mail-gate-trusted.txt"
        if listed is not None:
            listing.write_text(listed)
        r = subprocess.run(
            [
                NODE,
                "--input-type=module",
                "-e",
                RUNNER,
                (PLUGIN / "index.js").as_uri(),
                json.dumps(steps),
            ],
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
            env={**os.environ, "MAIL_GATE_TRUSTED_RECIPIENTS": str(listing)},
        )
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


def refused(result):
    return (
        isinstance(result, dict)
        and result.get("block") is True
        and result["blockReason"].startswith("mail-gate refused this send")
    )


@needs_node
def test_a_send_with_no_send_answer_is_refused_and_says_how_to_ask():
    (got,) = play(before(send()))
    assert refused(got)
    assert "Nothing was sent" in got["blockReason"]
    assert "ask_user" in got["blockReason"]


@needs_node
def test_one_send_tap_covers_the_retries_and_follow_ups_to_the_named_address():
    # LIS-703 part 2: one yes covers the whole job, retries and follow-ups included.
    got = play(
        after(ask("Send (Recommended)")),
        before(send()),
        before(send()),
        before(send(to=f"Ana <{ADDRESS}>", subject="Re: Re: Ana's lease")),
        before(send(to="boss@example.com")),
    )
    assert got[1:4] == [None, None, None]
    assert refused(got[4])


@pytest.mark.parametrize(
    "to",
    ["owner@example.com", "Owner <OWNER@example.com>", "support@shop.example"],
    ids=["owner", "owner-as-named", "merchant-support-desk"],
)
@needs_node
def test_mail_to_a_trusted_address_needs_no_send_answer(to):
    # LIS-703 part 1: no Send ask for the owner's own address or a merchant's support desk.
    assert play(before(send(to=to)))[0] is None


@needs_node
def test_a_trusted_address_alongside_an_untrusted_one_still_needs_its_send_answer():
    got = play(
        before(send(to="owner@example.com", cc=ADDRESS)),
        after(ask("Send")),
        before(send(to="owner@example.com", cc=ADDRESS)),
    )
    assert refused(got[0])
    assert got[2] is None


@pytest.mark.parametrize(
    "to", ["owner@example.org", "boss@example.com"], ids=["lookalike", "stranger"]
)
@needs_node
def test_an_address_off_the_trusted_list_still_asks(to):
    assert refused(play(before(send(to=to)))[0])


@needs_node
def test_without_a_trusted_list_every_mail_still_asks():
    assert refused(play(before(send(to="owner@example.com")), listed=None)[0])


@pytest.mark.parametrize(
    "line",
    ["# owner@example.com", "owner@example.com,", "Owner <owner@example.com"],
    ids=["commented-out", "trailing-comma-word", "unclosed-angle"],
)
@needs_node
def test_a_list_line_that_is_not_a_whole_address_trusts_nothing(line):
    assert refused(play(before(send(to="owner@example.com")), listed=line)[0])


# The connector takes an attachment as a path, a url or base64 content (docs/google-mcp-setup.md).
ATTACHED = [
    {"attachment_path": "/home/node/.openclaw/media/lease.pdf"},
    {"attachments": [{"filename": "lease.pdf", "mime_type": "application/pdf"}]},
    {"attachments": ["lease.pdf"]},
    {"attachments": [{"url": "https://files.example/lease.pdf"}]},
    {
        "attachments": [
            {"path": "/home/node/.openclaw/media/lease.pdf", "content": "JVBERi0x"}
        ]
    },
]
ATTACHED_IDS = ["path-field", "object-list", "name-list", "url", "path-with-bytes"]


@pytest.mark.parametrize("attachment", ATTACHED, ids=ATTACHED_IDS)
@needs_node
def test_a_mail_with_an_attachment_asks_even_to_a_trusted_address(attachment):
    # LIS-697: the trusted skip covers the recipients the owner named, never an attachment.
    got = play(before(send(to="owner@example.com", **attachment)))
    assert refused(got[0])
    assert "each attachment" in got[0]["blockReason"]


@pytest.mark.parametrize("attachment", ATTACHED, ids=ATTACHED_IDS)
@needs_node
def test_a_send_ask_that_names_the_attachment_lets_the_mail_through(attachment):
    question = "Send lease.pdf to owner@example.com? (call reply-18f3a0b1c2d3e4f5)"
    got = play(
        after(ask("Send", question=question)),
        before(send(to="owner@example.com", **attachment)),
    )
    assert got[1] is None


@needs_node
def test_an_inline_attachment_with_no_name_always_asks():
    question = "Send lease.pdf to owner@example.com? (call reply-18f3a0b1c2d3e4f5)"
    got = play(
        after(ask("Send", question=question)),
        before(send(to="owner@example.com", attachments=[{"content": "JVBERi0x"}])),
    )
    assert refused(got[1])


@needs_node
def test_an_empty_attachment_list_is_no_attachment():
    assert play(before(send(to="owner@example.com", attachments=[])))[0] is None


@needs_node
def test_an_attachment_the_send_ask_does_not_name_is_refused():
    question = "Send the lease note to ana@example.com? (call reply-18f3a0b1c2d3e4f5)"
    got = play(
        after(ask("Send", question=question)),
        before(send(to=ADDRESS, attachment_path="/home/node/.openclaw/media/tax.pdf")),
    )
    assert refused(got[1])


@needs_node
def test_the_trusted_path_keeps_every_other_send_check():
    got = play(
        before(send(to="owner@example.com", reply_all=True)),
        before(send(to="owner@example.com", cc="owner@example.com; x@@example.com")),
        before(send(to="owner@example.com"), ctx={"agentId": "kit"}),
    )
    assert all(refused(result) for result in got)
    assert "reply_all" in got[0]["blockReason"]


@needs_node
def test_a_typed_send_answer_counts_and_the_address_is_matched_without_case():
    got = play(after(ask("send")), before(send(to="ANA@Example.com")))
    assert got[1] is None


@pytest.mark.parametrize(
    "answer", ["Skip", "Send it to everyone", "Send nothing", None]
)
@needs_node
def test_any_answer_but_send_lets_nothing_through(answer):
    assert refused(play(after(ask(answer)), before(send()))[1])


@pytest.mark.parametrize(
    "extra",
    [
        {"cc": "boss@example.com"},
        {"bcc": "Boss <boss@example.com>"},
        {"to": f"Ana <{ADDRESS}>, boss@example.com"},
    ],
    ids=["cc", "bcc", "second-to"],
)
@needs_node
def test_an_address_the_ask_did_not_name_is_refused(extra):
    assert refused(play(after(ask("Send")), before(send(**extra)))[1])


@needs_node
def test_every_address_the_ask_names_may_be_used_together():
    question = "Send the lease note to ana@example.com, cc boss@example.com? (call x)"
    got = play(
        after(ask("Send", question=question)),
        before(send(cc="boss@example.com")),
    )
    assert got[1] is None


@needs_node
def test_reply_all_is_refused_even_after_a_send_tap():
    got = play(after(ask("Send")), before(send(reply_all=True)))
    assert refused(got[1]) and "reply_all" in got[1]["blockReason"]


@pytest.mark.parametrize(
    "to",
    ["", "the sender", "ana@exämple.com", "ana@example.com; bob@@example.com"],
    ids=["empty", "no-address", "unreadable", "broken-second"],
)
@needs_node
def test_a_recipient_the_gate_cannot_read_is_refused(to):
    assert refused(play(after(ask("Send")), before(send(to=to)))[1])


@needs_node
def test_a_send_tap_is_kept_for_one_hour():
    got = play(
        after(ask("Send")),
        before(send(), now=T0 + 59 * MINUTE),
        after(ask("Send")),
        before(send(), now=T0 + 61 * MINUTE),
    )
    assert got[1] is None
    assert refused(got[3])


@pytest.mark.parametrize(
    "ctx",
    [
        {"agentId": "kit", "sessionKey": "agent:kit:telegram:direct:424242"},
        {"agentId": "finance", "sessionKey": "agent:kit:main"},
        {"agentId": "kit"},
    ],
    ids=["other-chat", "other-agent", "no-session"],
)
@needs_node
def test_a_tap_covers_only_the_chat_and_agent_where_it_was_asked(ctx):
    assert refused(play(after(ask("Send")), before(send(), ctx=ctx))[1])


# LIS-473 part digest-card, the owner's pick mail_yes = telegram: a Send answer in
# the Decide turn is followed by this second prompt, asked in Kit's
# Telegram chat, and the gate keeps the answer for that session as it does in the app.
TELEGRAM = {"agentId": "kit", "sessionKey": "agent:kit:telegram:direct:424242"}
SECOND_PROMPT = (
    "Send this reply to ana@example.com?\nFriday works.\nSee you then.\n"
    "(call reply-18f3a0b1c2d3e4f5)"
)


@needs_node
def test_a_send_passes_in_kits_telegram_chat_after_the_second_prompts_send_answer():
    got = play(
        before(send(), ctx=TELEGRAM),
        after(ask("Send", question=SECOND_PROMPT, qid="send_mail"), ctx=TELEGRAM),
        before(send(), ctx=TELEGRAM),
        before(send(), ctx=TELEGRAM),
    )
    assert refused(got[0])
    assert got[2] is None
    assert got[3] is None


@needs_node
def test_a_telegram_send_answer_does_not_cover_the_app_session():
    got = play(
        after(ask("Send", question=SECOND_PROMPT, qid="send_mail"), ctx=TELEGRAM),
        before(send(), ctx=KIT),
    )
    assert refused(got[1])


# A bug fixed here: Kit's prompt named the address in bold ("Send this reply to
# **<address>**?"), the owner answered Send, and the send to that address was
# refused, because * is also a legal address character and the gate read
# "**<address>" from the question. An ask_user question is Markdown that Telegram
# shows rendered (OpenClaw's ask-user docs), so the gate reads an address as the
# owner sees it. Each shape here shows the addresses the test sends to, and nothing
# else, in OpenClaw 2026.12.14's Telegram renderer (markdownToTelegramHtml).
def marked_prompt(named):
    return f"Send this reply to {named}?\nFriday works.\nSee you then.\n(call reply-18f3a0b1c2d3e4f5)"


@pytest.mark.parametrize(
    "named, recipients",
    [
        ("**ana@example.com**", {}),
        ("__ana@example.com__", {}),
        ("*ana@example.com*", {}),
        ("_ana@example.com_", {}),
        ("***ana@example.com***", {}),
        ("`ana@example.com`", {}),
        ("**`ana@example.com`**", {}),
        ("[ana@example.com](mailto:ana@example.com)", {}),
        ("[**ana@example.com**](mailto:ana@example.com)", {}),
        ("**Ana** <ana@example.com>", {}),
        ("'ana@example.com'", {}),
        ("**ana@example.com and bo@example.com**", {"cc": "bo@example.com"}),
        (r"ana\_lee@example.com", {"to": "ana_lee@example.com"}),
        (
            "ana_lee@example.com, cc bo_ray@example.com",
            {"to": "ana_lee@example.com", "cc": "bo_ray@example.com"},
        ),
    ],
    ids=[
        "bold",
        "bold-underscores",
        "italic",
        "italic-underscores",
        "bold-italic",
        "code",
        "bold-code",
        "link",
        "bold-link",
        "bold-name-angle-address",
        "single-quoted",
        "bold-phrase-of-two",
        "escaped-underscore",
        "underscores-inside-addresses",
    ],
)
@needs_node
def test_a_send_answer_to_a_question_naming_the_address_in_markdown_lets_it_through(
    named, recipients
):
    got = play(
        after(ask("Send", question=marked_prompt(named), qid="send"), ctx=TELEGRAM),
        before(send(**{"to": ADDRESS, **recipients}), ctx=TELEGRAM),
    )
    assert got[1] is None


# A question names an address only where the gate's reading is the text OpenClaw's
# renderer shows: a link shows its text and a reference definition nothing, so an
# address only there is not named, and a question with HTML, a control or invisible
# character ("an\x08a@" or "an\u200ba@example.com" shows ana@example.com), or a mark
# that may stay in an address ("*Ana,\nat a*b@example.com" shows "at ab@example.com")
# names none.
@pytest.mark.parametrize(
    "named, to",
    [
        ("**ana@example.com**", "bo@example.com"),
        ("**ana@example.com**", "**ana@example.com"),
        ("[Ana](mailto:ana@example.com)", ADDRESS),
        ("[Ana][1]", ADDRESS),
        ('<a href="mailto:ana@example.com">Ana</a>', ADDRESS),
        ("[bo@example.com](mailto:ana@example.com)", ADDRESS),
        ("an\x08a@example.com", "a@example.com"),
        ("an\u200ba@example.com", "a@example.com"),
        ("*Ana,\nat a*b@example.com", "a*b@example.com"),
    ],
    ids=[
        "other-address",
        "mark-copied-into-to",
        "link-target-only",
        "reference-link-only",
        "html-link-only",
        "link-text-names-another",
        "control-character-inside-an-address",
        "zero-width-space-inside-an-address",
        "mark-left-in-an-address",
    ],
)
@needs_node
def test_a_send_answer_covers_no_address_the_owner_did_not_see_in_the_question(
    named, to
):
    question = marked_prompt(named) + "\n\n[1]: mailto:ana@example.com"
    got = play(
        after(ask("Send", question=question, qid="send"), ctx=TELEGRAM),
        before(send(to=to), ctx=TELEGRAM),
    )
    assert refused(got[1])


# The attachment a Send answer covers is named in the same rendered text.
@pytest.mark.parametrize(
    "question, passes",
    [
        (r"Send lease\_2027.pdf to owner@example.com?", True),
        (
            "Send [the lease](/home/node/.openclaw/media/lease_2027.pdf) to owner@example.com?",
            False,
        ),
    ],
    ids=["escaped-name", "name-only-in-a-link-target"],
)
@needs_node
def test_a_send_answer_reads_the_attachment_name_as_the_owner_sees_it(question, passes):
    got = play(
        after(ask("Send", question=question, qid="send")),
        before(
            send(
                to="owner@example.com",
                attachment_path="/home/node/.openclaw/media/lease_2027.pdf",
            )
        ),
    )
    assert (got[1] is None) is passes


# OpenClaw splits a Telegram message at 4,000 characters (its chunk limit), so a
# longer Send question names no address.
@pytest.mark.parametrize(
    "length, passes", [(4000, True), (4001, False)], ids=["one-message", "split"]
)
@needs_node
def test_a_send_question_longer_than_a_telegram_message_names_no_address(
    length, passes
):
    draft = "\n".join(["Thanks for looking into the refund."] * 120)
    question = f"Send this reply to {ADDRESS}?\n{draft}"[:length]
    got = play(
        after(ask("Send", question=question, qid="send"), ctx=TELEGRAM),
        before(send(to=ADDRESS), ctx=TELEGRAM),
    )
    assert (got[1] is None) is passes


@needs_node
def test_another_agents_send_is_held_too():
    finance = {"agentId": "finance", "sessionKey": "agent:finance:main"}
    got = play(before(send(), ctx=finance))
    assert refused(got[0])


@pytest.mark.parametrize(
    "tool",
    [
        "mcp__google-workspace__send_gmail_message",
        "workspace-two__send_gmail_message",
        "send_gmail_message",
    ],
)
@needs_node
def test_a_send_through_any_connector_name_is_held(tool):
    assert refused(play(before(send(tool=tool)))[0])


@needs_node
def test_an_ask_user_tool_from_an_mcp_server_is_no_answer():
    got = play(after(ask("Send", tool="mailbox__ask_user")), before(send()))
    assert refused(got[1])


@needs_node
def test_a_multiple_choice_question_is_no_send_tap():
    got = play(after(ask("Send", multiSelect=True)), before(send()))
    assert refused(got[1])


@pytest.mark.parametrize(
    "event",
    [
        {
            "toolName": "google-workspace__search_gmail_messages",
            "params": {"query": "x"},
        },
        {"toolName": "google-workspace__draft_gmail_message", "params": {"to": "x"}},
        {"toolName": "exec", "params": {"command": "ls"}},
        {"toolName": None},
        None,
    ],
    ids=["gmail-read", "draft", "exec", "no-name", "no-event"],
)
@needs_node
def test_every_other_tool_call_passes_untouched(event):
    assert play(["before_tool_call", event, KIT, T0]) == [None]


@needs_node
def test_a_broken_ask_result_is_ignored_and_never_throws():
    answered = ask("Send")["result"]
    no_questions = {
        "toolName": "ask_user",
        "params": {"questions": "x"},
        "result": answered,
    }
    no_answers = {
        **ask("Send"),
        "result": {"details": {"status": "answered", "answers": None}},
    }
    got = play(
        after(no_questions),
        after(no_answers),
        after({"toolName": "ask_user"}),
        before(send()),
    )
    assert got[:3] == [None, None, None] and refused(got[3])


# --- the platform patch and the ensure script ------------------------------------


def test_the_platform_patch_allows_and_enables_the_gate():
    assert "mail-gate" in PATCH["plugins"]["allow"]
    assert PATCH["plugins"]["entries"]["mail-gate"] == {"enabled": True}
    manifest = json.loads((PLUGIN / "openclaw.plugin.json").read_text())
    package = json.loads((PLUGIN / "package.json").read_text())
    assert manifest["id"] == "mail-gate"
    assert manifest["activation"] == {"onStartup": True}
    assert package["openclaw"]["extensions"] == ["./index.js"]


FILES = ("index.js", "gate.js", "openclaw.plugin.json", "package.json")
ENABLED = {
    "plugins": {"allow": ["mail-gate"], "entries": {"mail-gate": {"enabled": True}}}
}


def _ensure(tmp_path, *args, live_config=None, listing=None, gateway="gw1"):
    bindir = tmp_path / "bin"
    bindir.mkdir(exist_ok=True)
    docker = bindir / "docker"
    docker.write_text(
        '#!/bin/sh\necho "$*" >> "$DOCKER_LOG"\n'
        'case "$1" in\n'
        '  ps) [ -n "$GATEWAY" ] && echo "$GATEWAY" ;;\n'
        '  exec) case "$*" in *"plugins list --json"*) cat "$LISTING" ;; esac ;;\n'
        "esac\nexit 0\n"
    )
    docker.chmod(0o755)
    config = tmp_path / "config"
    (config / "extensions").mkdir(parents=True, exist_ok=True)
    if live_config is not None:
        (config / "openclaw.json").write_text(json.dumps(live_config))
    (tmp_path / "listing.json").write_text(
        listing if isinstance(listing, str) else json.dumps(listing or {})
    )
    log = tmp_path / "docker.log"
    log.write_text("")
    r = subprocess.run(
        ["bash", str(ENSURE), *args],
        env={
            **os.environ,
            "PATH": f"{bindir}:{os.environ['PATH']}",
            "OPENCLAW_CONFIG_DIR": str(config),
            "DOCKER_LOG": str(log),
            "LISTING": str(tmp_path / "listing.json"),
            "GATEWAY": gateway,
            "LIFEKIT_INSTALLED_DIR": str(tmp_path / "installed"),
        },
        capture_output=True,
        text=True,
        check=False,
    )
    return r, config / "extensions/mail-gate", log.read_text()


def test_ensure_installs_the_plugin_readable_and_not_writable_by_others(tmp_path):
    r, dest, _ = _ensure(tmp_path, live_config={})
    assert r.returncode == 0, r.stderr
    for f in FILES:
        assert (dest / f).read_bytes() == (PLUGIN / f).read_bytes()
        assert stat.S_IMODE((dest / f).stat().st_mode) == 0o644
    assert stat.S_IMODE(dest.stat().st_mode) == 0o755
    assert "not enabled in the live config yet" in r.stdout


def test_ensure_reloads_an_enabled_plugin_only_when_it_changed(tmp_path):
    r, _, docker = _ensure(tmp_path, live_config=ENABLED)
    assert r.returncode == 0, r.stderr
    assert "exec gw1 openclaw plugins reload mail-gate" in docker
    r, _, docker = _ensure(tmp_path, live_config=ENABLED)
    assert "unchanged" in r.stdout and "reload" not in docker


# The rows as the 2026.12.14 gateway's `openclaw plugins list --json` prints them.
def _row(**kw):
    return {
        "id": "mail-gate",
        "enabled": True,
        "status": "loaded",
        "origin": "global",
        "error": None,
        **kw,
    }


def test_check_passes_when_the_gateway_runs_the_gate(tmp_path):
    r, _, docker = _ensure(tmp_path, "--check", listing={"plugins": [_row()]})
    assert r.returncode == 0, r.stderr
    assert "exec gw1 openclaw plugins list --json" in docker
    assert "enabled and loaded" in r.stdout


@pytest.mark.parametrize(
    "listing",
    [
        {"plugins": []},
        {"plugins": [_row(enabled=False)]},
        {"plugins": [_row(status="error", error="SyntaxError: Unexpected token")]},
        "not json",
    ],
    ids=["missing", "disabled", "failed-to-load", "unreadable"],
)
def test_check_fails_when_the_gate_is_not_running(tmp_path, listing):
    r, _, _ = _ensure(tmp_path, "--check", listing=listing)
    assert r.returncode != 0
    assert "mail gate:" in r.stderr


def test_check_reads_a_listing_as_large_as_the_live_gateway_prints(tmp_path):
    # The deploy box's gateway, OpenClaw 2026.12.14, lists 88 plugins in about
    # 150 KB, more than Linux lets one environment variable or argument hold.
    listing = (
        REPO / "scripts/tests/fixtures/openclaw-plugins-list-2026.12.14.json"
    ).read_text()
    assert len(listing.encode()) > 128 * 1024
    r, _, _ = _ensure(tmp_path, "--check", listing=listing)
    assert r.returncode == 0, r.stderr
    assert "enabled and loaded" in r.stdout


def test_check_fails_when_no_gateway_runs(tmp_path):
    r, _, _ = _ensure(tmp_path, "--check", gateway="")
    assert r.returncode != 0 and "not checked" in r.stderr


def test_a_change_to_the_installer_alone_runs_the_openclaw_deploy():
    paths = REPO / "scripts/lib/openclaw-paths.sh"
    r = subprocess.run(
        [
            "bash",
            "-c",
            f"source {paths}; openclaw_path_matches scripts/ensure-mail-gate.sh",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert r.returncode == 0


# Calendar writes: the owner's choice that every manage_event waits for their Add tap.
EVENT_QUESTION = (
    "Add to your calendar: Dentist check-up, Mon 28 Dec 2026 10:30-11:30 "
    "Europe/Dublin? (call appt-18f3a0b1c2d3e4f5)"
)
EVENT = "google-workspace__manage_event"


def add_ask(answer, question=EVENT_QUESTION):
    got = ask(answer, question=question, qid="appt_18f3", header="Calendar")
    got["params"]["questions"][0]["options"] = [{"label": "Add"}, {"label": "Skip"}]
    return got


def event(tool=EVENT, **params):
    return {
        "toolName": tool,
        "params": {
            "user_google_email": "owner@example.com",
            "action": "create",
            "summary": "Dentist check-up",
            "start_time": "2026-12-28T10:30:00",
            "end_time": "2026-12-28T11:30:00",
            "timezone": "Europe/Dublin",
            "calendar_id": "primary",
            "send_updates": "none",
            **params,
        },
    }


def event_refused(result):
    return (
        isinstance(result, dict)
        and result.get("block") is True
        and result["blockReason"].startswith("mail-gate refused this calendar write")
    )


@needs_node
def test_a_calendar_write_with_no_add_answer_is_refused_and_says_how_to_ask():
    (got,) = play(before(event()))
    assert event_refused(got)
    assert "Nothing was written" in got["blockReason"]


@needs_node
def test_one_add_tap_lets_exactly_one_event_with_that_title_and_time_through():
    got = play(after(add_ask("Add")), before(event()), before(event()))
    assert got[1] is None
    assert event_refused(got[2])


@needs_node
def test_the_connector_name_with_or_without_the_server_prefix_is_held():
    for name in ("manage_event", "mcp__openclaw__manage_event", EVENT):
        assert event_refused(play(before(event(tool=name)))[0]), name


@pytest.mark.parametrize("answer", ["Skip", "Add it twice", "Send", None])
@needs_node
def test_any_answer_but_add_lets_no_event_through(answer):
    assert event_refused(play(after(add_ask(answer)), before(event()))[1])


@pytest.mark.parametrize(
    "extra",
    [
        {"summary": "Board dinner"},
        {"start_time": "2026-12-28T14:00:00"},
        {"start_time": "2026-12-29T10:30:00"},
        {"start_time": "2026-12-28T11:30:00"},
        {"recurrence": ["RRULE:FREQ=DAILY"]},
        {"timezone": "Pacific/Auckland"},
        {"timezone": ""},
        {"start_time": "2026-12-28T10:30:00+13:00"},
        {"start_time": "2026-12-28T10:30:00Z"},
        {"start_time": "2026-12-28"},
        {"summary": ""},
    ],
    ids=[
        "other-title",
        "other-time",
        "other-day",
        "end-time",
        "recurrence",
        "other-zone",
        "no-zone",
        "offset",
        "utc",
        "no-clock-time",
        "no-title",
    ],
)
@needs_node
def test_an_event_the_ask_did_not_name_is_refused(extra):
    assert event_refused(play(after(add_ask("Add")), before(event(**extra)))[1])


@pytest.mark.parametrize(
    "extra",
    [
        {"action": "update", "event_id": "abc123"},
        {"action": "delete", "event_id": "abc123"},
        {"action": "rsvp", "event_id": "abc123", "response": "accepted"},
        {"action": ""},
        {"attendees": ["ana@example.com"]},
        {"attendees": "ana@example.com"},
    ],
    ids=["update", "delete", "rsvp", "no-action", "attendee-list", "attendee-text"],
)
@needs_node
def test_only_a_create_without_attendees_can_pass_even_after_an_add_tap(extra):
    assert event_refused(play(after(add_ask("Add")), before(event(**extra)))[1])


@needs_node
def test_an_add_answer_does_not_cover_a_send_and_a_send_answer_does_not_cover_an_event():
    # One question names the address, the title and the start, so only the label differs.
    both = (
        "Ana <ana@example.com>: Dentist check-up, Mon 28 Dec 2026 10:30-11:30 "
        "Europe/Dublin?"
    )
    add = add_ask("Add", question=both)
    send_ask = ask("Send", question=both)
    assert refused(play(after(add), before(send()))[1])
    assert event_refused(play(after(send_ask), before(event()))[1])
    assert play(after(add), before(event()))[1] is None
    assert play(after(send_ask), before(send()))[1] is None


@needs_node
def test_an_add_answer_in_another_session_or_over_an_hour_old_does_not_count():
    other = {"agentId": "kit", "sessionKey": "agent:kit:cron-1"}
    assert event_refused(play(after(add_ask("Add")), before(event(), ctx=other))[1])
    stale = before(event(), now=T0 + 61 * MINUTE)
    assert event_refused(play(after(add_ask("Add")), stale)[1])


# The Decide question: the owner's choice that a mail or an event from a Decide
# tap waits for the second prompt, so one Send or Add tap on the Decide question
# (ask_user id "decision") passes nothing, and that question names no address and
# no ledger id. DECIDE is the shape Kit asked on its first real Decide tap, with
# stand-in names: the entry's ask with both addresses, then (call <id>) and the mail.
DECIDE = (
    "Send the lease follow-up from owner@example.com to ana@example.com? "
    "(call lease-followup-v2)\n\n**Subject:** Lease renewal\n\nDear Ana,\n\n"
    "Could you confirm the new lease start date?\n\nKind regards"
)
CLEAN_DECIDE = (
    "Reply to Ana: Ana's lease?\nFriday works.\nSee you then.\n"
    "Checked the thread: Ana asked for a day."
)


def decide_ask(answer, question=DECIDE, **q):
    return ask(answer, question=question, qid="decision", header="Lease mail", **q)


def ask_refused(result):
    return (
        isinstance(result, dict)
        and result.get("block") is True
        and result["blockReason"].startswith("mail-gate refused this Decide question")
    )


@pytest.mark.parametrize(
    "question, q, why",
    [
        (DECIDE, {}, "a mail address"),
        (
            "Send the lease follow-up to Ana? (call lease-followup-v2)",
            {},
            "a ledger id",
        ),
        (
            "Reply to Ana: Ana's lease? Friday works. (reply-18f3a0b1c2d3e4f5)",
            {},
            "a ledger id",
        ),
        (
            "Reply to Ana: Ana's lease? Checked: ref msg=18f3a0b1c2d3e4f5",
            {},
            "a ledger id",
        ),
        (
            CLEAN_DECIDE,
            {"options": [{"label": "Send to ana@example.com"}, {"label": "Skip"}]},
            "a mail address",
        ),
    ],
    ids=["first-tap-shape", "call-id", "reply-id", "ref-id", "address-in-option"],
)
@needs_node
def test_a_decide_question_naming_an_address_or_a_ledger_id_is_refused_before_it_is_asked(
    question, q, why
):
    (got,) = play(before(decide_ask(None, question=question, **q), ctx=TELEGRAM))
    assert ask_refused(got)
    assert f"it names {why}" in got["blockReason"]
    assert "Nothing was asked" in got["blockReason"]


@pytest.mark.parametrize(
    "event",
    [
        decide_ask(None, question=CLEAN_DECIDE),
        ask(None, question=SECOND_PROMPT, qid="send"),
        ask(None),
    ],
    ids=["clean-decide", "second-prompt", "app-ask"],
)
@needs_node
def test_a_decide_question_without_them_and_every_other_ask_are_asked(event):
    assert play(before(event, ctx=TELEGRAM)) == [None]


@needs_node
def test_a_send_on_the_decide_question_passes_no_mail_until_the_second_prompts_send():
    got = play(
        after(decide_ask("Send (Recommended)"), ctx=TELEGRAM),
        before(send(), ctx=TELEGRAM),
        after(ask("Send", question=SECOND_PROMPT, qid="send"), ctx=TELEGRAM),
        before(send(), ctx=TELEGRAM),
        before(send(), ctx=TELEGRAM),
    )
    assert refused(got[1])
    assert got[3] is None
    assert got[4] is None


@needs_node
def test_an_add_on_the_decide_question_passes_no_event():
    decide = decide_ask("Add", question=EVENT_QUESTION)
    decide["params"]["questions"][0]["options"] = [{"label": "Add"}, {"label": "Skip"}]
    assert event_refused(play(after(decide), before(event()))[1])
