---
name: job-queue
description: See or clear the jobs waiting for the owner's egress (today the PC), such as queued video evaluations. Use when the owner asks what is waiting, queued or pending for the PC, or asks to cancel a queued job.
metadata: { "openclaw": { "requires": { "bins": ["python3"] } } }
---

# Job queue

Some fetches cannot leave this server, so a skill queues them and they run when the egress answers (today: when the owner's PC is on). One shared queue holds them all; each job belongs to the skill that queued it, and that skill's rules shape its reply. A cron row drains the queue one job at a time on its own. You never run a job by hand.

## Run

```
python3 {baseDir}/jobq.py list
```

One line per job: id, status (`queued`, `running`, `done`, `failed`), when it was queued, attempts, its `type/stage` when it has them, and for a finished job the first line of its result. Finished jobs stay listed for two weeks (a type may set its own days). A line marked `record-only` is an item its owner works, not a job: the queue never runs it and it does not wait for the PC, so leave it out of that count. Answer the owner plainly: how many wait, and that they run when the PC is on.

```
python3 {baseDir}/jobq.py drop <id>
```

Removes one job, only when the owner asks to cancel it. Never drop a job to "fix" the queue.

```
python3 {baseDir}/jobq.py history <id> --json
```

Every state change of one job, oldest first, also after it was dropped or pruned: when, from which state, to which, after how many attempts. `jobq.py import-json <dir>` is the operator's one-time move from the old JSON files; you do not call it.

`jobq.py next` is the drain cron's check, and it starts each run (through `jobq.py launcher`, which the gateway runs); `jobq.py runner` is that run. None of them is for you. A drain turn's `Run exactly: ... jobq.py output <id>` prints a finished run's output once, for the skill that owns the job to answer.

A script queues a job with `jobq.py enqueue <kind> <key> --skill S --handler JSON [--origin --owner --class --acceptance --fingerprint --thread]`; it prints the receipt `{"id","url","state"}`, and `jobq.py status <id>` prints it again later. A record-only item takes `--type` and `--stage` and no `--skill` or `--handler`, and is moved by `claim`, `finish` and `close`. You do not call these.
