/**
 * ops-door's transport into the fleet store (decision 0019, lifekit-stack#834):
 * the queue's own `jobq.py`, run here against the store directory the gateway
 * writes. jobq.py stays the only writer; the container carries python3 and
 * mounts the installed skill read-only and the store directory read-write
 * (compose/docker-compose.yml), so the script that runs is the one the gateway
 * runs. Each call is one step under the queue's own lock.
 *
 * The runner is injected (`run(args) -> { code, stdout, stderr }`), so the
 * handler is tested against an in-memory store and this file against a fake
 * script.
 */

import { execFile } from "node:child_process";
import { accessSync, constants } from "node:fs";

const RUN_TIMEOUT_MS = 15_000;

/** Retention is read from the environment by every call (it prunes the whole store). */
const retentionEnv = () =>
  Object.fromEntries(Object.entries(process.env).filter(([k]) => k.startsWith("JOBQ_KEEP_DAYS")));

/** `run` for the real script: no shell, a bare environment plus the queue's retention, bounded in time. */
export function execRunner({ python = "python3", script, dir }) {
  return (args) =>
    new Promise((resolve) => {
      execFile(
        python,
        [script, ...args],
        {
          timeout: RUN_TIMEOUT_MS,
          maxBuffer: 1_000_000,
          env: { ...retentionEnv(), PATH: process.env.PATH, JOBQ_DIR: dir, PYTHONDONTWRITEBYTECODE: "1", HOME: "/tmp" },
        },
        (err, stdout, stderr) => {
          const code = err ? (typeof err.code === "number" ? err.code : 1) : 0;
          resolve({ code, stdout: String(stdout), stderr: String(stderr || err?.message || "") });
        },
      );
    });
}

const parseReceipt = (out) => {
  try {
    return JSON.parse(out.stdout.trim());
  } catch {
    return null;
  }
};

const fail = (what, out) =>
  new Error(`jobq ${what} exited ${out.code}: ${out.stderr.trim().slice(0, 200)}`);

export function createJobqStore({ run, dir = "", writable = (d) => accessSync(d, constants.W_OK) }) {
  return {
    /** The item's receipt, or null when there is no such item. */
    async status(id) {
      const out = await run(["status", id]);
      if (out.code === 1 && /^no job /.test(out.stdout)) return null;
      if (out.code !== 0) throw fail("status", out);
      return parseReceipt(out);
    },

    /** Open the item, or add a repeat to the open one; returns the receipt. */
    async enqueue(kind, key, flags) {
      // `--flag=value`: a value that starts with a dash is never read as a flag.
      const out = await run(["enqueue", kind, key, ...Object.entries(flags).map(([k, v]) => `--${k}=${v}`)]);
      const receipt = out.code === 0 ? parseReceipt(out) : null;
      if (!receipt) throw fail("enqueue", out);
      return receipt;
    },

    /** End an open item. */
    async close(id, state, result) {
      const out = await run(["close", id, state, result]);
      if (out.code !== 0) throw fail("close", out);
      return parseReceipt(out);
    },

    /** The store is reachable: the script runs and the directory takes writes. */
    async probe() {
      if (dir) writable(dir);
      const out = await run(["depth"]);
      if (out.code !== 0) throw fail("depth", out);
    },
  };
}
