// intake-door - the one intake door every agent files through, which cannot
// refuse (docs/runbook.md, "Intake door"; vault decision 0019).
//
// Registers the agent tool `file_intake` (project, title, body, fingerprint,
// blocked_on, envelope). The call goes to the Infinitary Inbox over the gateway's
// relay key, one event per project + fingerprint per UTC day. When that fails
// for any reason the item is written to the local intake spool and the agent
// still gets a receipt (`spool:<key>`), so a failed hand-off is never the
// owner's work. A service retries the spool every ten minutes in the gateway;
// spool.mjs runs the same retry, and `spool.mjs count` prints what is still pending.
// The logic lives in door.js.
//
// The door also files, for the agent, an exec call OpenClaw denies in a cron
// run, and keeps OpenClaw's fix list out of that run's message (exec-denial.js;
// docs/runbook.md, "Exec denials in scheduled runs"), drops the working-note
// lines a cron run's message opens with (working-notes.js; "Working notes in
// scheduled runs"), folds what Kit sends on Telegram past its 10-line cap into
// one closed section (card-shape.js; "Kit's line cap at the gateway"), and ends
// a list before a line written after it in every rich Telegram message
// (list-ends.js; "List ends in rich messages").
//
// It stops every delivery of a proof run, a turn or automation run started to
// see it work (proof-run.js; "Proof runs"). Otherwise its hooks only observe a
// tool result and rewrite a message; a fault in them leaves the message as the
// agent wrote it and never stops a call or a delivery, so a fault in the proof
// check lets that message through.

import { foldPastCap, rendersDetails } from "./card-shape.js";
import { count, file, retry } from "./door.js";
import { cleanMessage, denialOf, intakeItem, isScheduledSession, label } from "./exec-denial.js";
import { endLists } from "./list-ends.js";
import { heldDir, keepHeld, proofJobs, proofReason } from "./proof-run.js";
import { dropWorkingNotes } from "./working-notes.js";

export const TOOL = "file_intake";
const RETRY_MS = 10 * 60_000;
// A run's denials come seconds apart (six within two seconds on 27 Dec), so one
// item is filed this long after the last, or when the run's message goes out,
// whichever is first. Each filing is one relay note, and the relay takes 30 an
// hour (kit-relay, MAX_NOTES_PER_HOUR), so a run files once.
const QUIET_MS = Number.parseInt(process.env.INTAKE_DOOR_DENIAL_QUIET_MS || "", 10) || 20_000;
// A run is forgotten this long after its last denial; no cron run lasts longer.
const KEEP_MS = 3 * 60 * 60_000;
// The agent whose messages keep the card shape (docs/message-format.md, "Agent cards").
const SHAPED_AGENT = "kit";

const PARAMETERS = {
  type: "object",
  additionalProperties: false,
  required: ["project", "title"],
  properties: {
    project: {
      type: "string",
      description:
        "Where the item belongs: the repository that owns it (lifekit-stack, finance-sentry, lifekit-dashboard, lifekit-common, ...), `vault` for the memory vault, or `fleet` when the owner is unclear.",
    },
    title: { type: "string", description: "One line, free of per-run noise (ids, times)." },
    body: { type: "string", description: "What failed or what was asked, with the evidence (error text, id, time)." },
    fingerprint: {
      type: "string",
      description: "One stable id for the item ([a-z0-9._-], e.g. repo plus failure kind). A repeat with the same fingerprint returns the same receipt for the rest of the UTC day; on a later day it files a new item.",
    },
    blocked_on: {
      type: "string",
      description:
        "Only when the fix waits on someone outside the fleet: who (a vendor, an upstream project, a data provider). It is written into the filed item. Leave it out when the fleet can fix it.",
    },
    envelope: {
      type: "object",
      additionalProperties: false,
      description: "The decision 0016 envelope.",
      properties: {
        origin: { type: "string", description: "Where it was said or found; defaults to the calling agent." },
        owner: { type: "string", description: "Who acts next." },
        class: { type: "string", enum: ["dev", "ops", "finance", "life", "unclear"] },
        acceptance: { type: "string", description: "The done-when." },
        thread: { type: "string", description: "The conversation it belongs to." },
      },
    },
  },
};

