/**
 * ops-door HTTP layer, separate from server.js so it is tested against a real
 * listener.
 */

import { randomBytes } from "node:crypto";

export const MAX_BODY = 1_000_000;
const PROBES = new Set(["/health", "/ready", "/metrics"]);
const TRACEPARENT = /^00-([0-9a-f]{32})-([0-9a-f]{16})-[0-9a-f]{2}$/;

/**
 * Readiness is a probe of the fleet store (the queue script runs and its
 * directory takes writes). A success is cached for `okMs`; a failure only for
 * `failMs`, short enough that a transient first failure after start does not
 * outlast the deploy's wait for /ready.
 */
export function createReadiness({ probe, log = () => {}, clock = Date.now, okMs = 60_000, failMs = 5_000 }) {
  let until = 0;
  let ok = false;
  return async function ready() {
    if (clock() < until) return ok;
    try {
      await probe();
      ok = true;
    } catch (err) {
      log("warn", "store not ready", { error: err.message });
      ok = false;
    }
    until = clock() + (ok ? okMs : failMs);
    return ok;
  };
}

function readBody(req, max) {
  return new Promise((resolve, reject) => {
    let size = 0;
    const chunks = [];
    req.on("data", (c) => {
      size += c.length;
      if (size > max) {
        reject(Object.assign(new Error("body too large"), { status: 413 }));
      } else chunks.push(c);
    });
    req.on("end", () => resolve(Buffer.concat(chunks).toString("utf8")));
    req.on("error", reject);
  });
}

export function createHandler({ app, ready, log = () => {}, maxBody = MAX_BODY }) {
  return async (req, res) => {
    const send = (status, body, type = "application/json") => {
      res.writeHead(status, { "content-type": type, ...(status === 413 ? { connection: "close" } : {}) });
      if (status === 413) res.once("finish", () => req.destroy());
      res.end(typeof body === "string" ? body : JSON.stringify(body));
    };
    const path = (req.url ?? "").split("?")[0];
    const m = TRACEPARENT.exec(String(req.headers.traceparent ?? "").trim());
    const trace_id = m ? m[1] : randomBytes(16).toString("hex");
    if (m && req.method === "GET" && PROBES.has(path)) {
      res.on("finish", () => log("info", "probe", { trace_id, route: path, status: res.statusCode }));
    }
    try {
      if (req.method === "GET" && path === "/health") return send(200, { ok: true });
      if (req.method === "GET" && path === "/ready") {
        return (await ready()) ? send(200, { ready: true }) : send(503, { ready: false });
      }
      if (req.method === "GET" && path === "/metrics") {
        return send(200, app.metrics(), "text/plain; version=0.0.4");
      }
      if (req.method === "POST" && path === "/alerts") {
        let payload;
        try {
          payload = JSON.parse(await readBody(req, maxBody));
        } catch (err) {
          return send(err.status ?? 400, { error: err.status === 413 ? "body too large" : "invalid json" });
        }
        try {
          const out = await app.handlePayload(payload);
          log("info", "alerts handled", { trace_id, alerts: out.receipts.length });
          return send(200, out);
        } catch (err) {
          // A payload that is not an alert notice is the sender's fault: 400, no retry helps.
          if (err.status === 400) {
            log("warn", "alerts refused", { trace_id, error: err.message });
            return send(400, { error: `malformed payload: ${err.message}` });
          }
          // 502 so the sender retries; each alert is one idempotent step, so a retry finishes what was cut short.
          log("error", "alerts failed", { trace_id, error: err.message });
          return send(502, { error: "upstream failure" });
        }
      }
      return send(404, { error: "not found" });
    } catch (err) {
      log("error", "request failed", { error: err.message });
      return send(500, { error: "internal" });
    }
  };
}
