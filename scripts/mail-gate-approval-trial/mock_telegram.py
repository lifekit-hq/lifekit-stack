#!/usr/bin/env python3
"""Stand-in for the Telegram Bot API on loopback: answers every method with ok and
appends each call (method and JSON body) to $TG_LOG, so the trial reads the
approval prompt the gateway sends to the owner's chat. The owner's messages and
button taps reach the gateway as the updates the trial appends, one JSON object a
line, to $TG_INBOX. No network."""

import json
import os
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

LOG = os.environ.get("TG_LOG", "/out/telegram.log")
INBOX = os.environ.get("TG_INBOX", "/out/tg-inbox.jsonl")
GIVEN = [0]


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_POST(self):
        self.reply()

    do_GET = do_POST

    def reply(self):
        n = int(self.headers.get("content-length") or 0)
        raw = self.rfile.read(n).decode() if n else ""
        method = self.path.rsplit("/", 1)[-1]
        try:
            body = json.loads(raw) if raw else {}
        except ValueError:
            body = {"raw": raw}
        with open(LOG, "a") as f:
            f.write(json.dumps({"method": method, "body": body}) + "\n")
        if method == "getMe":
            result = {
                "id": 1,
                "is_bot": True,
                "first_name": "trial",
                "username": "trial_bot",
            }
        elif method == "getUpdates":
            import time

            time.sleep(1)
            try:
                lines = open(INBOX).read().splitlines()
            except FileNotFoundError:
                lines = []
            result = [json.loads(row) for row in lines[GIVEN[0] :]]
            GIVEN[0] = len(lines)
        elif method in ("sendMessage", "editMessageText"):
            result = {
                "message_id": 100,
                "date": 0,
                "chat": {"id": int(body.get("chat_id", 1)), "type": "private"},
                "text": body.get("text", ""),
            }
        else:
            result = True
        out = json.dumps({"ok": True, "result": result}).encode()
        self.send_response(200)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)


ThreadingHTTPServer(("127.0.0.1", int(sys.argv[1])), H).serve_forever()