const DESCRIPTION =
  "File one item to intake: a development-class problem, an owner ask or commitment, or a door that failed. " +
  "Returns a receipt {id, url, state}: `id` is the Infinitary Inbox event (ev-...), state `submitted` (new) or `working` (a repeat of an item already filed that UTC day). " +
  "It never refuses: when the Inbox cannot be reached, the item is held in the local " +
  "intake spool (`id` spool:<key>, `spooled` true) and filed automatically later. Show the receipt id and carry on; " +
  "never hand the item back to the owner.";

function register(api) {
  api.registerTool(
    (toolContext) => ({
      name: TOOL,
      label: "File to intake",
      description: DESCRIPTION,
      parameters: PARAMETERS,
      async execute(_id, params) {
        const receipt = await file(params, toolContext?.agentId);
        return { content: [{ type: "text", text: JSON.stringify(receipt) }], details: { receipt } };
      },
    }),
    { name: TOOL },
  );

  if (typeof api.on === "function") registerHooks(api);

  if (api.registrationMode && api.registrationMode !== "full") return;
  if (typeof api.registerService !== "function") return;
  const once = async () => {
    try {
      const got = await retry();
      if (got.filed || got.failed) {
        api.logger?.info?.(`intake-door: spool retry filed ${got.filed}, failed ${got.failed}; ${JSON.stringify(count())}`);
      }
    } catch (err) {
      api.logger?.warn?.(`intake-door: spool retry error: ${String(err?.message || err).slice(0, 200)}`);
    }
  };
  let timer = null;
  api.registerService({
    id: "intake-spool-retry",
    start(ctx) {
      if (ctx?.scheduler?.schedule) {
        ctx.scheduler.schedule({ id: "retry", delayMs: 60_000, everyMs: RETRY_MS, run: once });
        return;
      }
      timer = setInterval(once, RETRY_MS);
      timer.unref?.();
    },
    stop() {
      if (timer) clearInterval(timer);
      timer = null;
    },
  });
}

function agentOf(sessionKey, ctx) {
  return /^agent:([^:]+):/.exec(String(sessionKey ?? ""))?.[1] ?? ctx?.agentId ?? "";
}

