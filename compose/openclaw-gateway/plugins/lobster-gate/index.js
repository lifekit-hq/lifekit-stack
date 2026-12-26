// lobster-gate - the Lobster tool runs only as the digest workflow of agent kit
// (docs/runbook.md, "Lobster gate").
//
// after_tool_call remembers each resume token a Lobster result carries, with its
// agent and session; before_tool_call refuses every lobster call that gate.js
// does not allow. Nothing is written to disk, so a gateway restart forgets the
// tokens and a paused run must be started again.
//
// The host blocks a call whose before_tool_call handler throws or times out, so
// a fault on a Lobster call refuses it. Every other tool returns before any work
// that could fail: a bug here must never stop the fleet's other calls.

import { Gate, isLobsterTool, refusal, resumeTokens } from "./gate.js";

function register(api) {
  const gate = new Gate();
  const log = (msg) => api.logger?.info?.(`lobster-gate: ${msg}`);

  api.on("after_tool_call", (event, ctx) => {
    try {
      if (!isLobsterTool(event?.toolName) || event?.error) return;
      const n = gate.record(ctx?.agentId, ctx?.sessionKey, resumeTokens(event.result));
      if (n > 0) log(`kept ${n} resume token(s) for agent ${ctx.agentId}`);
    } catch (err) {
      api.logger?.warn?.(`lobster-gate: could not read a Lobster result: ${String(err)}`);
    }
  });

  api.on("before_tool_call", (event, ctx) => {
    try {
      if (!isLobsterTool(event?.toolName)) return undefined;
    } catch {
      return undefined;
    }
    try {
      const d = gate.decide(ctx?.agentId, ctx?.sessionKey, event?.params);
      log(`${d.allow ? "allowed" : "refused"} a ${event?.params?.action ?? "unknown"} call by agent ${ctx?.agentId ?? "unknown"}`);
      return d.allow ? undefined : { block: true, blockReason: d.reason };
    } catch (err) {
      api.logger?.warn?.(`lobster-gate: check failed on a Lobster call: ${String(err)}`);
      return { block: true, blockReason: refusal("the gate could not check it") };
    }
  });
}

export default {
  id: "lobster-gate",
  name: "Lobster gate",
  description: "Lets only Kit run the listed Lobster workflow files, and resume only a run its own session started",
  register,
};
