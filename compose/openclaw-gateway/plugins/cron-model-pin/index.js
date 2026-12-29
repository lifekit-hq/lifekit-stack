// cron-model-pin - an automations add by Kit whose agent-turn payload names no
// model is saved on the cron model, so the row runs on it whatever model OpenClaw
// would pick at run time (pin.js decides; docs/runbook.md, "Cron model pin").
//
// It only adds a model the call left out; it never blocks a call. Any other
// tool, agent or action returns before any work, and a fault here lets the call
// through as it was: the host blocks a call whose handler throws, and a row
// saved with no model still runs, on the model OpenClaw picks at run time.

import { cronModel, isAutomationsTool, isPinnedAgent, pin } from "./pin.js";

function register(api) {
  const log = (msg) => api.logger?.info?.(`cron-model-pin: ${msg}`);
  api.on("before_tool_call", (event, ctx) => {
    try {
      if (!isAutomationsTool(event?.toolName) || !isPinnedAgent(ctx?.agentId)) return undefined;
      if (event?.params?.action !== "add") return undefined;
      // The current snapshot, so a platform patch that moves the cron model
      // applies without a plugin reload.
      const model = cronModel(api.runtime?.config?.current?.() ?? api.config);
      const d = pin(event.params, model);
      if (d.why) {
        log(`left an automations add by ${ctx.agentId} as it is: ${d.why}`);
        return undefined;
      }
      log(`set the cron model ${model} on an automations add by ${ctx.agentId}`);
      return { params: d.params };
    } catch (err) {
      api.logger?.warn?.(`cron-model-pin: could not read an automations add: ${String(err)}`);
      return undefined;
    }
  });
}

export default {
  id: "cron-model-pin",
  name: "Cron model pin",
  description: "Saves an automations add by Kit whose agent-turn payload names no model on the cron model, agents.defaults.model.primary",
  register,
};