function registerHooks(api) {
  const log = (msg) => api.logger?.info?.(`intake-door: ${msg}`);
  const warn = (msg) => api.logger?.warn?.(`intake-door: ${msg}`);
  // Session key -> {sessionKey, agentId, denials, filed, timer, last}. Kept in
  // memory only: a gateway restart within a run's quiet time loses its filing.
  const runs = new Map();

  const fileRun = (run) => {
    if (run.filed) return;
    run.filed = true;
    clearTimeout(run.timer);
    file(intakeItem(run), run.agentId).then(
      (receipt) => log(`filed ${run.denials.length} exec denial(s) of ${run.sessionKey} as ${receipt.id || receipt.state}`),
      (err) => warn(`could not file the exec denials of ${run.sessionKey}: ${String(err?.message || err).slice(0, 200)}`),
    );
  };

  const forget = (now) => {
    for (const [key, run] of runs) if (now - run.last > KEEP_MS) runs.delete(key);
  };

  api.on("after_tool_call", (event, ctx) => {
    try {
      const sessionKey = ctx?.sessionKey;
      if (!isScheduledSession(sessionKey)) return;
      const denial = denialOf(event);
      if (!denial) return;
      const now = Date.now();
      forget(now);
      let run = runs.get(sessionKey);
      if (!run) {
        run = { sessionKey, agentId: ctx?.agentId ?? "", denials: [], filed: false, timer: null, last: now };
        runs.set(sessionKey, run);
      }
      const command = String(event?.params?.command ?? "");
      run.denials.push({ command, label: label(command), denial, at: now });
      run.last = now;
      log(`exec denied in scheduled run ${sessionKey}: ${label(command)}`);
      if (run.filed) return;
      clearTimeout(run.timer);
      run.timer = setTimeout(() => fileRun(run), QUIET_MS);
      run.timer.unref?.();
    } catch (err) {
      warn(`could not read an exec result: ${String(err)}`);
    }
  });

  const scheduled = (content, sessionKey) => {
    const run = runs.get(sessionKey);
    if (run) {
      fileRun(run);
      const cleaned = cleanMessage(content);
      if (cleaned !== null) {
        log(
          cleaned
            ? `kept OpenClaw's exec policy out of the message of ${sessionKey}`
            : `held back the message of ${sessionKey}: every line carried OpenClaw's exec policy`,
        );
        if (!cleaned) return cleaned;
        content = cleaned;
      }
    }
    const answer = dropWorkingNotes(content);
    if (answer !== null) {
      log(`kept the run's working notes out of the message of ${sessionKey}`);
      return answer;
    }
    return content;
  };

  // Whether the message goes out as a Telegram rich message, which draws
  // <details> sections and reads list ends by CommonMark's rules.
  const rich = (event, ctx) => {
    if ((ctx?.channelId ?? event?.metadata?.channel) !== "telegram") return false;
    const config = api.runtime?.config?.current?.() ?? api.config;
    return rendersDetails(config, ctx?.accountId ?? event?.metadata?.accountId);
  };

  const capped = (content, sessionKey, ctx) => {
    if (agentOf(sessionKey, ctx) !== SHAPED_AGENT) return content;
    const folded = foldPastCap(content);
    if (folded === null) return content;
    log(`folded the message of ${sessionKey} past ${SHAPED_AGENT}'s 10-line cap`);
    return folded;
  };

  const listsEnded = (content, sessionKey) => {
    const ended = endLists(content);
    if (ended === null) return content;
    log(`ended a list before the line after it in the message of ${sessionKey || "a send outside a session"}`);
    return ended;
  };

  const jobs = proofJobs();
  api.on("cron_changed", (event) => {
    try {
      jobs.note(event);
    } catch (err) {
      warn(`could not read an automation change: ${String(err)}`);
    }
  });

  // What the owner would get: the scheduled-run rules, then on a rich message the
  // cap, which counts what those rules left of the message, and the list ends,
  // which cover the fold's own section too. A proof's delivery is shaped too, so
  // the text kept of it is what would have been sent.
  const shaped = (event, ctx, sessionKey) => {
    let content = event.content;
    if (isScheduledSession(sessionKey)) {
      content = scheduled(content, sessionKey);
      if (!content) return content;
    }
    if (rich(event, ctx)) {
      content = capped(content, sessionKey, ctx);
      content = listsEnded(content, sessionKey);
    }
    return content;
  };

  // A cron announce and the message tool's sends go out under the run's session
  // key (agent:<id>:cron:<job>:run:<id>), the key after_tool_call saw; a chat
  // reply and an exec approval prompt under their session's key. A command
  // automation's announce and a CLI send carry no key, so no proof is seen in them.
  api.on("message_sending", (event, ctx) => {
    const sessionKey = ctx?.sessionKey;
    const isText = typeof event?.content === "string";
    let content = event?.content;
    if (isText) {
      try {
        content = shaped(event, ctx, sessionKey);
      } catch (err) {
        warn(`could not check a message of ${sessionKey}: ${String(err)}`);
        content = event.content;
      }
    }
    try {
      const proof = proofReason(sessionKey, jobs);
      if (proof) {
        const channel = ctx?.channelId ?? event?.metadata?.channel ?? "a channel";
        log(`held back a delivery of ${proof} ${sessionKey} to ${channel}`);
        try {
          keepHeld(heldDir(), sessionKey, { at: new Date().toISOString(), channel, content: isText ? content : null });
        } catch (err) {
          warn(`could not keep the held-back message of ${sessionKey}: ${String(err)}`);
        }
        return { cancel: true, cancelReason: `intake-door: ${proof}, nothing reaches a chat` };
      }
    } catch (err) {
      warn(`could not check a message of ${sessionKey} for a proof run: ${String(err)}`);
    }
    if (!isText) return undefined;
    return content === event.content ? undefined : { content };
  });
}

export default {
  id: "intake-door",
  name: "Intake door",
  description:
    "The file_intake tool: files to the Infinitary Inbox, spools and retries a failed hand-off; files a cron run's exec denial itself and keeps OpenClaw's fix list and the run's working notes out of that run's message; folds Kit's Telegram messages past their 10-line cap; ends a list before the line after it in rich Telegram messages; stops every delivery of a proof run",
  register,
};
