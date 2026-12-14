---
name: job-queue
description: See or clear the jobs left on the shared job queue. Use when the owner asks what is waiting, queued or pending for the PC, or asks to cancel a queued job.
metadata: { "openclaw": { "requires": { "bins": ["python3"] } } }
---

# Job queue

The shared queue held fetches that cannot leave this server until the owner's PC was on. Its drain and video intake are retired, so nothing adds or runs a job now; what is listed is left over. You never run a job by hand.

## Run

```
python3 {baseDir}/jobq.py list
```

One line per job: id, status (`queued`, `running`, `done`, `failed`), when it was queued, attempts, its `type/stage` when it has them, and for a finished job the first line of its result. Finished jobs stay listed for two weeks (a type may set its own days). A line marked `record-only` is an item its owner works, not a job: the queue never runs it and it does not wait for the PC, so leave it out of that count. Answer the owner plainly: how many wait, and that nothing runs them now.

```
python3 {baseDir}/jobq.py drop <id>
```

Removes one job, only when the owner asks to cancel it. Never drop a job to "fix" the queue.

```
python3 {baseDir}/jobq.py history <id> --json
```

Every state change of one job, oldest first, also after it was dropped or pruned: when, from which state, to which, after how many attempts. `jobq.py import-json <dir>` is the operator's one-time move from the old JSON files; you do not call it.

`jobq.py next`, `launcher` and `runner` start runs; with the drain retired nothing calls them, and none of them is for you.

`jobq.py enqueue <kind> <key> --skill S --handler JSON [--origin --owner --class --acceptance --fingerprint --thread]`; it prints the receipt `{"id","url","state"}`, and `jobq.py status <id>` prints it again later. A record-only item takes `--type` and `--stage` and no `--skill` or `--handler`, and is moved by `claim`, `finish` and `close`. You do not call these.
