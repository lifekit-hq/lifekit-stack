// Route tests: the relay's outbound HTTP is injected, so every assertion is
// on the request object the relay hands to its transport. Nothing here
// reaches the network.
import assert from "node:assert/strict";
import { createServer } from "node:http";
import { after, before, beforeEach, test } from "node:test";

import { createApp } from "../app.js";
import { MAX_MSG_CHARS, render } from "../render.js";

const TOKEN = "123456:test-token";
const CHAT = "424242";

let calls = [];
let server;
let origin;

const transport = async (request) => {
  calls.push(request);
  return {
    ok: true,
    status: 200,
    json: async () => ({ ok: true, result: { message_id: calls.length } }),
  };
};

before(async () => {
  const app = createApp({ token: TOKEN, chat: CHAT, transport, log: () => {} });
  server = createServer(app.requestListener);
  await new Promise((resolve) => server.listen(0, "127.0.0.1", resolve));
  origin = `http://127.0.0.1:${server.address().port}`;
});

after(() => new Promise((resolve) => server.close(resolve)));

beforeEach(() => {
  calls = [];
});

async function post(path, body) {
  const res = await fetch(`${origin}${path}`, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: typeof body === "string" ? body : JSON.stringify(body),
  });
  return { status: res.status, body: await res.json() };
}

function sent(call) {
  assert.equal(call.method, "POST");
  assert.equal(call.url, `https://api.telegram.org/bot${TOKEN}/sendMessage`);
  assert.equal(call.headers["content-type"], "application/json");
  return JSON.parse(call.body);
}

const envelope = {
  level: "wait",
  source: "devclaw",
  subject: "issue-819",
  headline: "needs a decision",
  body: "Which hosts count as private?",
  action: "decide(issue-819, artifactory)",
};

test("POST /notify: a valid envelope makes exactly one HTML sendMessage call", async () => {
  const { status, body } = await post("/notify", envelope);
  assert.equal(status, 200);
  assert.deepEqual(body, { ok: true });
  assert.equal(calls.length, 1);
  const payload = sent(calls[0]);
  assert.equal(payload.parse_mode, "HTML");
  assert.equal(payload.chat_id, CHAT);
  assert.equal(payload.text, render(envelope));
  assert.equal(
    payload.text,
    [
      "🟡 <b>devclaw</b> · <b>issue-819</b> — needs a decision",
      "Which hosts count as private?",
      "→ <code>decide(issue-819, artifactory)</code>",
    ].join("\n"),
  );
});

for (const field of ["level", "source", "subject", "headline"]) {
  test(`POST /notify: missing '${field}' is a 400 and zero outbound calls`, async () => {
    const { [field]: _dropped, ...partial } = envelope;
    const { status, body } = await post("/notify", partial);
    assert.equal(status, 400);
    assert.equal(body.error, `missing '${field}'`);
    assert.equal(calls.length, 0);
  });
}

test("POST /notify: an unknown level is a 400 and zero outbound calls", async () => {
  const { status, body } = await post("/notify", { ...envelope, level: "urgent" });
  assert.equal(status, 400);
  assert.match(body.error, /unknown level 'urgent'/);
  assert.equal(calls.length, 0);
});

for (const [field, overrides] of [
  ["action", { action: "a".repeat(5000) }],
  ["headline", { headline: "h".repeat(5000) }],
]) {
  test(`POST /notify: an over-long ${field} is a 400 and zero outbound calls`, async () => {
    const { status, body } = await post("/notify", { ...envelope, ...overrides });
    assert.equal(status, 400);
    assert.match(body.error, new RegExp(`^'${field}' is 5000 characters escaped; limit \\d+$`));
    assert.equal(calls.length, 0);
  });
}

test("POST /notify: malformed JSON is a 400 and zero outbound calls", async () => {
  const { status } = await post("/notify", "{not json");
  assert.equal(status, 400);
  assert.equal(calls.length, 0);
});

test("unknown routes are 404 with zero outbound calls", async () => {
  const res = await fetch(`${origin}/nope`, { method: "POST", body: "{}" });
  assert.equal(res.status, 404);
  assert.equal(calls.length, 0);
});

