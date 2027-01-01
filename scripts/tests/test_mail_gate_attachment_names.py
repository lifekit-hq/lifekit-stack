"""The mail gate's refusal names each attachment as the Send question must.

Intent: Kit emails a photo sent in chat as a Gmail attachment after one Send tap,
with no exec. Kit's first send of two chat photos was refused, and its Send
question named only their readable filenames, as the refusal's "by its file
name" read; the gate also wanted each path's sha256 file name, so the owner's
Send tap let nothing through. The refusal now lists every name the question needs.
"""

from __future__ import annotations

import re

from test_mail_gate import ADDRESS, after, ask, before, needs_node, play, refused, send

# The shape of Kit's refused send: two chat photos by the copies the Claude CLI
# runtime hands Kit, each with a readable filename (not the real ones).
CLI_IMAGES = "/home/node/.openclaw/agents/kit/workspace/.openclaw-cli-images/"
TAG = "0ca63e87bed114b4b57042116d4568dbfe39a479588aba294a45fc67d4ca236f.jpg"
LABEL = "268b1006bd552ec995a159f40d46cb92b6f1272a4a6725d01b4b0b9b45df3814.jpg"
PHOTOS = [
    {"path": CLI_IMAGES + TAG, "filename": "tag.jpg", "mime_type": "image/jpeg"},
    {"path": CLI_IMAGES + LABEL, "filename": "label.jpg", "mime_type": "image/jpeg"},
]
LISTED_NAMES = re.compile(r"goes by each of these names: (.+?)\. A mail")


@needs_node
def test_one_send_tap_on_the_names_the_refusal_lists_lets_the_photos_through():
    first = play(before(send(attachments=PHOTOS)))[0]
    assert refused(first)
    listed = LISTED_NAMES.search(first["blockReason"])
    assert listed, first["blockReason"]
    names = listed.group(1).split(", ")
    assert sorted(names) == sorted([TAG, "tag.jpg", LABEL, "label.jpg"])
    question = f"Send {', '.join(names)} to {ADDRESS}? (call reply-18f3a0b1c2d3e4f5)"
    got = play(
        after(ask("Send", question=question)),
        before(send(attachments=PHOTOS)),
    )
    assert got[1] is None
