// The HTTP layer against a real listener; the fleet store is an in-memory fake
// and nothing leaves the loopback.
import assert from "node:assert/strict";
import { createServer } from "node:http";
import { afterEach, beforeEach, test } from "node:test";

import { createApp } from "../app.js";
import { createHandler, createReadiness } from "../http.js";

let server;
let base;
let items;
let failStore;

function fakeStore() {
  const down = () => {
    if (failStore) throw new Error("boom");
  };
  return {
    status: async (id) => (down(), items.has(id) ? { id, state: items.get(id) } : null),
    enqueue: async (kind, key) => {
      down();
      items.set(`${kind}-${key}`, "submitted");
      return { id: `${kind}-${key}`, url: "u", state: "submitted" };
    },
    close: async (id, state) => (items.set(id, state), { id, url: "u", state }),
  };
}

async function start({ ready = async () => true, maxBody, log } = {}) {
  const app = createApp({ store: fakeStore() });
  server = createServer(createHandler({ app, ready, maxBody, log }));
  await new Promise((resolve) => server.listen(0, "127.0.0.1", resolve));
  base = `http://127.0.0.1:${server.address().port}`;
}

const post = (body) => fetch(`${base}/alerts`, { method: "POST", body: typeof body === "string" ? body : JSON.stringify(body) });
const firing = { alerts: [{ status: "firing", labels: { alertname: "a", job: "j" }, annotations: {}, startsAt: "2026-11-17T09:00:00Z" }] };

beforeEach(() => {
  items = new Map();
  failStore = false;
});

afterEach(async () => {
  await new Promise((resolve) => server.close(resolve));
});

test("POST /alerts answers 200 with one receipt per alert", async () => {
  await start();
  const res = await post(firing);
  assert.equal(res.status, 200);
  const { receipts } = await res.json();
  assert.equal(receipts.length, 1);
  assert.match(receipts[0].id, /^alert-[0-9a-f]{12}$/);
  assert.equal(receipts[0].state, "submitted");
  assert.equal(items.size, 1);
});

test("a repeat and a resolve through the wire: one item, then closed", async () => {
  await start();
  await post(firing);
  const repeat = await (await post(firing)).json();
  assert.equal(repeat.receipts[0].outcome, "repeat");
  assert.equal(items.size, 1);
  const resolved = await (await post({ alerts: [{ ...firing.alerts[0], status: "resolved" }] })).json();
  assert.equal(resolved.receipts[0].outcome, "resolved");
  assert.deepEqual([...items.values()], ["completed"]);
});

test("a body past the cap is refused with 413", async () => {
  await start({ maxBody: 100 });
  assert.equal((await post(JSON.stringify({ pad: "x".repeat(500) }))).status, 413);
  assert.equal(items.size, 0);
});

test("invalid JSON and a payload that is no alert notice are 400, and nothing is written", async () => {
  await start();
  assert.equal((await post("{nope")).status, 400);
  for (const body of ["[]", "{}", '{"alerts":[{"status":"firing"}]}', "null"]) {
    const res = await post(body);
    assert.equal(res.status, 400, body);
    assert.match((await res.json()).error, /malformed payload/);
  }
  assert.equal(items.size, 0);
  assert.equal((await fetch(`${base}/nope`)).status, 404);
});

test("a store failure is 502 so the sender retries", async () => {
  await start();
  failStore = true;
  assert.equal((await post(firing)).status, 502);
});

test("/ready follows the injected probe, /health and /metrics answer", async () => {
  await start({ ready: async () => true });
  assert.equal((await fetch(`${base}/ready`)).status, 200);
  await new Promise((resolve) => server.close(resolve));
  await start({ ready: async () => false });
  assert.equal((await fetch(`${base}/ready`)).status, 503);
  assert.equal((await fetch(`${base}/health`)).status, 200);
  await new Promise((resolve) => server.close(resolve));
  await start();
  assert.equal((await fetch(`${base}/health`)).status, 200);
  assert.match(await (await fetch(`${base}/metrics`)).text(), /ops_door_events_total\{outcome="firing"\} 0/);
});

test("readiness: a failed probe is retried within the deploy wait, a success is cached", async () => {
  let t = 0;
  let probes = 0;
  let failing = true;
  const ready = createReadiness({
    clock: () => t,
    probe: async () => {
      probes++;
      if (failing) throw new Error("dns");
    },
  });
  assert.equal(await ready(), false);
  assert.equal(await ready(), false);
  assert.equal(probes, 1, "failure cached briefly");
  failing = false;
  t = 10_000;
  assert.equal(await ready(), true, "recovers well inside a 40s wait");
  t = 30_000;
  assert.equal(await ready(), true);
  assert.equal(probes, 2, "success cached");
});

test("a probe carrying a traceparent logs its trace id; one without logs nothing", async () => {
  const lines = [];
  await start({ log: (level, msg, fields) => lines.push({ level, msg, ...fields }) });
  const trace = "0af7651916cd43dd8448eb211c80319c";
  const traceparent = `00-${trace}-b7ad6b7169203331-01`;
  for (const path of ["/health", "/ready", "/metrics"]) {
    assert.equal((await fetch(`${base}${path}`, { headers: { traceparent } })).status, 200);
  }
  await fetch(`${base}/health`);
  const probes = lines.filter((l) => l.msg === "probe");
  assert.deepEqual(probes.map((l) => l.route), ["/health", "/ready", "/metrics"]);
  assert.ok(probes.every((l) => l.trace_id === trace && l.status === 200));
});
