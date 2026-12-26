// Intent: the captain asked that Lobster run only for agent kit and only the
// listed workflow files, with resume only by the full token issued to the same
// agent and session within 15 minutes, never an approvalId, and that unknown
// actions and any error block (task "Run Kit's needs-you digest as one Lobster
// workflow behind a gate", from LIS-502's trial).
import assert from "node:assert/strict";
import test from "node:test";

import plugin from "./index.js";
import { Gate, resumeTokens, TOKEN_TTL_MS, WORKFLOW_FILES } from "./gate.js";

const FILE = [...WORKFLOW_FILES][0];
const SESSION = "agent:kit:main";

// The needs_input envelope @openclaw/lobster 2026.12.14 returned for the
// workflow's input step (run on the real Lobster runner), as the tool's result.
const TOKEN =
  "eyJwcm90b2NvbFZlcnNpb24iOjEsInYiOjEsImtpbmQiOiJ3b3JrZmxvdy1maWxlIiwic3RhdGVLZXkiOiJ3b3JrZmxvd19yZXN1bWVfZjczMTM3NTctMTNiNS00ZWZkLTg0MWYtMWQ4NTQ3NjFhMGE2In0";
const envelope = {
  protocolVersion: 1,
  ok: true,
  status: "needs_input",
  output: [],
  requiresApproval: null,
  requiresInput: { type: "input_request", prompt: "List the objects", subject: {}, resumeToken: TOKEN },
};
const result = { content: [{ type: "text", text: JSON.stringify(envelope) }], details: envelope };

function clock() {
  const c = { t: 1_000_000, now: () => c.t };
  return c;
}

function issued(c = clock(), agent = "kit", session = SESSION) {
  const gate = new Gate(c.now);
  gate.record(agent, session, resumeTokens(result));
  return gate;
}

const run = (extra = {}) => ({ action: "run", pipeline: FILE, ...extra });
const resume = (extra = {}) => ({ action: "resume", token: TOKEN, responseJson: '{"replies":[]}', ...extra });

test("the listed workflow file runs for kit, with or without the reader's job id", () => {
  const gate = new Gate();
  assert.equal(gate.decide("kit", SESSION, run()).allow, true);
  assert.equal(gate.decide("kit", SESSION, run({ argsJson: '{"reader":"7f3c-91ab"}' })).allow, true);
});

test("other agents are refused", () => {
  const gate = new Gate();
  for (const agent of ["finance", "main", undefined]) {
    assert.equal(gate.decide(agent, SESSION, run()).allow, false, String(agent));
  }
});

test("an inline pipeline, another file and a cwd are refused", () => {
  const gate = new Gate();
  const refused = [
    run({ pipeline: "exec --shell 'id'" }),
    run({ pipeline: `${FILE} | exec --shell 'id'` }),
    run({ pipeline: "/home/node/.openclaw/agents/kit/workspace/evil.lobster" }),
    run({ pipeline: "needs-you-digest.lobster" }),
    run({ pipeline: ` ${FILE}` }),
    run({ pipeline: `${FILE}/../../../tmp/x.lobster` }),
    run({ pipeline: undefined }),
    run({ cwd: "." }),
    run({ cwd: "" }),
    run({ approvalId: "ab12cd34" }),
    run({ token: TOKEN }),
  ];
  for (const p of refused) assert.equal(gate.decide("kit", SESSION, p).allow, false, JSON.stringify(p));
});

test("argsJson may hold only the reader's job id", () => {
  const gate = new Gate();
  for (const argsJson of ['{"reader":"a b"}', '{"reader":"x$(id)"}', '{"other":"x"}', "[]", "not json", '{"reader":1}', 5]) {
    assert.equal(gate.decide("kit", SESSION, run({ argsJson })).allow, false, String(argsJson));
  }
});

test("a run needs a session", () => {
  assert.equal(new Gate().decide("kit", undefined, run()).allow, false);
});

test("timeoutMs and maxStdoutBytes must be positive whole numbers, the timeout at most 120 s", () => {
  const gate = new Gate();
  assert.equal(gate.decide("kit", SESSION, run({ timeoutMs: 60_000 })).allow, true);
  for (const bad of [{ timeoutMs: 600_000 }, { timeoutMs: -1 }, { timeoutMs: "9" }, { maxStdoutBytes: 0 }]) {
    assert.equal(gate.decide("kit", SESSION, run(bad)).allow, false, JSON.stringify(bad));
  }
});

test("unknown actions are refused", () => {
  const gate = issued();
  for (const action of ["list", "approve", "RUN", "", undefined, 3]) {
    assert.equal(gate.decide("kit", SESSION, { action, pipeline: FILE, token: TOKEN }).allow, false, String(action));
    assert.equal(gate.decide("kit", SESSION, { action, token: TOKEN, responseJson: "{}" }).allow, false, String(action));
  }
  assert.equal(gate.decide("kit", SESSION, null).allow, false);
  assert.equal(gate.decide("kit", SESSION, "run").allow, false);
});

