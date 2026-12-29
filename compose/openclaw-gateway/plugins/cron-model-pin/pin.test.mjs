// Intent (LIS-641, "Pin the cron model on rows Kit makes in a chat"): a row Kit
// makes with its automations tool (action add, an agent-turn payload, no model)
// is saved on the repo's cron model, agents.defaults.model.primary in
// platform.patch.json. A row that names its model, another agent's row, any
// other action or payload kind, and any other tool are left as they are.
import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";

import plugin from "./index.js";
import { cronModel, pin } from "./pin.js";

// The repo's platform patch, the config the deploy applies to the gateway.
const PATCH = JSON.parse(readFileSync(new URL("../../platform.patch.json", import.meta.url), "utf8"));
const CRON_MODEL = PATCH.agents.defaults.model.primary;
const FIXTURE = JSON.parse(readFileSync(new URL("./fixtures/kit-follow-up-add-2026-12-28.json", import.meta.url), "utf8"));

function hook(params, { agentId = "kit", toolName = FIXTURE.toolName, config = PATCH, logs = [] } = {}) {
  let fn;
  plugin.register({
    on: (name, f) => {
      if (name === "before_tool_call") fn = f;
    },
    runtime: { config: { current: () => config } },
    logger: { info: (m) => logs.push(m), warn: (m) => logs.push(m) },
  });
  return fn({ toolName, params: structuredClone(params) }, { agentId, sessionKey: "agent:kit:telegram:direct:123456789" });
}

const job = FIXTURE.params.job;

test("Kit's 28 Dec follow-up add is saved on the cron model, every other field as Kit sent it", () => {
  const logs = [];
  const res = hook(FIXTURE.params, { logs });
  assert.deepEqual(res, { params: { job: { ...job, payload: { ...job.payload, model: CRON_MODEL } } } });
  assert.deepEqual(logs, [`cron-model-pin: set the cron model ${CRON_MODEL} on an automations add by kit`]);
});

test("the same add reaches the hook as automations or cron, with or without Claude Code's prefix", () => {
  for (const toolName of ["automations", "cron", "mcp__openclaw__cron"]) {
    assert.equal(hook(FIXTURE.params, { toolName }).params.job.payload.model, CRON_MODEL, toolName);
  }
});

test("each place OpenClaw reads the job from gets the model where it reads it", () => {
  const payload = job.payload;
  // The job as JSON text, which the tool parses: it goes back as the object.
  assert.deepEqual(pin({ action: "add", job: JSON.stringify(job) }, CRON_MODEL).params, {
    job: { ...job, payload: { ...payload, model: CRON_MODEL } },
  });
  // A job nested under data.
  assert.deepEqual(pin({ action: "add", job: { data: job } }, CRON_MODEL).params, {
    job: { data: { ...job, payload: { ...payload, model: CRON_MODEL } } },
  });
  // No job: the flat fields, of which only the payload goes back.
  const flat = { action: "add", name: job.name, schedule: job.schedule, payload };
  assert.deepEqual(pin(flat, CRON_MODEL).params, { payload: { ...payload, model: CRON_MODEL } });
  // An empty job counts as none.
  assert.deepEqual(pin({ ...flat, job: {} }, CRON_MODEL).params, { payload: { ...payload, model: CRON_MODEL } });
  // A flat message and no payload: a flat model, which the tool moves into the payload.
  assert.deepEqual(pin({ action: "add", schedule: job.schedule, message: payload.message }, CRON_MODEL).params, {
    model: CRON_MODEL,
  });
  // A payload with no kind is an agent turn when it holds a message.
  assert.deepEqual(pin({ action: "add", job: { ...job, payload: { message: payload.message } } }, CRON_MODEL).params, {
    job: { ...job, payload: { message: payload.message, model: CRON_MODEL } },
  });
});

test("a null or blank model names none, and a flat one beside the payload is the one replaced", () => {
  for (const model of [null, "", "  "]) {
    assert.deepEqual(pin({ action: "add", job: { ...job, payload: { ...job.payload, model } } }, CRON_MODEL).params, {
      job: { ...job, payload: { ...job.payload, model: CRON_MODEL } },
    });
    assert.deepEqual(pin({ action: "add", job: { ...job, model } }, CRON_MODEL).params, {
      job: { ...job, model: CRON_MODEL },
    });
  }
});

test("an add that names its model keeps it", () => {
  for (const model of ["anthropic/claude-opus-5-5", `${CRON_MODEL}@anthropic:claude-cli`]) {
    assert.equal(hook({ action: "add", job: { ...job, payload: { ...job.payload, model } } }), undefined, model);
    // A flat model beside the payload wins in OpenClaw, so it counts as named too.
    assert.equal(hook({ action: "add", job: { ...job, model } }), undefined, model);
  }
});

test("other agents, actions, payload kinds and tools are left as they are", () => {
  assert.equal(hook(FIXTURE.params, { agentId: "finance" }), undefined);
  assert.equal(hook(FIXTURE.params, { agentId: null }), undefined);
  assert.equal(hook({ action: "add", job: { ...job, agentId: "finance" } }), undefined);
  assert.equal(hook({ action: "update", jobId: "a1b2", job: { payload: job.payload } }), undefined);
  assert.equal(hook({ action: "list" }), undefined);
  assert.equal(hook({ action: "add", job: { ...job, payload: { kind: "systemEvent", text: "Reopen the follow-up." } } }), undefined);
  assert.equal(hook({ action: "add", job: { ...job, payload: { kind: "script", script: "return {fire: false};" } } }), undefined);
  assert.equal(hook(FIXTURE.params, { toolName: "exec" }), undefined);
});

test("with no cron model, or one modelPolicy.allow does not name, the add is left as it is", () => {
  const defaults = PATCH.agents.defaults;
  assert.equal(cronModel(PATCH), CRON_MODEL);
  assert.equal(cronModel({ agents: { defaults: { ...defaults, model: CRON_MODEL } } }), CRON_MODEL);
  const off = { agents: { defaults: { ...defaults, model: { primary: "anthropic/claude-haiku-4-5" } } } };
  assert.equal(cronModel(off), undefined);
  assert.equal(hook(FIXTURE.params, { config: off }), undefined);
  assert.equal(hook(FIXTURE.params, { config: {} }), undefined);
});

test("a fault in the hook lets the call through as it was", () => {
  let fn;
  plugin.register({
    on: (name, f) => {
      if (name === "before_tool_call") fn = f;
    },
    runtime: {
      config: {
        current: () => {
          throw new Error("config unreadable");
        },
      },
    },
    logger: { info() {}, warn() {} },
  });
  assert.equal(fn({ toolName: "automations", params: FIXTURE.params }, { agentId: "kit" }), undefined);
});

test("a job shape OpenClaw repairs first, or a job that is not an object, is left as it is", () => {
  assert.equal(pin({ action: "add", "payload.message": job.payload.message, schedule: job.schedule }, CRON_MODEL).why, "its job has a key OpenClaw repairs first");
  assert.equal(pin({ action: "add", job: { ...job, " payload": job.payload, payload: undefined } }, CRON_MODEL).why, "its job has a key OpenClaw repairs first");
  assert.equal(pin({ action: "add", job: "not json" }, CRON_MODEL).why, "its job is text that is not JSON");
  assert.equal(pin({ action: "add", job: 5 }, CRON_MODEL).why, "its job is not an object");
});
