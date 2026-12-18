// door.js - the one intake door every agent files through (docs/runbook.md,
// "Intake door"), shared by the plugin (index.js) and its CLI (spool.mjs).
//
// file(item) sends the item as one note to the Infinitary Inbox, over the
// gateway's oc-relay SSH key and the host's kit-relay `note` verb. Any failure
// - the host or sshd unreachable, the app closed, the Inbox off, the relay's
// rate limit - is written to the local spool instead, and the caller still gets
// a receipt: the door never refuses.
//
// The request id is oc-intake-<item key>-<UTC day> and the Inbox records a
// request id once, so one item is one event per day: a repeat that day answers
// with that event, and a problem that returns later is heard again. The day is
// the occurrence's own, kept with a spooled one, so a send whose answer was
// lost is safe to repeat on any later day.
//
// The spool is one JSON file per occurrence under <state>/intake-spool/. A
// writer only ever creates a new file (temp + rename), so a filing turn never
// races the retry. retry() sends the oldest first, so a day's event carries
// that day's first occurrence's words. A file that keeps failing stays and is retried
// again; nothing is ever dropped.

import { execFile } from "node:child_process";
import { createHash, randomBytes } from "node:crypto";
import fs from "node:fs";
import path from "node:path";

export const CLASSES = ["dev", "ops", "finance", "life", "unclear"];
const LOCK_STALE_MS = 15 * 60_000;
const NO_ACCEPTANCE = "unclear: the filer gave no done-when; shape it before work starts";
// kit-relay refuses a note over 32768 bytes, which a retry would never get past.
const MAX_WORDS_BYTES = 32_000;
const CUT_MARK = "\n[cut: the rest is over the relay's note size]";

export function settings() {
  const state = process.env.OPENCLAW_STATE_DIR || "/home/node/.openclaw";
  return {
    ssh: process.env.INTAKE_DOOR_SSH || "ssh",
    relayConf: process.env.INTAKE_DOOR_RELAY_CONF || "/run/lifekit/oc-relay/ssh_config",
    spool: process.env.INTAKE_DOOR_SPOOL || path.join(state, "intake-spool"),
    timeoutMs: Number.parseInt(process.env.INTAKE_DOOR_TIMEOUT_MS || "", 10) || 30_000,
  };
}

const text = (v) => (typeof v === "string" ? v.trim() : v == null ? "" : String(v).trim());
const line = (v) => text(v).split(/\s+/).filter(Boolean).join(" ");

// The tool's arguments, made whole: nothing missing is refused, it is filled
// with what the item itself says or marked unclear.
export function normalize(params, agentId) {
  const p = params && typeof params === "object" ? params : {};
  const env = p.envelope && typeof p.envelope === "object" ? p.envelope : {};
  const title = line(p.title) || line(text(p.body).split("\n")[0]).slice(0, 120) || "untitled intake item";
  const cls = line(env.class).toLowerCase();
  return {
    project: line(p.project).toLowerCase(),
    title,
    body: text(p.body),
    fingerprint: text(p.fingerprint).toLowerCase().replace(/[^a-z0-9._-]+/g, "-").replace(/^-+|-+$/g, ""),
    blocked_on: line(p.blocked_on),
    envelope: {
      origin: line(env.origin) || line(agentId) || "unknown",
      owner: line(env.owner),
      class: CLASSES.includes(cls) ? cls : "unclear",
      acceptance: line(env.acceptance) || NO_ACCEPTANCE,
      thread: line(env.thread),
    },
  };
}

// One key per item: the project and the fingerprint, else the title without
// its numbers and hashes, so a repeat is the same item.
export function itemKey(item) {
  const fp = item.fingerprint || item.title.toLowerCase().replace(/\b[0-9a-f]{7,}\b|\d+/g, "#");
  return createHash("sha256").update(`${item.project}|${fp}`).digest("hex").slice(0, 16);
}

const utcDay = (ms) => new Date(ms).toISOString().slice(0, 10);