test("GET /health needs no transport; /metrics counts routes by fixed label", async () => {
  const health = await fetch(`${origin}/health`);
  assert.equal(health.status, 200);
  const metrics = await (await fetch(`${origin}/metrics`)).text();
  assert.match(metrics, /notify_relay_requests_total\{route="\/notify",code="200"\} 1/);
  assert.match(metrics, /notify_relay_requests_total\{route="other",code="404"\} 1/);
  assert.match(metrics, /notify_relay_telegram_sends_total\{outcome="ok"\} \d+/);
  assert.match(metrics, /^notify_relay_build_info 1$/m);
  assert.equal(calls.length, 0);
});

test("GET /metrics answers with a transport that throws on any call, under a different token, and never echoes it", async () => {
  // createApp requires a token, so "no token" cannot be built. Instead the
  // app gets a token nothing else uses and a transport that fails on any
  // call: /metrics must succeed and must not touch either.
  const otherToken = "999999:unused-token";
  let transportCalls = 0;
  const strict = async () => {
    transportCalls += 1;
    throw new Error("transport must not be called by /metrics");
  };
  const app = createApp({ token: otherToken, chat: CHAT, transport: strict, log: () => {} });
  const srv = createServer(app.requestListener);
  await new Promise((resolve) => srv.listen(0, "127.0.0.1", resolve));
  try {
    const res = await fetch(`http://127.0.0.1:${srv.address().port}/metrics`);
    assert.equal(res.status, 200);
    assert.equal(res.headers.get("content-type"), "text/plain; version=0.0.4; charset=utf-8");
    const text = await res.text();
    assert.doesNotMatch(text, /unused-token/);
    assert.equal(transportCalls, 0);
  } finally {
    await new Promise((resolve) => srv.close(resolve));
  }
});

test("GET /ready probes getMe through the transport and caches the answer", async () => {
  const first = await fetch(`${origin}/ready`);
  assert.equal(first.status, 200);
  assert.equal(calls.length, 1);
  assert.equal(calls[0].method, "GET");
  assert.equal(calls[0].url, `https://api.telegram.org/bot${TOKEN}/getMe`);
  await fetch(`${origin}/ready`);
  assert.equal(calls.length, 1);
});

test("a Telegram error is a 502 and counts as a failed send; a success counts as ok — /metrics splits the two outcomes", async () => {
  let fail = true;
  const flaky = async () => {
    if (fail) {
      return {
        ok: false,
        status: 400,
        json: async () => ({ ok: false, description: "Bad Request: can't parse entities" }),
      };
    }
    return { ok: true, status: 200, json: async () => ({ ok: true, result: { message_id: 1 } }) };
  };
  const app = createApp({ token: TOKEN, chat: CHAT, transport: flaky, log: () => {} });
  const srv = createServer(app.requestListener);
  await new Promise((resolve) => srv.listen(0, "127.0.0.1", resolve));
  const localOrigin = `http://127.0.0.1:${srv.address().port}`;
  try {
    const failRes = await fetch(`${localOrigin}/notify`, {
      method: "POST",
      body: JSON.stringify(envelope),
    });
    assert.equal(failRes.status, 502);
    assert.match((await failRes.json()).error, /Telegram API 400/);

    let metrics = await (await fetch(`${localOrigin}/metrics`)).text();
    assert.match(metrics, /notify_relay_telegram_sends_total\{outcome="ok"\} 0/);
    assert.match(metrics, /notify_relay_telegram_sends_total\{outcome="error"\} 1/);

    fail = false;
    const okRes = await fetch(`${localOrigin}/notify`, {
      method: "POST",
      body: JSON.stringify(envelope),
    });
    assert.equal(okRes.status, 200);

    metrics = await (await fetch(`${localOrigin}/metrics`)).text();
    assert.match(metrics, /notify_relay_telegram_sends_total\{outcome="ok"\} 1/);
    assert.match(metrics, /notify_relay_telegram_sends_total\{outcome="error"\} 1/);
  } finally {
    await new Promise((resolve) => srv.close(resolve));
  }
});

test("POST /devclaw, POST /text and the retired /decision routes are 404 with zero outbound calls", async () => {
  for (const path of ["/devclaw", "/devclaw/callback?task=1", "/text", "/decision", "/decision/clear"]) {
    const res = await fetch(`${origin}${path}`, {
      method: "POST",
      body: JSON.stringify({ text: "x", task_id: "abc", status: "done" }),
    });
    assert.equal(res.status, 404, path);
  }
  assert.equal(calls.length, 0);
});
