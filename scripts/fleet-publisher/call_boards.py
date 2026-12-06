#!/usr/bin/env python3
"""Give each open captain call that carries options its own Lavish board.

fleet-publisher.sh calls this once per home, after it has joined each open
decision to a board it already knows. stdin is JSONL, one `{"id", "ask"}` per
decision that has an ask with options and no board; for each, this writes
`<data dir>/<id>/.lavish/board.html` (the question, the options with the
recommended one preselected, a free-text box when the ask allows one, and a
button that queues `answer <id>: <choice>`, the note body the dashboard sends),
opens it with `lavish-axi`, and binds the new session to the decision through
the home's captain-hold CLI. The board lives under the decision's own data
directory, so the publisher's directory lookup finds it and `board_url` fills.

One board per decision, ever: a decision whose board.html exists is skipped,
so a board the captain ended is not reopened and a failed open does not retry
every minute. stdout is one `created <id> <session key>` line per board; every
problem goes to stderr and none is fatal, since a decision with no board is
what the publisher already handles.

usage: call_boards.py --data-dir DIR --lavish-axi PATH [--hold PATH --home DIR] [--max N]
"""

from __future__ import annotations

import argparse
import html
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

SLUG = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
CREDENTIAL = re.compile(
    r"sk-ant-|gh[pousr]_[A-Za-z0-9]{20}|github_pat_|xox[abprs]-|tskey-|AKIA[0-9A-Z]{16}"
    r"|BEGIN [A-Z ]*PRIVATE KEY|bot[0-9]{6,}:[A-Za-z0-9_-]{20,}|eyJ[A-Za-z0-9_-]{10,}\.eyJ"
)
SESSION_URL = re.compile(
    r'^\s*url:\s*"?(https?://[^\s"]+/session/([A-Za-z0-9._-]+))"?\s*$', re.M
)
SESSION_STATUS = re.compile(r"^\s*status:\s*(\S+)\s*$", re.M)
BOARD = Path(".lavish") / "board.html"
OPEN_TIMEOUT = 60
BIND_TIMEOUT = 10

PAGE = """<!DOCTYPE html>
<html lang="en" data-lavish-annotate="off">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
<style>
  :root {{ color-scheme: light dark; }}
  body {{ margin: 0; padding: 1.5rem 1rem; font: 16px/1.5 system-ui, sans-serif;
         background: Canvas; color: CanvasText; }}
  main {{ max-width: 40rem; margin: 0 auto; }}
  h1 {{ font-size: 1.3rem; margin: 0 0 .25rem; }}
  .id {{ opacity: .6; font: .85rem ui-monospace, monospace; margin: 0 0 1rem; }}
  label.opt {{ display: block; padding: .75rem 1rem; margin: .5rem 0; cursor: pointer;
              border: 1px solid color-mix(in srgb, CanvasText 25%, transparent); border-radius: .5rem; }}
  label.opt:has(input:checked) {{ border-color: currentColor; background: color-mix(in srgb, CanvasText 8%, transparent); }}
  .rec {{ font-size: .75rem; margin-left: .5rem; padding: .1rem .45rem; border-radius: 1rem;
         background: color-mix(in srgb, CanvasText 15%, transparent); }}
  textarea {{ width: 100%; box-sizing: border-box; min-height: 5rem; margin-top: .5rem; font: inherit; }}
  button {{ margin-top: 1rem; padding: .6rem 1.2rem; font: inherit; cursor: pointer; }}
  .note {{ opacity: .7; font-size: .9rem; margin-top: .75rem; }}
</style>
</head>
<body>
<main>
<h1>{question}</h1>
<p class="id">{id}</p>
{link}<form data-lavish-question="{id}" data-decision="{id}" onsubmit="event.preventDefault(); const f = event.currentTarget;
  const text = (f.elements.text ? f.elements.text.value.trim() : '');
  const picked = f.elements.choice.value;
  const label = text || (picked ? f.querySelector('input[name=choice]:checked').dataset.label : '');
  if (!label) return;
  window.lavish.queuePrompt('answer ' + f.dataset.decision + ': ' + label, {{ tag: 'choice', text: 'Answer: ' + label,
    element: f, data: {{ decision: f.dataset.decision, option: text ? null : picked, answer: label }} }});
  f.querySelector('.note').textContent = 'Queued. Press Send to Agent to deliver it.';">
{options}{free_text}<button type="submit">Queue this answer</button>
<p class="note"></p>
</form>
</main>
</body>
</html>
"""


def esc(text: object) -> str:
    return html.escape(str(text), quote=True)


