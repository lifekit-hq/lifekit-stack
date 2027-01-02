// mail-gate - no mail leaves through the Google Workspace connector without the
// owner's yes (docs/runbook.md, "Mail gate").
//
// before_tool_call holds every send_gmail_message to an address off the trusted list,
// or with an attachment, from any agent and any MCP server, on OpenClaw's plugin
// approval (requireApproval, allow-once or deny), built from the send's real to, cc
// and bcc; an allow-once is remembered, with those addresses, for one hour in that
// agent session. It refuses every manage_event that no Add answer covers: after_tool_call
// watches OpenClaw's ask_user, and an Add answer is remembered with the question text
// (gate.js decides; mail to a trusted address needs no approval). It also refuses an
// ask_user call whose Decide question names a mail address or a ledger id; an Add
// answer to that question is never remembered.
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
  approvalFor,
  refusal,
  TOO_LONG,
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
      if (d.approve) {
        log(`asked for approval of a send by agent ${ctx?.agentId ?? "unknown"}`);
        const { agentId, sessionKey } = ctx;
        const { addresses, attachments } = d.approve;
        const approval = approvalFor(d.approve);
        if (!approval) {
          log(`refused a send by agent ${agentId ?? "unknown"}: its list does not fit the approval`);
          return { block: true, blockReason: refusal(TOO_LONG) };
        }
        return {
          requireApproval: {
            ...approval,
            onResolution: (decision) => {
              log(`approval of a send by agent ${agentId}: ${decision}`);
              if (decision === "allow-once") gate.remember(agentId, sessionKey, addresses, attachments);
            },
          },
        };
      }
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
  description: "Holds every untrusted Gmail send on the owner's plugin approval, and refuses every calendar write the owner did not answer Add to",
  register,
};
