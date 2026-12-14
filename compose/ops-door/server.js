/**
 * ops-door entry point: reads the env, wires the fleet-store transport into
 * app.js, and listens. Everything testable is in app.js, store.js and http.js.
 *
 * Env:
 *   OPS_DOOR_JOBQ_SCRIPT   the queue script (default /opt/job-queue/jobq.py, the
 *                          installed skill, mounted read-only)
 *   OPS_DOOR_JOBQ_DIR      the store directory (default /jobq-store, the
 *                          gateway's job-queue directory, mounted read-write)
 *   OPS_DOOR_OWNER         the owner on every alert item (default firstmate)
 *   OPS_DOOR_PORT          default 8097
 *
 * No credential is read or held: the store is a directory, not a service.
 * Without the script or the directory the process still starts (so a deploy
 * ahead of the queue's install does not crash-loop) but /ready answers 503.
 */

import { createServer } from "node:http";

import { OWNER, createApp } from "./app.js";
import { createHandler, createReadiness } from "./http.js";
import { createJobqStore, execRunner } from "./store.js";

const PORT = Number(process.env.OPS_DOOR_PORT ?? 8097);
const SCRIPT = process.env.OPS_DOOR_JOBQ_SCRIPT ?? "/opt/job-queue/jobq.py";
const DIR = process.env.OPS_DOOR_JOBQ_DIR ?? "/jobq-store";
const OWNER_NAME = (process.env.OPS_DOOR_OWNER ?? "").trim() || OWNER;

function log(level, msg, fields = {}) {
  process.stdout.write(`${JSON.stringify({ time: new Date().toISOString(), level, msg, ...fields })}\n`);
}

const store = createJobqStore({ run: execRunner({ script: SCRIPT, dir: DIR }), dir: DIR });
const app = createApp({ store, owner: OWNER_NAME, log });

const ready = createReadiness({ probe: () => store.probe(), log });
const server = createServer(createHandler({ app, ready, log }));

server.listen(PORT, "0.0.0.0", () => {
  log("info", "ops-door listening", { port: PORT, script: SCRIPT, dir: DIR, owner: OWNER_NAME });
});

const shutdown = (sig) => {
  log("info", "shutting down", { signal: sig });
  server.close(() => process.exit(0));
};
process.on("SIGTERM", () => shutdown("SIGTERM"));
process.on("SIGINT", () => shutdown("SIGINT"));
