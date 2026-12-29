// mail-gate - no mail leaves through the Google Workspace connector without the
// owner's Send answer (docs/runbook.md, "Mail gate").
//
// after_tool_call watches OpenClaw's ask_user: a question the owner answered
// with Send is remembered, with the addresses its text names, for one hour in
// that agent session; so is an Add answer, with the question text. before_tool_call
// refuses every send_gmail_message to an address off the trusted list, and every
// manage_event, from any agent and any MCP server, that no such answer covers
// (gate.js decides; mail to a trusted address needs no answer). It also refuses an
// ask_user call whose Decide question names a mail address or a ledger id; a
// Send or Add answer to that question is never remembered.
// Nothing is written to disk, so a gateway restart forgets earlier answers.
//
// The host blocks a call whose before_tool_call handler throws or times out, so
// a fault on a send or a calendar write refuses it. A fault on an ask_user check
// lets the question through: its Decide answer is never kept, so the mail stays
// held either way. Every other tool returns before any work that
// could fail: a bug here must never stop the fleet's other calls.

import fs from "node:fs";
import path from "node:path";
import {
  addAnswers,
  calendarRefusal,
  decideAsk,
  Gate,
  isAskTool,
  isCalendarTool,
  isSendTool,
  refusal,
  sendAnswers,
  trustedSet,
} from "./gate.js";

// The trusted list is host state the owner keeps in the OpenClaw state folder (the
// gateway's /home/node/.openclaw, which the nightly backup holds): one address per
// line. Missing, it trusts nothing, so every send asks. Any other read error throws,
// and the send is refused.
export function trustedFile(env = process.env) {
  const state = env.OPENCLAW_STATE_DIR || "/home/node/.openclaw";
  return env.MAIL_GATE_TRUSTED_RECIPIENTS || path.join(state, "mail-gate-trusted.txt");
}

function readTrusted() {
  try {
    return trustedSet(fs.readFileSync(trustedFile(), "utf8"));
  } catch (err) {
    if (err?.code === "ENOENT") return new Set();
    throw err;
  }
}

function register(api) {
  const gate = new Gate(() => Date.now(), readTrusted);
  const log = (msg) => api.logger?.info?.(`mail-gate: ${msg}`);

  api.on("after_tool_call", (event, ctx) => {
    try {
      if (!isAskTool(event?.toolName) || event?.error) return;
      const n = gate.record(ctx?.agentId, ctx?.sessionKey, sendAnswers(event.params, event.result));
      if (n > 0) log(`kept ${n} Send answer(s) for agent ${ctx.agentId}`);
      const m = gate.recordAdds(ctx?.agentId, ctx?.sessionKey, addAnswers(event.params, event.result));
      if (m > 0) log(`kept ${m} Add answer(s) for agent ${ctx.agentId}`);
    } catch (err) {
      api.logger?.warn?.(`mail-gate: could not read an ask_user answer: ${String(err)}`);
    }
  });

  api.on("before_tool_call", (event, ctx) => {
    let send = false;
    let event_ = false;
    let ask = false;
    try {
      send = isSendTool(event?.toolName);
      event_ = !send && isCalendarTool(event?.toolName);
      ask = !send && !event_ && isAskTool(event?.toolName);
    } catch {
      return undefined;
    }
    if (ask) {
      try {
        const d = decideAsk(event?.params);
        if (!d.allow) log(`refused a Decide question by agent ${ctx?.agentId ?? "unknown"}`);
        return d.allow ? undefined : { block: true, blockReason: d.reason };
      } catch (err) {
        api.logger?.warn?.(`mail-gate: could not check an ask_user question: ${String(err)}`);
        return undefined;
      }
    }
    if (event_) {
      try {
        const d = gate.decideEvent(ctx?.agentId, ctx?.sessionKey, event?.params);
        log(`${d.allow ? "allowed" : "refused"} a calendar write by agent ${ctx?.agentId ?? "unknown"}`);
        return d.allow ? undefined : { block: true, blockReason: d.reason };
      } catch (err) {
        api.logger?.warn?.(`mail-gate: check failed on a calendar write: ${String(err)}`);
        return { block: true, blockReason: calendarRefusal("the gate could not check it") };
      }
    }
    if (!send) return undefined;
    try {
      const d = gate.decide(ctx?.agentId, ctx?.sessionKey, event?.params);
      log(`${d.allow ? "allowed" : "refused"} a send by agent ${ctx?.agentId ?? "unknown"}`);
      return d.allow ? undefined : { block: true, blockReason: d.reason };
    } catch (err) {
      api.logger?.warn?.(`mail-gate: check failed on a send: ${String(err)}`);
      return { block: true, blockReason: refusal("the gate could not check it") };
    }
  });
}

export default {
  id: "mail-gate",
  name: "Mail gate",
  description: "Refuses every Gmail send and every calendar write that the owner did not answer Send or Add to on an ask naming it",
  register,
};
