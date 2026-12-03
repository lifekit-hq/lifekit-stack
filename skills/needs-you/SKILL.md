---
name: needs-you
description: Record and close decisions waiting on the owner in the needs-you ledger. Use whenever a real decision (one only the owner can make, that blocks something) comes up, and when one is answered. kit only.
metadata: { "openclaw": { "requires": { "bins": ["python3"] } } }
---

# Needs-you ledger

`needs_you.py` (next to this file) is the only way you write the ledger. Never edit `needs-you/open.json` or `needs-you/closed.jsonl` by hand: the script takes an exclusive lock, so two writers queue instead of overwriting each other, and it only ever appends to `closed.jsonl`. Each call prints a one-line JSON receipt; a failed call prints `{"ok": false, "error": ...}` and wrote nothing. Say nothing is recorded until you have read `"ok": true`.

```
python3 <this skill's dir>/needs_you.py open --id <slug> --ask "<one line>" --option "<recommended>" --option "<other>" --origin main --context <url>
python3 <this skill's dir>/needs_you.py close --id <slug> --answer "<chosen value or free text>"
python3 <this skill's dir>/needs_you.py list
```

`--option` is given 2 to 4 times, recommended first. `--origin` is `main`, `telegram`, `a2a:<agent>` or `subagent`. `--context` is optional. Dates default to today.
