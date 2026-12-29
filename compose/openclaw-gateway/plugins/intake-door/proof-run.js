// proof-run.js - a proof run reaches no chat (docs/runbook.md, "Proof runs").
// index.js wires it to message_sending and cron_changed.
//
// A proof run is a turn or an automation run started to see it work, by a
// deploy, a rehearsal or anyone proving a change. It goes out through the same
// delivery path as the owner's own runs, so the gateway stops every delivery of
// a proof, whatever sends it: the reply, the message tool, an automation's
// announce, an exec approval prompt. A proof is known by its session's name:
//
//   agent:<id>[:explicit]:proof...         scripts/openclaw-proof.sh turn, a cron
//                                          job's own session:proof-... target
//   agent:<id>[:explicit]:probe...         the runbook's probe turns
//   agent:<id>[:explicit]:deploy-smoke...  deploy-openclaw.sh's smoke turn
//   agent:<id>:cron:<job>:run:<id>         a run of a job named proof-...
//                                          (scripts/openclaw-proof.sh row)
//
// A session key carries the job's id, not its name, so the job names come from
// the cron_changed events: each carries the job, and "started" comes before any
// delivery of that run.
//
// The text of each held-back delivery is kept in the gateway's state dir, one
// file per proof (heldFile), so openclaw-proof.sh can print what would have been
// sent, a message-tool card included, and then delete it. The chat it was for is
// not kept. A file is deleted a day after its last write in any case.

import fs from "node:fs";
import path from "node:path";

const HELD_KEEP_MS = 24 * 60 * 60_000;

const PROOF_SESSION = /^agent:[^:]+:(?:explicit:)?(?:proof|probe|deploy-smoke)(?=$|[-_.:])/;
const CRON_RUN = /^agent:[^:]+:cron:([^:]+)/;
const PROOF_JOB = /^proof-/;

export function isProofSessionName(sessionKey) {
  return PROOF_SESSION.test(String(sessionKey ?? ""));
}

export function isProofJobName(name) {
  return PROOF_JOB.test(String(name ?? ""));
}

export function cronJobOf(sessionKey) {
  return CRON_RUN.exec(String(sessionKey ?? ""))?.[1] ?? null;
}

// The proof jobs the gateway has announced, by id.
export function proofJobs() {
  const ids = new Set();
  return {
    // cron_changed: {action, jobId, job: {id, name, ...}}
    note(event) {
      const id = event?.jobId ?? event?.job?.id;
      if (!id) return;
      if (event?.action === "removed") ids.delete(id);
      else if (event?.job && isProofJobName(event.job.name)) ids.add(id);
      else if (event?.job) ids.delete(id);
    },
    has: (id) => ids.has(id),
    get size() {
      return ids.size;
    },
  };
}

// Why a delivery under this session key is a proof's, or null when it is not.
export function proofReason(sessionKey, jobs) {
  if (isProofSessionName(sessionKey)) return "proof session";
  const job = cronJobOf(sessionKey);
  if (job && jobs?.has(job)) return "proof automation";
  return null;
}

export function heldDir(env = process.env) {
  return env.INTAKE_DOOR_PROOF_HELD || path.join(env.OPENCLAW_STATE_DIR || "/home/node/.openclaw", "proof-held");
}

// job-<job id>.jsonl for a run of a proof job, session-<name>.jsonl for a proof
// session (agent:<id>[:explicit]:<name>). The gateway lowercases an explicit
// session id, so the name is lowercased here and in openclaw-proof.sh.
export function heldFile(sessionKey) {
  const key = String(sessionKey ?? "");
  const job = cronJobOf(key);
  const name = job ? `job-${job}` : `session-${key.replace(/^agent:[^:]+:(?:explicit:)?/, "")}`;
  return `${name.toLowerCase().replace(/[^a-z0-9._-]/g, "_")}.jsonl`;
}

export function keepHeld(dir, sessionKey, entry, now = Date.now()) {
  fs.mkdirSync(dir, { recursive: true, mode: 0o700 });
  for (const name of fs.readdirSync(dir)) {
    const file = path.join(dir, name);
    if (now - fs.statSync(file).mtimeMs > HELD_KEEP_MS) fs.rmSync(file, { force: true });
  }
  fs.appendFileSync(path.join(dir, heldFile(sessionKey)), `${JSON.stringify(entry)}\n`, { mode: 0o600 });
}
