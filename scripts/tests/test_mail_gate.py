"""The mail-gate gateway plugin and its ensure script (docs/runbook.md, "Mail gate").

Intent: the owner's choices (LIS-703, Dec 29; LIS-473, the second prompt): a mail to
the owner's own address or a merchant's support desk on the trusted list needs no
approval; any other address, and any attachment, goes only after the owner taps Allow
once on OpenClaw's plugin approval, which the gate builds from the send's real to, cc
and bcc, and that one yes covers the whole job's mail to them for an hour in the chat
where it was given. A reply-all that takes its addresses from the thread is refused;
the check covers every agent.

The plugin is loaded in node against a stand-in plugin API that keeps its two
hooks; each step plays one hook event, and a step's fifth item is the owner's decision
on the approval that step returns (the host calls its onResolution). An answered
ask_user result is built the way OpenClaw 2026.12.14's ask_user builds it
(`answeredResult`), the shape the calendar's Add answer and the Decide check read.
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
for (const [hook, event, ctx, now, decision] of JSON.parse(steps)) {
  Date.now = now === null ? realNow : () => now;
  const got = (await hooks[hook](event, ctx)) ?? null;
  if (decision && got?.requireApproval) await got.requireApproval.onResolution(decision);
  out.push(got);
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


def before(event, ctx=KIT, now=T0 + MINUTE, decision=None):
    return ["before_tool_call", event, ctx, now, decision]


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
def asks(result):
    """The approval a send raised: the plugin's requireApproval, or None."""
    return result.get("requireApproval") if isinstance(result, dict) else None


TELEGRAM = {"agentId": "kit", "sessionKey": "agent:kit:telegram:direct:424242"}
SECOND_PROMPT = (
    "Send this reply to ana@example.com?\nFriday works.\nSee you then.\n"
    "(call reply-18f3a0b1c2d3e4f5)"
)
YES = "allow-once"


@needs_node
def test_a_send_off_the_trusted_list_asks_for_approval_naming_its_real_recipients():
    (got,) = play(
        before(
            send(
                to=f"Ana <{ADDRESS}>",
                cc="lee@example.com",
                bcc="boss@example.com; owner@example.com",
            )
        )
    )
    approval = asks(got)
    assert approval and "block" not in got
    assert approval["allowedDecisions"] == ["allow-once", "deny"]
    assert approval["timeoutMs"] == 600_000
    assert len(approval["title"]) <= 80 and len(approval["description"]) <= 512
    # The parsed addresses by field, never the model's own text around them.
    for field in (
        "to: ana@example.com",
        "cc: lee@example.com",
        "bcc: boss@example.com, owner@example.com",
    ):
        assert field in approval["description"]
    assert "Ana <" not in approval["description"]
    assert "for 1 hour" in approval["description"]
    scope = approval["scope"]
    assert scope["kind"] == "message-send" and scope["audience"] == "external"
    # The trusted owner address is not asked about; the three others are.
    assert scope["recipients"] == [
        "ana@example.com",
        "lee@example.com",
        "boss@example.com",
    ]
    assert scope["recipientCount"] == 4


@needs_node
def test_the_approval_is_built_from_the_call_not_from_any_ask_user_wording():
    # A Send answer to a question that names the address lets nothing through any more.
    got = play(
        after(ask("Send", question=f"Send this reply to {ADDRESS}?")), before(send())
    )
    assert asks(got[1])


@needs_node
def test_a_list_too_long_for_the_approval_is_refused_never_cut():
    # The host shows the owner 512 characters and five recipients: a sixth address
    # or a padded list must not fall outside what they read.
    many = ", ".join(f"person{i}@example.com" for i in range(60))
    (got,) = play(before(send(to=many)))
    assert refused(got) and "split it" in got["blockReason"]
    assert "requireApproval" not in got


LOGGED = r"""
const [plugin, params] = process.argv.slice(1);
const hooks = {}; const lines = [];
(await import(plugin)).default.register({ on: (n, f) => { hooks[n] = f; }, logger: { info: (m) => lines.push(m), warn: (m) => lines.push(m) } });
await hooks.before_tool_call({ toolName: "google-workspace__send_gmail_message", params: JSON.parse(params) }, { agentId: "kit", sessionKey: "agent:kit:main" });
process.stdout.write(JSON.stringify(lines));
"""


@needs_node
def test_a_send_refused_as_too_long_logs_no_approval_asked():
    # The probe and the runbook read "asked for approval" as the gate asking the owner.
    many = ", ".join(f"person{i}@example.com" for i in range(60))
    r = subprocess.run(
        [
            NODE,
            "--input-type=module",
            "-e",
            LOGGED,
            (PLUGIN / "index.js").as_uri(),
            json.dumps({"to": many}),
        ],
        capture_output=True,
        text=True,
        check=True,
        env={**os.environ, "MAIL_GATE_TRUSTED_RECIPIENTS": "/nonexistent"},
    )
    lines = json.loads(r.stdout)
    assert not any("asked for approval" in line for line in lines)
    assert any("does not fit the approval" in line for line in lines)


