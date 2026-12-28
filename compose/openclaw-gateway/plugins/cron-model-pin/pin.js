// The cron model pin, kept apart from the gateway so it can be tested alone
// (index.js wires it to before_tool_call; docs/runbook.md, "Cron model pin").
//
// A row an agent saves with its automations tool and no model runs on the model
// OpenClaw 2026.12.14 picks at run time (resolveCronModelSelection): the target
// session's /model override, else the subagent model
// (agents.defaults.subagents.model), else the agent's own model, which is Opus
// for Kit. An operator `cron edit --model` afterwards drops the requester the
// conversation granted the row, so the model has to be on the row when it is
// saved. This rule rewrites the add call to carry it.
//
// The job is read where OpenClaw 2026.12.14's automations tool reads it
// (readCronToolJob in src/agents/tools/cron-tool-canonicalize.ts): `job`, an
// object or the JSON text of one, holding a nested `data` or `job` object or
// the fields themselves; with no `job`, or an empty one, the flat top-level
// fields. A flat payload field (`message`, `model`, ...) beside `payload` wins
// over the payload's own, and a payload with no kind takes one from its fields.
// A shape this rule does not read is left as it is: the row is then saved with
// no model, which the cron check lists as a note.

// The agents of the cron check's cron_model_agents rule
// (scripts/cron/manifest.yaml); test_cron_model_pin.py keeps the two equal.
export const PINNED_AGENTS = ["kit"];

const PAYLOAD_KINDS = new Set(["systemEvent", "agentTurn", "script", "command"]);
// OpenClaw's CRON_FLAT_PAYLOAD_KEYS: fields it moves from the job into its payload.
const FLAT_PAYLOAD_KEYS = [
  "message",
  "text",
  "script",
  "model",
  "fallbacks",
  "toolsAllow",
  "thinking",
  "timeoutSeconds",
  "toolBudget",
  "lightContext",
  "includeReasoning",
  "skipIfScratchEmpty",
  "allowUnsafeExternalContent",
];

const isRecord = (v) => v !== null && typeof v === "object" && !Array.isArray(v);
const filled = (v) => typeof v === "string" && v.trim() !== "";

// Claude Code names a gateway tool mcp__openclaw__<name>; the gateway's hooks
// see <name>. OpenClaw answers to both automations and its older name cron.
export function isAutomationsTool(toolName) {
  const raw = String(toolName ?? "").trim();
  const name = raw.startsWith("mcp__openclaw__") ? raw.slice("mcp__openclaw__".length) : raw;
  return name === "automations" || name === "cron";
}

export function isPinnedAgent(agentId) {
  return PINNED_AGENTS.includes(String(agentId ?? ""));
}

// The cron model: agents.defaults.model.primary of the live config, which the
// deploy sets from compose/openclaw-gateway/platform.patch.json, and only when
// agents.defaults.modelPolicy.allow names it, as scripts/lib/cron-model.sh
// requires. Undefined when the config names none.
export function cronModel(config) {
  const defaults = config?.agents?.defaults;
  const model = typeof defaults?.model === "string" ? defaults.model : defaults?.model?.primary;
  if (!filled(model)) return undefined;
  const allow = defaults?.modelPolicy?.allow;
  if (Array.isArray(allow) && !allow.includes(model.trim())) return undefined;
  return model.trim();
}

// OpenClaw's canonicalizeCronToolPayload, reduced to the kind it settles on.
function payloadKind(job) {
  const payload = isRecord(job.payload) ? { ...job.payload } : {};
  for (const key of FLAT_PAYLOAD_KEYS) if (job[key] !== undefined) payload[key] = job[key];
  if (PAYLOAD_KINDS.has(payload.kind)) return payload.kind;
  if (PAYLOAD_KINDS.has(job.kind)) return job.kind;
  if (filled(payload.script)) return "script";
  if (
    filled(payload.message) ||
    filled(payload.model) ||
    payload.model === null ||
    filled(payload.thinking) ||
    (typeof payload.timeoutSeconds === "number" && filled(payload.text)) ||
    typeof payload.lightContext === "boolean" ||
    typeof payload.includeReasoning === "boolean" ||
    typeof payload.skipIfScratchEmpty === "boolean" ||
    typeof payload.allowUnsafeExternalContent === "boolean" ||
    (payload.fallbacks !== undefined &&
      (payload.fallbacks === null || (Array.isArray(payload.fallbacks) && payload.fallbacks.every((f) => typeof f === "string"))))
  ) {
    return "agentTurn";
  }
  return filled(payload.text) ? "systemEvent" : undefined;
}

// The model the job names: a flat model beside the payload wins, as OpenClaw
// moves it into the payload. null and blank name none (an add drops a null).
function namedModel(job) {
  const model = job.model !== undefined ? job.model : isRecord(job.payload) ? job.payload.model : undefined;
  if (model === undefined || model === null) return undefined;
  return typeof model === "string" && model.trim() === "" ? undefined : model;
}

// Keys OpenClaw repairs before it reads them (padded, dotted or run together);
// a job holding one is left as it is.
function repairedKey(key) {
  return key !== key.trim() || key.includes(".") || key === "namePayload" || key === "scheduleKind";
}

// Where the add call holds its job: {job, place(changedJob) -> the top-level
// params to return}, or {why} when it is not a shape this rule reads.
function locate(params) {
  let job = params.job;
  if (typeof job === "string") {
    try {
      job = JSON.parse(job);
    } catch {
      return { why: "its job is text that is not JSON" };
    }
    if (!isRecord(job)) return { why: "its job is text that is not an object" };
  }
  if (isRecord(job) && Object.keys(job).length > 0) {
    if (isRecord(job.data)) return { job: job.data, place: (data) => ({ job: { ...job, data } }) };
    if (isRecord(job.job)) return { job: job.job, place: (inner) => ({ job: { ...job, job: inner } }) };
    return { job, place: (changed) => ({ job: changed }) };
  }
  if (job !== undefined && job !== null && !isRecord(job)) return { why: "its job is not an object" };
  // The flat fields: only the keys this rule changes go back, since the host
  // merges a hook's params over the call's top-level keys.
  return {
    job: params,
    place: (changed) => {
      const out = {};
      for (const key of ["model", "payload"]) if (changed[key] !== params[key]) out[key] = changed[key];
      return out;
    },
  };
}

// The add call's params with the cron model set where OpenClaw reads the
// job's model, as {params} holding only the top-level keys that change, or
// {why} when the call is left as it is. `agents` are the agents whose rows the
// rule pins: a job that names another agent is left.
export function pin(params, model, agents = PINNED_AGENTS) {
  if (!isRecord(params) || params.action !== "add") return { why: "it is not an add" };
  if (!filled(model)) return { why: "no cron model is configured" };
  const found = locate(params);
  if (found.why) return { why: found.why };
  const { job, place } = found;
  if (Object.keys(job).some(repairedKey)) return { why: "its job has a key OpenClaw repairs first" };
  if (filled(job.agentId) && !agents.includes(job.agentId.trim())) return { why: "its job is for another agent" };
  if (payloadKind(job) !== "agentTurn") return { why: "its payload is not an agent turn" };
  if (namedModel(job) !== undefined) return { why: "its job names a model" };
  let changed;
  if (job.model !== undefined || !isRecord(job.payload)) changed = { ...job, model };
  else changed = { ...job, payload: { ...job.payload, model } };
  return { params: place(changed) };
}
