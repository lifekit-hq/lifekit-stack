// What the relay sends to the error tracker. Source: plan LIS-295, part stack-report -
// names, places and the release leave; message values never do. The SDK runs for real
// against a local server that answers as the tracker's ingest does, so these read the
// bytes that would leave the box. Needs `npm ci` (the SDK) beside this file.
import assert from "node:assert/strict";
import { createServer } from "node:http";
import { gunzipSync } from "node:zlib";
import { after, before, test } from "node:test";

import { createApp } from "../app.js";
import { initReporter, scrub } from "../report.js";

const RELEASE = "6808758448a4e4342ae267bf86c25cc354e4fb0a";
// A message body of the kind the relay carries to the owner's Telegram.
const BODY = "Your GP appointment is on 3 March, account 4400-1234-5678";

const received = [];
let ingest;
let dsn;
let reporter;

before(async () => {
  ingest = createServer((req, res) => {
    const chunks = [];
    req.on("data", (c) => chunks.push(c));
    req.on("end", () => {
      let raw = Buffer.concat(chunks);
      if (req.headers["content-encoding"] === "gzip") raw = gunzipSync(raw);
      received.push(raw.toString("utf8"));
      res.end("{}");
    });
  });
  await new Promise((resolve) => ingest.listen(0, "127.0.0.1", resolve));
  dsn = `http://key@127.0.0.1:${ingest.address().port}/7`;
  reporter = await initReporter("notify-relay", { dsn, release: RELEASE });
});

after(() => new Promise((resolve) => ingest.close(resolve)));

function events() {
  return received.flatMap((envelope) => {
    const lines = envelope.split("\n");
    const out = [];
    for (let i = 1; i + 1 < lines.length; i += 2) {
      if (JSON.parse(lines[i]).type === "event") out.push(JSON.parse(lines[i + 1]));
    }
    return out;
  });
}

test("without a DSN nothing starts", async () => {
  assert.equal(await initReporter("notify-relay", { dsn: "" }), undefined);
});

test("an exception the handler did not catch arrives with its release and no message", async () => {
  // A deliberate defect: the logger throws on the first invalid-envelope line, which
  // the route does not guard, so the request handler's catch-all sees it.
  let broken = true;
  const log = (level, msg) => {
    if (broken && msg === "/notify invalid envelope") {
      broken = false;
      throw new TypeError(`cannot log ${BODY}`);
    }
  };
  const app = createApp({
    token: "123456:test-token",
    chat: "424242",
    transport: async () => ({ ok: true, status: 200, json: async () => ({ ok: true }) }),
    log,
    onError: reporter.onError,
  });
  const server = createServer(app.requestListener);
  await new Promise((resolve) => server.listen(0, "127.0.0.1", resolve));
  const res = await fetch(`http://127.0.0.1:${server.address().port}/notify`, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: "null",
  });
  await new Promise((resolve) => server.close(resolve));
  await reporter.flush();

  assert.equal(res.status, 500);
  const [event] = events();
  assert.equal(events().length, 1);
  assert.ok(!received.join("").includes("GP appointment"));
  assert.equal(event.release, RELEASE);
  assert.equal(event.server_name, "notify-relay");
  assert.equal(event.exception.values[0].type, "TypeError");
  assert.equal(event.exception.values[0].value, "");
});

test("the self-test is one deliberate exception under one fingerprint", async () => {
  const seen = events().length;
  await reporter.selfTest();
  await reporter.selfTest();
  const [first, second] = events().slice(seen);
  assert.deepEqual(first.fingerprint, ["errors-selftest", "notify-relay"]);
  assert.deepEqual(second.fingerprint, first.fingerprint);
  assert.equal(first.exception.values[0].type, "SelfTestError");
});

test("scrub drops the message, request, user and other contexts", () => {
  const out = scrub({
    request: { data: BODY, headers: { authorization: "Bearer x" } },
    user: { ip_address: "203.0.113.7" },
    breadcrumbs: [{ message: BODY }],
    extra: { note: BODY },
    contexts: { runtime: { name: "node" }, trace: { x: 1 } },
    exception: {
      values: [
        {
          type: "Error",
          value: BODY,
          stacktrace: { frames: [{ function: "f", lineno: 3, vars: { body: BODY } }] },
        },
      ],
    },
  });
  assert.ok(!JSON.stringify(out).includes(BODY));
  assert.deepEqual(out.contexts, { runtime: { name: "node" } });
  assert.deepEqual(out.exception.values[0].stacktrace.frames, [{ function: "f", lineno: 3 }]);
});