@needs_node
def test_a_padded_display_name_cannot_push_an_address_out_of_the_approval():
    (got,) = play(before(send(to=f"{'X' * 600} <{ADDRESS}>")))
    approval = asks(got)
    assert approval and ADDRESS in approval["description"]
    assert len(approval["description"]) <= 512


@needs_node
def test_six_recipients_all_appear_in_the_description_though_scope_shows_five():
    six = [f"p{i}@example.com" for i in range(6)]
    (got,) = play(before(send(to=", ".join(six))))
    approval = asks(got)
    assert all(a in approval["description"] for a in six)
    assert len(approval["scope"]["recipients"]) == 5


@needs_node
def test_an_allow_once_covers_the_retries_and_follow_ups_to_those_addresses_for_the_hour():
    # LIS-703 part 2: one yes covers the whole job, retries and follow-ups included.
    got = play(
        before(send(), decision=YES),
        before(send()),
        before(send(subject="Re: Re: Ana's lease")),
        before(send(to="boss@example.com")),
    )
    assert asks(got[0]) and got[1:3] == [None, None]
    assert asks(got[3])


@needs_node
@pytest.mark.parametrize("decision", ["deny", "timeout", "cancelled"])
def test_no_yes_keeps_nothing(decision):
    got = play(before(send(), decision=decision), before(send()))
    assert asks(got[1])


@needs_node
def test_an_allow_once_is_kept_for_one_hour():
    got = play(
        before(send(), now=T0, decision=YES),
        before(send(), now=T0 + 59 * MINUTE),
        before(send(), now=T0 + 61 * MINUTE),
    )
    assert got[1] is None
    assert asks(got[2])


@pytest.mark.parametrize(
    "ctx",
    [
        {"agentId": "kit", "sessionKey": "agent:kit:cron-1"},
        {"agentId": "finance", "sessionKey": "agent:kit:main"},
    ],
    ids=["other-session", "other-agent"],
)
@needs_node
def test_a_yes_covers_only_the_chat_and_agent_where_it_was_given(ctx):
    got = play(before(send(), decision=YES), before(send(), ctx=ctx))
    assert asks(got[1])


@needs_node
def test_a_telegram_yes_does_not_cover_the_app_session():
    got = play(before(send(), ctx=TELEGRAM, decision=YES), before(send(), ctx=KIT))
    assert asks(got[1])


@pytest.mark.parametrize(
    "to",
    ["owner@example.com", "Owner <OWNER@example.com>", "support@shop.example"],
    ids=["owner", "owner-as-named", "merchant-support-desk"],
)
@needs_node
def test_mail_to_a_trusted_address_needs_no_approval(to):
    # LIS-703 part 1: none for the owner's own address or a merchant's support desk.
    assert play(before(send(to=to)))[0] is None


@needs_node
def test_a_trusted_address_alongside_an_untrusted_one_still_asks():
    got = play(
        before(send(to="owner@example.com", cc=ADDRESS), decision=YES),
        before(send(to="owner@example.com", cc=ADDRESS)),
    )
    assert asks(got[0]) and got[1] is None


@pytest.mark.parametrize(
    "to", ["owner@example.org", "boss@example.com"], ids=["lookalike", "stranger"]
)
@needs_node
def test_an_address_off_the_trusted_list_still_asks(to):
    assert asks(play(before(send(to=to)))[0])


@needs_node
def test_without_a_trusted_list_every_mail_still_asks():
    assert asks(play(before(send(to="owner@example.com")), listed=None)[0])


@pytest.mark.parametrize(
    "line", ["owner@example.com@", "owner", "@example.com", "  # owner@example.com"]
)
@needs_node
def test_a_list_line_that_is_not_a_whole_address_trusts_nothing(line):
    assert asks(play(before(send(to="owner@example.com")), listed=line + "\n")[0])


@needs_node
def test_an_allow_once_covers_no_address_it_did_not_name():
    got = play(
        before(send(to=ADDRESS), decision=YES),
        before(send(to=f"{ADDRESS}, boss@example.com")),
    )
    assert asks(got[1])
    assert got[1]["requireApproval"]["scope"]["recipients"] == [
        ADDRESS,
        "boss@example.com",
    ]


@needs_node
def test_addresses_match_without_case():
    got = play(
        before(send(to=ADDRESS), decision=YES), before(send(to="ANA@Example.com"))
    )
    assert got[1] is None