def render(decision: str, ask: dict) -> str:
    options = "".join(
        '<label class="opt"><input type="radio" name="choice" value="{id}" data-label="{label}"{checked}> '
        "{label}{rec}</label>\n".format(
            id=esc(o["id"]),
            label=esc(o["label"]),
            checked=" checked" if o.get("recommended") else "",
            rec='<span class="rec">recommended</span>' if o.get("recommended") else "",
        )
        for o in ask["options"]
    )
    free_text = (
        '<label>Or in your own words<textarea name="text"></textarea></label>\n'
        if ask.get("free_text_allowed")
        else ""
    )
    link = ask.get("link")
    link_html = (
        f'<p><a href="{esc(link)}" rel="noopener" target="_blank">Context</a></p>\n'
        if isinstance(link, str) and re.fullmatch(r"https://[^\s\"'<>]+", link)
        else ""
    )
    return PAGE.format(
        title=esc(ask["question"]),
        question=esc(ask["question"]),
        id=esc(decision),
        link=link_html,
        options=options,
        free_text=free_text,
    )


def usable(ask: object) -> bool:
    """An ask the board can show: a question and at least one id'd, labelled option."""
    return (
        isinstance(ask, dict)
        and isinstance(ask.get("question"), str)
        and bool(ask["question"].strip())
        and isinstance(ask.get("options"), list)
        and 0 < len(ask["options"]) <= 6
        and all(
            isinstance(o, dict)
            and isinstance(o.get("id"), str)
            and bool(o["id"])
            and isinstance(o.get("label"), str)
            and bool(o["label"])
            for o in ask["options"]
        )
    )


def write_board(data_dir: Path, decision: str, ask: dict) -> Path | None:
    """Write the board under the decision's data directory (never through a
    symlink, never outside the data directory); None when it already exists."""
    base = data_dir / decision
    board = base / BOARD
    if base.is_symlink() or (base / ".lavish").is_symlink():
        raise OSError(f"{base} reaches through a symlink")
    if board.exists() or board.is_symlink():
        return None
    board.parent.mkdir(parents=True, exist_ok=True)
    real_data = data_dir.resolve()
    if real_data not in board.parent.resolve().parents:
        raise OSError(f"{board.parent} resolves outside {real_data}")
    body = render(decision, ask)
    if CREDENTIAL.search(body):
        raise OSError("the ask looks like it holds a credential")
    fd, tmp = tempfile.mkstemp(dir=board.parent, prefix=".board.")
    try:
        with os.fdopen(fd, "w") as f:
            f.write(body)
        os.chmod(tmp, 0o644)
        os.replace(tmp, board)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return board


def open_board(lavish: str, board: Path) -> str:
    """The new session's key, else raise why there is none."""
    env = {
        **os.environ,
        "PATH": os.path.dirname(lavish) + os.pathsep + os.environ.get("PATH", ""),
    }
    res = subprocess.run(
        [lavish, str(board)],
        cwd=board.parent,
        env=env,
        capture_output=True,
        text=True,
        timeout=OPEN_TIMEOUT,
        check=False,
    )
    url = SESSION_URL.search(res.stdout)
    status = SESSION_STATUS.search(res.stdout)
    if res.returncode != 0 or not url or (status and status.group(1) == "ended"):
        why = " ".join((res.stderr or res.stdout).split())[:200]
        raise RuntimeError(
            f"lavish-axi did not open the board (exit {res.returncode}): {why}"
        )
    return url.group(2)


def bind(hold: str, home: str, key: str, decision: str) -> None:
    res = subprocess.run(
        [hold, "bind", f"lavish-{key}", decision],
        env={**os.environ, "FM_HOME": home},
        capture_output=True,
        text=True,
        timeout=BIND_TIMEOUT,
        check=False,
    )
    if res.returncode != 0:
        why = " ".join(res.stderr.split())[:200]
        raise RuntimeError(
            f"bind lavish-{key} -> {decision} exit {res.returncode}: {why}"
        )


def main(argv: list[str]) -> int:
    p = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    p.add_argument("--data-dir", required=True)
    p.add_argument("--lavish-axi", required=True)
    p.add_argument("--hold", default="")
    p.add_argument("--home", default="")
    p.add_argument("--max", type=int, default=3, help="boards to open in one run")
    args = p.parse_args(argv)
    data_dir = Path(args.data_dir)
    made = 0
    for line in sys.stdin:
        if made >= args.max:
            break
        try:
            row = json.loads(line)
        except ValueError:
            continue
        decision, ask = (
            (row.get("id"), row.get("ask")) if isinstance(row, dict) else (None, None)
        )
        if not (
            isinstance(decision, str)
            and SLUG.fullmatch(decision)
            and ".." not in decision
            and usable(ask)
        ):
            continue
        try:
            board = write_board(data_dir, decision, ask)
            if board is None:
                continue
            key = open_board(args.lavish_axi, board)
        except (OSError, RuntimeError, subprocess.SubprocessError) as e:
            print(
                f"fleet-publisher: call board for {decision} not opened: {e}",
                file=sys.stderr,
            )
            continue
        made += 1
        print(f"created {decision} {key}")
        if args.hold and args.home:
            try:
                bind(args.hold, args.home, key, decision)
            except (OSError, RuntimeError, subprocess.SubprocessError) as e:
                print(
                    f"fleet-publisher: call board for {decision} not bound: {e}",
                    file=sys.stderr,
                )
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