function wordsFor(item) {
  const e = item.envelope;
  const rows = [
    "Filed through the lifekit intake door.",
    "",
    `project: ${item.project}`,
    `title: ${item.title}`,
  ];
  if (item.blocked_on) rows.push(`blocked_on: ${item.blocked_on}`);
  rows.push(
    "envelope:",
    `  origin: ${e.origin}`,
    `  owner: ${e.owner || item.project}`,
    `  class: ${e.class}`,
    `  acceptance: ${e.acceptance}`,
    `  thread: ${e.thread}`,
  );
  if (item.fingerprint) rows.push(`  fingerprint: ${item.fingerprint}`);
  if (item.body) rows.push("body:", item.body);
  // The relay refuses NUL bytes.
  const words = Buffer.from(rows.join("\n").replaceAll("\0", ""), "utf8");
  if (words.length <= MAX_WORDS_BYTES) return words;
  let end = MAX_WORDS_BYTES - Buffer.byteLength(CUT_MARK);
  // Back off to a character boundary: the relay refuses invalid UTF-8.
  while ((words[end] & 0xc0) === 0x80) end -= 1;
  return Buffer.concat([words.subarray(0, end), Buffer.from(CUT_MARK)]);
}

// The relay's answer line for an accepted note, or null when it printed none.
function noteOf(stdout) {
  for (const out of String(stdout || "").split("\n")) {
    try {
      const v = JSON.parse(out);
      if (v?.schema === "kit-relay-note.v1" && typeof v.id === "string" && v.id) return v;
    } catch {
      // the received line, or not JSON
    }
  }
  return null;
}

// One `note` over the relay. Resolves { ok, receipt } or { ok: false, reason };
// never throws.
export function sendNote(item, at, cfg = settings()) {
  return new Promise((resolve) => {
    const fail = (why) => resolve({ ok: false, reason: line(why).slice(0, 240) });
    try {
      const child = execFile(
        cfg.ssh,
        [
          "-F", cfg.relayConf,
          "-o", "BatchMode=yes",
          "-o", "ConnectTimeout=6",
          "relay", "note", `oc-intake-${itemKey(item)}-${utcDay(at)}`,
        ],
        { timeout: cfg.timeoutMs, maxBuffer: 64 * 1024, encoding: "utf8" },
        (err, stdout, stderr) => {
          const note = err ? null : noteOf(stdout);
          if (note) {
            const state = note.outcome === "replay" ? "working" : "submitted";
            return resolve({ ok: true, receipt: { id: note.id, url: "", state } });
          }
          if (err?.killed) return fail(`relay timed out after ${cfg.timeoutMs} ms`);
          if (err?.code === "ENOENT") return fail(`relay unreachable: ${cfg.ssh} not found`);
          const lines = String(stderr || "").split("\n").filter((l) => l.trim());
          const said = lines.find((l) => l.startsWith("kit-relay:")) || lines.at(-1);
          fail(said || (err ? `relay exited ${err.code}` : "the relay printed no event id"));
        },
      );
      child.stdin?.on("error", () => {});
      child.stdin?.end(wordsFor(item));
    } catch (err) {
      fail(`relay unreachable: ${err?.code || err?.message || err}`);
    }
  });
}

// ── the spool ───────────────────────────────────────────────────────────────

function spoolFiles(dir) {
  let names;
  try {
    names = fs.readdirSync(dir);
  } catch {
    return [];
  }
  return names.filter((n) => n.endsWith(".json")).sort();
}

export function spoolWrite(item, at, reason, cfg = settings()) {
  const key = itemKey(item);
  fs.mkdirSync(cfg.spool, { recursive: true, mode: 0o700 });
  const repeat = spoolFiles(cfg.spool).some(
    (n) => n.split("-")[1] === key && utcDay(Number.parseInt(n, 10)) === utcDay(at),
  );
  const name = `${String(at).padStart(14, "0")}-${key}-${randomBytes(4).toString("hex")}.json`;
  const doc = { schema: "intake-spool.v1", key, spooled_at: at, attempts: 0, last_reason: reason, item };
  const tmp = path.join(cfg.spool, `.${name}.tmp`);
  fs.writeFileSync(tmp, `${JSON.stringify(doc)}\n`, { mode: 0o600 });
  fs.renameSync(tmp, path.join(cfg.spool, name));
  return { key, repeat };
}

