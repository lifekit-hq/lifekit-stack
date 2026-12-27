// exec-single - in an unattended run, an exec command line of several parts, or
// one that writes the home folder as ~, is refused with the list of parts to
// send one per call (rule.js decides; docs/runbook.md, "Exec single-command rule").
//
// Chat turns are untouched: there a compound line asks the owner. Every call
// outside the rule's scope returns before any parsing, and a fault here lets the
// call through to OpenClaw's own check, never blocks it: this hook only narrows
// what OpenClaw would send for approval.

import { decide, isAutomationRun, isExecTool, isGrantedAgent } from "./rule.js";

function register(api) {
  const log = (msg) => api.logger?.info?.(`exec-single: ${msg}`);
  api.on("before_tool_call", (event, ctx) => {
    try {
      if (!isExecTool(event?.toolName) || !isGrantedAgent(ctx?.agentId)) return undefined;
      // The trigger and key are logged for each exec call of an agent that
      // has grants: this is how the live runs show that ctx.trigger arrives.
      const automation = isAutomationRun(ctx);
      log(`exec by ${ctx.agentId} trigger=${ctx?.trigger ?? "none"} session=${ctx?.sessionKey ?? "none"} automation=${automation}`);
      if (!automation) return undefined;
      const d = decide(event?.params?.command, event?.params?.workdir, ctx.agentId);
      if (d.allow) return undefined;
      log(d.kind === "home" ? `refused a ~ exec line by ${ctx.agentId}` : `refused a compound exec line by ${ctx.agentId}`);
      return { block: true, blockReason: d.reason };
    } catch (err) {
      api.logger?.warn?.(`exec-single: could not check an exec call: ${String(err)}`);
      return undefined;
    }
  });
}

export default {
  id: "exec-single",
  name: "Exec single command",
  description: "In scheduled runs, refuses an exec line holding shell chaining, a redirect or a ~ path and lists the parts to run one per call",
  register,
};
