# Data contract: job-queue

What `jobq.py` reads and writes, in the words of the vault's Data flow table (store, path,
format). It is the store's one writer; every other actor calls it.

| Store | Path | Format | Writer |
| --- | --- | --- | --- |
| job-queue | `/var/lib/lifekit/job-queue` | jobq files | jobq.py |

The directory (0700, files 0600; 2770 and 0660 where the host shares it with the `lifekit` group):

| File | Holds |
| --- | --- |
| `jobq.db` | SQLite: `items` and `events` |
| `<job id>.out`, `<job id>.err` | a run's output until a drain turn reads it, and the runner's stderr |
| `.lock` | the lock every change takes |
| `.launcher`, `.launcher.err` | the launcher's process and its errors |

## `items`

One row per job: `id` (`<kind>-<key>`) and `job`, the job as one JSON object. A finished item
is pruned after `JOBQ_KEEP_DAYS` (or its type's own setting).

## `events`

One row per state change, written in the same transaction as the change:

| Column | Holds |
| --- | --- |
| `seq` | order |
| `item` | the job id |
| `at` | when, in epoch seconds |
| `was` | the status before; empty for a new or imported item |
| `state` | `queued`, `running`, `done`, `failed`, or `dropped` / `pruned` when the item left the store |
| `attempts` | the attempt count after the change |

A state change is a new item, a new `status`, or a new claim or attempt count; a repeat or a
runner's sign of life is not one. A row carries no label, result or payload. Rows are never
pruned. `jobq.py history <job id> --json` prints them as `jobq-history.v1`, with the states
named `submitted`, `working`, `completed`, `failed`.
