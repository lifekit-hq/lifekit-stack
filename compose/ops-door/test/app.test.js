// Lifecycle tests against an in-memory fleet store that keeps jobq.py's
// semantics for a record-only item (a repeat counts, a finished one reopens,
// close needs an open one): nothing here touches a process or the disk.
import assert from "node:assert/strict";
import { beforeEach, test } from "node:test";

import { PayloadError, createApp, fingerprintOf, itemId, runbookLine } from "../app.js";

let items;
let calls;
let app;
let failing;

function fakeStore() {
  const receipt = (it) => ({ id: it.id, url: `jobq status ${it.id}`, state: it.state, type: "alert", stage: "Capture" });
  return {
    status: async (id) => {
      if (failing) throw new Error("store down");
      return items.has(id) ? receipt(items.get(id)) : null;
    },
    enqueue: async (kind, key, flags) => {
      if (failing) throw new Error("store down");
      calls.push({ op: "enqueue", kind, key, flags });
      const id = `${kind}-${key}`;
      const old = items.get(id);
      if (old && (old.state === "submitted" || old.state === "working")) {
        old.repeats += 1;
        return receipt(old);
      }
      const it = { id, state: "submitted", repeats: 0, flags, reopens: Boolean(old) };
      items.set(id, it);
      return receipt(it);
    },
    close: async (id, state, result) => {
      calls.push({ op: "close", id, state, result });
      const it = items.get(id);
      it.state = state;
      return receipt(it);
    },
  };
}

beforeEach(() => {
  items = new Map();
  calls = [];
  failing = false;
  app = createApp({ store: fakeStore(), now: () => "2026-11-17T10:00:00Z" });
});

const alert = (over = {}) => ({
  status: "firing",
  labels: { alertname: "devclaw is down", severity: "critical", grafana_folder: "box", job: "devclaw" },
  annotations: { summary: "devclaw is down", description: "no scrape for 5m" },
  startsAt: "2026-11-17T09:00:00Z",
  endsAt: "0001-01-01T00:00:00Z",
  ...over,
});
const send = (a) => app.handlePayload({ alerts: [a] });
const idOf = (a = alert()) => itemId(fingerprintOf(a.labels));

test("fingerprint is alert name plus identifying labels, without routing noise", () => {
  const a = fingerprintOf({ alertname: "x", severity: "critical", grafana_folder: "f", job: "j", __x: "1" });
  const b = fingerprintOf({ alertname: "x", severity: "warning", job: "j" });
  assert.equal(a.id, b.id);
  assert.equal(a.text, 'x{job="j"}');
  assert.notEqual(a.id, fingerprintOf({ alertname: "x", job: "other" }).id);
});

test("a firing alert writes one alert item with the envelope, severity and the runbook line", async () => {
  const { receipts } = await send(alert());
  assert.equal(items.size, 1);
  const [{ kind, key, flags }] = calls;
  assert.equal(kind, "alert");
  assert.equal(key, fingerprintOf(alert().labels).id);
  assert.equal(flags.origin, "grafana");
  assert.equal(flags.owner, "firstmate");
  assert.equal(flags.class, "ops");
  assert.equal(flags.fingerprint, 'devclaw is down{job="devclaw"}');
  assert.equal(flags.thread, `ops-door:${key}`);
  assert.match(flags.acceptance, /^\[critical\] .*stays resolved/);
  assert.ok(flags.acceptance.includes('Runbook: docs/runbook.md "Alert remedies"'));
  assert.equal(flags.label, "[critical] devclaw is down");
  const payload = JSON.parse(flags.payload);
  assert.deepEqual(payload, {
    severity: "critical",
    runbook: 'docs/runbook.md "Alert remedies"',
    summary: "devclaw is down",
    description: "no scrape for 5m",
    labels: { alertname: "devclaw is down", job: "devclaw" },
    firing_since: "2026-11-17T09:00:00Z",
  });
  assert.deepEqual(
    { id: receipts[0].id, state: receipts[0].state, outcome: receipts[0].outcome, fingerprint: receipts[0].fingerprint },
    { id: idOf(), state: "submitted", outcome: "firing", fingerprint: key },
  );
});

test("the item never carries the alert's source link, which names the tailnet host", async () => {
  await send(alert({ generatorURL: "https://box.example.ts.net:3000/alerting/grafana/abc/view" }));
  assert.ok(!JSON.stringify(calls).includes("ts.net"));
});