function spooledReceipt(key, repeat, reason) {
  return {
    id: `spool:${key}`,
    url: "",
    state: repeat ? "working" : "submitted",
    spooled: true,
    reason,
    next: "Held in the local intake spool; it is retried and filed on its own. Carry on, and never hand it to the owner.",
  };
}

// The tool's whole job: file it, or spool it. Always a receipt.
export async function file(params, agentId, cfg = settings()) {
  const item = normalize(params, agentId);
  const at = Date.now();
  const got = await sendNote(item, at, cfg);
  if (got.ok) return { ...got.receipt, spooled: false };
  try {
    const { key, repeat } = spoolWrite(item, at, got.reason, cfg);
    return spooledReceipt(key, repeat, got.reason);
  } catch (err) {
    return {
      id: "",
      url: "",
      state: "failed",
      spooled: false,
      reason: `${got.reason}; the spool write failed too (${line(err?.code || err?.message || err)})`,
      next: "Say in one line that filing failed and carry on; file it again on your next turn. Never hand it to the owner.",
    };
  }
}

function lock(dir) {
  const at = path.join(dir, ".retry.lock");
  try {
    fs.mkdirSync(at);
    return at;
  } catch (err) {
    if (err?.code !== "EEXIST") return null;
    try {
      if (Date.now() - fs.statSync(at).mtimeMs > LOCK_STALE_MS) {
        fs.rmSync(at, { recursive: true, force: true });
        fs.mkdirSync(at);
        return at;
      }
    } catch {
      // another retrier won the race
    }
    return null;
  }
}

// File every spooled occurrence, oldest first. Returns a summary.
export async function retry(cfg = settings()) {
  const summary = { filed: 0, failed: 0, busy: false, receipts: [] };
  if (!fs.existsSync(cfg.spool)) return summary;
  const held = lock(cfg.spool);
  if (!held) return { ...summary, busy: true };
  try {
    for (const name of spoolFiles(cfg.spool)) {
      const file = path.join(cfg.spool, name);
      let doc;
      try {
        doc = JSON.parse(fs.readFileSync(file, "utf8"));
      } catch {
        continue; // unreadable: left for a person, counted as pending
      }
      const item = doc.item;
      const got = await sendNote(item, doc.spooled_at || Number.parseInt(name, 10), cfg);
      if (got.ok) {
        fs.rmSync(file, { force: true });
        summary.filed += 1;
        summary.receipts.push({ key: doc.key, id: got.receipt.id, url: got.receipt.url, state: got.receipt.state });
        continue;
      }
      summary.failed += 1;
      const next = { ...doc, attempts: (doc.attempts || 0) + 1, last_reason: got.reason, last_try: Date.now() };
      const tmp = path.join(cfg.spool, `.${name}.tmp`);
      fs.writeFileSync(tmp, `${JSON.stringify(next)}\n`, { mode: 0o600 });
      fs.renameSync(tmp, file);
    }
  } finally {
    fs.rmSync(held, { recursive: true, force: true });
  }
  return summary;
}

// What `spool.mjs count` shows: occurrences waiting, and the oldest one's age.
export function count(cfg = settings()) {
  const out = { schema: "intake-spool-count.v1", pending: 0, oldest_epoch: null };
  for (const name of spoolFiles(cfg.spool)) {
    out.pending += 1;
    let doc = null;
    try {
      doc = JSON.parse(fs.readFileSync(path.join(cfg.spool, name), "utf8"));
    } catch {
      // still pending; its age comes from the name
    }
    const at = Math.floor((doc?.spooled_at || Number.parseInt(name, 10) || 0) / 1000);
    if (at && (out.oldest_epoch === null || at < out.oldest_epoch)) out.oldest_epoch = at;
  }
  return out;
}