test("the starting session resumes with the full token and an answer", () => {
  const gate = issued();
  assert.equal(gate.decide("kit", SESSION, resume()).allow, true);
  assert.equal(gate.decide("kit", SESSION, { action: "resume", token: TOKEN, cancel: true }).allow, true);
});

test("a token never issued, a token cut short and an approvalId are refused", () => {
  const gate = issued();
  const refused = [
    resume({ token: TOKEN.slice(0, 8) }),
    resume({ token: "ab12cd34" }),
    resume({ token: undefined }),
    { action: "resume", approvalId: "ab12cd34", responseJson: "{}" },
    resume({ approvalId: "ab12cd34" }),
    resume({ approve: true, responseJson: undefined }),
  ];
  for (const p of refused) assert.equal(gate.decide("kit", SESSION, p).allow, false, JSON.stringify(p));
  assert.equal(new Gate().decide("kit", SESSION, resume()).allow, false);
});

test("a token issued to another session or agent is refused", () => {
  const gate = issued();
  assert.equal(gate.decide("kit", "agent:kit:telegram:direct:1", resume()).allow, false);
  assert.equal(gate.decide("finance", SESSION, resume()).allow, false);
  assert.equal(issued(clock(), "finance").decide("finance", SESSION, resume()).allow, false);
});

test("a token is good for 15 minutes and not a millisecond longer", () => {
  const c = clock();
  const gate = issued(c);
  c.t += TOKEN_TTL_MS;
  assert.equal(gate.decide("kit", SESSION, resume()).allow, true);
  c.t += 1;
  assert.equal(gate.decide("kit", SESSION, resume()).allow, false);
});

test("a resume carries exactly one of responseJson or cancel", () => {
  const gate = issued();
  assert.equal(gate.decide("kit", SESSION, resume({ cancel: true })).allow, false);
  assert.equal(gate.decide("kit", SESSION, { action: "resume", token: TOKEN }).allow, false);
  assert.equal(gate.decide("kit", SESSION, { action: "resume", token: TOKEN, cancel: false }).allow, false);
  assert.equal(gate.decide("kit", SESSION, resume({ responseJson: "x".repeat(100_001) })).allow, false);
  assert.equal(gate.decide("kit", SESSION, resume({ cwd: "." })).allow, false);
});

test("resumeTokens reads the details envelope, the text content and an approval token", () => {
  assert.deepEqual(resumeTokens(result), [TOKEN]);
  assert.deepEqual(resumeTokens({ content: result.content }), [TOKEN]);
  const approval = { details: { requiresApproval: { prompt: "ok?", resumeToken: "AAA" }, requiresInput: null } };
  assert.deepEqual(resumeTokens(approval), ["AAA"]);
  assert.deepEqual(resumeTokens({ details: { status: "ok", output: [] } }), []);
  assert.deepEqual(resumeTokens(undefined), []);
});

function load() {
  const hooks = {};
  const logs = [];
  plugin.register({
    on: (name, fn) => (hooks[name] = fn),
    logger: { info: (m) => logs.push(m), warn: (m) => logs.push(m) },
  });
  return { hooks, logs };
}

test("the hooks keep a token from a Lobster result and let that session resume with it", () => {
  const { hooks } = load();
  const ctx = { agentId: "kit", sessionKey: SESSION };
  hooks.after_tool_call({ toolName: "lobster", result }, ctx);
  assert.equal(hooks.before_tool_call({ toolName: "lobster", params: resume() }, ctx), undefined);
  const other = { agentId: "kit", sessionKey: "agent:kit:telegram:direct:1" };
  assert.equal(hooks.before_tool_call({ toolName: "lobster", params: resume() }, other).block, true);
});

test("a failed Lobster call keeps no token", () => {
  const { hooks } = load();
  const ctx = { agentId: "kit", sessionKey: SESSION };
  hooks.after_tool_call({ toolName: "lobster", result, error: "boom" }, ctx);
  assert.equal(hooks.before_tool_call({ toolName: "lobster", params: resume() }, ctx).block, true);
});

test("the gateway's spelling of the tool name is gated too", () => {
  const { hooks } = load();
  const ctx = { agentId: "finance", sessionKey: SESSION };
  assert.equal(hooks.before_tool_call({ toolName: "mcp__openclaw__lobster", params: run() }, ctx).block, true);
});

test("any error in the check blocks the call", () => {
  const { hooks } = load();
  const params = {
    get action() {
      throw new Error("boom");
    },
  };
  const d = hooks.before_tool_call({ toolName: "lobster", params }, { agentId: "kit", sessionKey: SESSION });
  assert.equal(d.block, true);
  assert.match(d.blockReason, /could not check it/);
});

test("every other tool passes without a decision", () => {
  const { hooks } = load();
  assert.equal(hooks.before_tool_call({ toolName: "exec", params: { command: "ls" } }, { agentId: "finance" }), undefined);
  assert.equal(hooks.before_tool_call(undefined, undefined), undefined);
});
