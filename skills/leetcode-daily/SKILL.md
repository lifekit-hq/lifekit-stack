---
name: leetcode-daily
description: The owner's daily LeetCode problem. Run by the leetcode-daily cron to pick and send one problem (name and link only), and by learnclaw in chat to record a problem done (the owner replying "solved" is enough) or skipped and to read the weekly solved count. The list, the home-day rule and the no-repeat rule are in daily.py. learnclaw only.
metadata: { "openclaw": { "requires": { "bins": ["python3"] } } }
---

# Daily LeetCode problem

One LeetCode problem a day on home days (not Tuesday, Thursday or Sunday), in learnclaw's own Telegram chat, picked by pattern from `problems.json` next to this file (Track A order, one pattern at a time). Run it by its full path, `python3 /home/node/.openclaw/agents/learnclaw/workspace/skills/leetcode-daily/daily.py`, as every command below is written. The state is the artefact record (`learning-record`), one `leetcode: <slug>` row per step; there is no other store.

## The scheduled send
The `leetcode-daily` cron runs `python3 /home/node/.openclaw/agents/learnclaw/workspace/skills/leetcode-daily/daily.py next --record --push` as a command payload (no model turn) and announces what it prints: the problem name, then its link. Nothing else goes in that message: no pattern name, no hint, no solution. On a skipped day it prints `NO_REPLY` and the run sends nothing; an error exits non-zero and fails the run. (Without `--push`, `next` prints `SEND` before the two lines, or `SKIP <reason>`.)

## When the owner reports on a problem (chat)
Only on the owner's words in this conversation. Never write the solution, not a line, not a starter; a hint is a smaller question.
1. The owner says it is solved ("solved", "done"): record it first, `python3 /home/node/.openclaw/agents/learnclaw/workspace/skills/leetcode-daily/daily.py done [<slug>]`. With no slug it takes the last problem offered. Exit 0 prints `recorded: <row>`: say "Recorded" and the slug. A problem solved with help from a solution is not solved by hand: do not record `done`.
2. Several at once ("I solved the open ones"): `python3 /home/node/.openclaw/agents/learnclaw/workspace/skills/leetcode-daily/daily.py status` lists the open slugs; run `done <slug>` for each one the owner names, and ask when you cannot tell which they mean.
3. Then grill, one question at a time: the pattern, then time and space complexity, in the owner's words. Correct a wrong one with a question, not the answer. When you have all three, `python3 /home/node/.openclaw/agents/learnclaw/workspace/skills/leetcode-daily/daily.py done <slug> --pattern "<their words>" --time "<their words>" --space "<their words>"`. No answer changes nothing: the problem stays solved.
4. Attempted and stuck: ask what they tried and follow the weak spot with one question at a time. It stays open.
5. Skipped: `python3 /home/node/.openclaw/agents/learnclaw/workspace/skills/leetcode-daily/daily.py skip <slug> [--reason "<their words>"]`. A skipped problem does not come back.
6. The slug is the one in the problem's link (`leetcode.com/problems/<slug>/`). Exit 2 is a refused argument (unknown slug, part of the three words missing): fix it or ask for the one missing fact. Exit 1 is the vault lint refusing the row; the page is back as it was.

## Counts and position
- `python3 /home/node/.openclaw/agents/learnclaw/workspace/skills/leetcode-daily/daily.py week [--date YYYY-MM-DD]`: problems solved by hand, Monday to Sunday. The first line is `solved: <n> (...)`. Kit's Sunday check-in reads this line; never estimate it.
- `python3 /home/node/.openclaw/agents/learnclaw/workspace/skills/leetcode-daily/daily.py weekfile --out FILE --target N`: the cron's job, not yours. It writes the week's count line for learnclaw's morning message (`Mon 0/20`).
- `python3 /home/node/.openclaw/agents/learnclaw/workspace/skills/leetcode-daily/daily.py status`: done, skipped and open counts, the open slugs and the next problem.
- `python3 /home/node/.openclaw/agents/learnclaw/workspace/skills/leetcode-daily/daily.py check`: validate the list (run after editing `problems.json`).