test("an alert's own runbook annotation is the runbook line", async () => {
  assert.equal(runbookLine(alert({ annotations: { runbook_url: "docs/runbook.md \"Logto\"" } })), 'docs/runbook.md "Logto"');
  await send(alert({ annotations: { summary: "s", runbook: 'docs/runbook.md "Ops door"' } }));
  assert.equal(JSON.parse(calls[0].flags.payload).runbook, 'docs/runbook.md "Ops door"');
});

test("a repeat adds to the same item instead of opening a second one", async () => {
  const first = await send(alert());
  const second = await send(alert());
  assert.equal(items.size, 1);
  assert.equal(items.get(idOf()).repeats, 1);
  assert.equal(first.receipts[0].id, second.receipts[0].id);
  assert.equal(second.receipts[0].outcome, "repeat");
  assert.deepEqual({ firing: app.counters.firing, repeat: app.counters.repeat }, { firing: 1, repeat: 1 });
});

test("a re-grading does not fork the item", async () => {
  await send(alert());
  await send(alert({ labels: { ...alert().labels, severity: "warning" } }));
  assert.equal(items.size, 1);
});

test("a resolve closes the open item as completed", async () => {
  await send(alert());
  const { receipts } = await send(alert({ status: "resolved", endsAt: "2026-11-17T09:45:00Z" }));
  assert.equal(items.get(idOf()).state, "completed");
  assert.deepEqual(calls.at(-1), { op: "close", id: idOf(), state: "completed", result: "resolved at 2026-11-17T09:45:00Z" });
  assert.equal(receipts[0].outcome, "resolved");
  assert.equal(app.counters.resolved, 1);
});

test("a resolve with no open item, or after the item closed, writes nothing", async () => {
  const none = await send(alert({ status: "resolved" }));
  assert.equal(none.receipts[0].state, "ignored");
  await send(alert());
  await send(alert({ status: "resolved" }));
  const again = await send(alert({ status: "resolved" }));
  assert.equal(again.receipts[0].state, "ignored");
  assert.equal(calls.filter((c) => c.op === "close").length, 1);
  assert.equal(app.counters.ignored, 2);
});

test("a firing after close reopens the item, and the store says so", async () => {
  await send(alert());
  await send(alert({ status: "resolved" }));
  const { receipts } = await send(alert());
  assert.equal(items.get(idOf()).reopens, true);
  assert.equal(items.get(idOf()).state, "submitted");
  assert.equal(receipts[0].outcome, "reopened");
  assert.equal(app.counters.reopened, 1);
});

test("one payload carries several alerts, each its own item", async () => {
  const other = alert({ labels: { alertname: "disk full", severity: "warning", mount: "/" } });
  const { receipts } = await app.handlePayload({ alerts: [alert(), other] });
  assert.equal(receipts.length, 2);
  assert.equal(items.size, 2);
});

test("a malformed payload is refused whole and writes nothing", async () => {
  const bad = [
    null,
    "text",
    {},
    { alerts: "x" },
    { alerts: [alert(), { status: "firing" }] },
    { alerts: [{ status: "firing", labels: { job: "j" } }] },
    { alerts: [{ status: "weird", labels: { alertname: "a" } }] },
    { alerts: [{ status: "firing", labels: [] }] },
  ];
  for (const payload of bad) {
    await assert.rejects(app.handlePayload(payload), (err) => err instanceof PayloadError && err.status === 400);
  }
  assert.equal(items.size, 0);
  assert.equal(calls.length, 0);
  assert.equal(app.counters.malformed, bad.length);
});

test("an empty alerts list is a valid no-op", async () => {
  assert.deepEqual(await app.handlePayload({ alerts: [] }), { receipts: [] });
});

test("a store failure surfaces so the sender retries", async () => {
  failing = true;
  await assert.rejects(send(alert()), /store down/);
  assert.equal(app.counters.errors, 1);
});

test("hostile alert text stays one clipped line in the item's fields", async () => {
  await send(alert({ annotations: { summary: "x\n--evil\u0000 <script>" + "y".repeat(2000), description: "-->" } }));
  const { flags } = calls[0];
  assert.ok(!/[\u0000-\u001f]/.test(flags.label));
  assert.ok(flags.label.length <= 400);
});
