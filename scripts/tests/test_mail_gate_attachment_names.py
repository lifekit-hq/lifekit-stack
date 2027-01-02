"""The mail gate's approval names each attachment a send carries.

Intent: Kit emails a photo sent in chat as a Gmail attachment after the owner's yes,
with no exec. The approval the owner reads is built from the call's own fields, so
it names every attachment as the call gives it (LIS-697), and a send whose photos
came from the Claude CLI's copies shows their readable filenames beside the sha256
names the copies go by.
"""

from __future__ import annotations

from test_mail_gate import ADDRESS, before, needs_node, play, send

CLI_IMAGES = "/home/node/.openclaw/agents/kit/workspace/.openclaw-cli-images/"
TAG = "0ca63e87bed114b4b57042116d4568dbfe39a479588aba294a45fc67d4ca236f.jpg"
LABEL = "268b1006bd552ec995a159f40d46cb92b6f1272a4a6725d01b4b0b9b45df3814.jpg"
PHOTOS = [
    {"path": CLI_IMAGES + TAG, "filename": "tag.jpg", "mime_type": "image/jpeg"},
    {"path": CLI_IMAGES + LABEL, "filename": "label.jpg", "mime_type": "image/jpeg"},
]


@needs_node
def test_the_approval_names_the_photos_and_one_yes_lets_the_same_photos_through_again():
    got = play(
        before(send(attachments=PHOTOS), decision="allow-once"),
        before(send(attachments=PHOTOS)),
    )
    description = got[0]["requireApproval"]["description"]
    for name in ("tag.jpg", "label.jpg", TAG, LABEL):
        assert name in description
    assert ADDRESS in description
    assert got[1] is None