@needs_node
def test_reply_all_is_refused_and_never_asked():
    got = play(before(send(reply_all=True), decision=YES))
    assert refused(got[0]) and "reply_all" in got[0]["blockReason"]


@pytest.mark.parametrize(
    "to",
    ["", "the sender", "ana@exämple.com", "ana@example.com; bob@@example.com"],
    ids=["empty", "no-address", "unreadable", "broken-second"],
)
@needs_node
def test_a_recipient_the_gate_cannot_read_is_refused_and_never_asked(to):
    assert refused(play(before(send(to=to)))[0])


@needs_node
def test_a_call_with_no_session_is_refused():
    assert refused(play(before(send(), ctx={"agentId": "kit"}))[0])


@needs_node
def test_another_agents_send_is_held_too():
    finance = {"agentId": "finance", "sessionKey": "agent:finance:main"}
    assert asks(play(before(send(), ctx=finance))[0])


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
    assert asks(play(before(send(tool=tool)))[0])


@needs_node
def test_a_block_from_the_gate_carries_no_approval():
    (got,) = play(before(send(reply_all=True)))
    assert "requireApproval" not in got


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
    no_questions = {
        "toolName": "ask_user",
        "params": {"questions": "x"},
        "result": ask("Add")["result"],
    }
    no_answers = {
        **ask("Add"),
        "result": {"details": {"status": "answered", "answers": None}},
    }
    got = play(after(no_questions), after(no_answers), after({"toolName": "ask_user"}))
    assert got == [None, None, None]


# The attachments a mail carries: a shape for each way the connector takes one
# (docs/google-mcp-setup.md).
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
def test_a_mail_with_an_attachment_asks_even_to_a_trusted_address_and_names_it(
    attachment,
):
    # LIS-697: the trusted skip covers the recipients the owner named, never an attachment.
    (got,) = play(before(send(to="owner@example.com", **attachment)))
    assert "lease.pdf" in asks(got)["description"]


@pytest.mark.parametrize("attachment", ATTACHED, ids=ATTACHED_IDS)
@needs_node
def test_a_yes_to_the_mail_with_the_attachment_covers_that_attachment_again(attachment):
    got = play(
        before(send(to="owner@example.com", **attachment), decision=YES),
        before(send(to="owner@example.com", **attachment)),
    )
    assert got[1] is None


@needs_node
def test_a_yes_to_a_mail_covers_no_attachment_it_did_not_carry():
    got = play(
        before(send(to=ADDRESS), decision=YES),
        before(send(to=ADDRESS, attachment_path="/home/node/.openclaw/media/tax.pdf")),
    )
    assert asks(got[1]) and "tax.pdf" in got[1]["requireApproval"]["description"]


@needs_node
def test_an_inline_attachment_with_no_name_always_asks():
    same = send(to="owner@example.com", attachments=[{"content": "JVBERi0x"}])
    got = play(before(same, decision=YES), before(same))
    assert "no name" in asks(got[0])["description"]
    assert asks(got[1])


@needs_node
def test_an_empty_attachment_list_is_no_attachment():
    assert play(before(send(to="owner@example.com", attachments=[])))[0] is None


@needs_node
def test_the_trusted_path_keeps_every_other_send_check():
    got = play(
        before(send(to="owner@example.com", reply_all=True)),
        before(send(to="owner@example.com", cc="owner@example.com; x@@example.com")),
        before(send(to="owner@example.com"), ctx={"agentId": "kit"}),
    )
    assert all(refused(result) for result in got)
    assert "reply_all" in got[0]["blockReason"]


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
def test_an_add_answer_does_not_cover_a_send_and_a_send_yes_does_not_cover_an_event():
    add = add_ask(
        "Add",
        question="Ana <ana@example.com>: Dentist check-up, Mon 28 Dec 2026 10:30-11:30 Europe/Dublin?",
    )
    assert asks(play(after(add), before(send()))[1])
    assert event_refused(play(before(send(), decision=YES), before(event()))[1])
    assert play(after(add), before(event()))[1] is None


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
def test_a_send_on_the_decide_question_passes_no_mail_until_the_approval_is_allowed():
    got = play(
        after(decide_ask("Send (Recommended)"), ctx=TELEGRAM),
        before(send(), ctx=TELEGRAM, decision=YES),
        before(send(), ctx=TELEGRAM),
    )
    assert asks(got[1])
    assert got[2] is None


@needs_node
def test_an_add_on_the_decide_question_passes_no_event():
    decide = decide_ask("Add", question=EVENT_QUESTION)
    decide["params"]["questions"][0]["options"] = [{"label": "Add"}, {"label": "Skip"}]
    assert event_refused(play(after(decide), before(event()))[1])
