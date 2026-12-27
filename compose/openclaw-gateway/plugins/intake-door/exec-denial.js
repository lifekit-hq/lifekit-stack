// exec-denial.js - an exec call OpenClaw denies in a scheduled run because
// nobody is there to approve it (docs/runbook.md, "Intake door", "Exec denials
// in scheduled runs"). index.js wires it to after_tool_call and message_sending.
//
// OpenClaw's denial text ends with a list of operator fixes: set
// tools.exec.mode="full", add an allowlist entry, answer an approval card. An
// agent cannot apply any of them, and on 27 Dec Kit's sunday-review passed them
// on to the owner, while it filed nothing. Two of those fixes would let the
// agent run any command unasked. So the gateway files the denial itself, one
// intake item per run, and keeps OpenClaw's policy words out of the message the
// run delivers.

import path from "node:path";

// OpenClaw 2026.12.14 builds this line (buildHeadlessExecApprovalDeniedMessage);
// a cron trigger says "Automation runs", any other headless run "Headless runs".
const DENIAL = /exec denied: (?:Automation|Headless) runs cannot wait for interactive exec approval\./;
const POLICY_LINE = /^Effective host exec policy:/;

// A line of a delivered message that carries OpenClaw's exec policy: the
// denial, the fix list's keys and steps, or the agent's own retelling of them.
// `exec` is matched as a word on its own, so `exec-single` and `exec_grants`
// (a pull request title in a brief) stay.
const POLICY = [
  /(?<![\w-])exec(?![\w-])/i,
  /allow[\s-]?list/i,
  /tools\.exec|exec\.mode|askFallback|\bsecurity\s*=|\bask\s*=/i,
  /openclaw\s+(?:doctor|approvals)/i,
  /allow[\s-]always|approval card|control ui/i,
];

const INTERPRETERS = new Set(["python3", "python", "node", "bash", "sh"]);
// After one of these an interpreter runs inline code or a module, not a file.
const INLINE = new Set(["-c", "-m", "-e", "-p", "--eval", "--print"]);
const READERS = new Set(["cat", "head", "tail"]);
// head and tail options that take the next word as their value.
const VALUED = new Set(["-n", "-c", "--lines", "--bytes"]);
const SHOWN_LABELS = 4;
const MAX_COMMAND = 300;

export const PROJECT = "lifekit-stack";

// A cron run's session key (agent:<id>:cron:<job>[:run:<id>]) is the run's
// identity in both hooks. Another headless run, such as a heartbeat, can share
// the agent's chat session, whose later replies must stay untouched.
export function isScheduledSession(sessionKey) {
  return String(sessionKey ?? "").includes(":cron:");
}

function bareToolName(name) {
  const n = String(name ?? "").trim();
  return n.startsWith("mcp__openclaw__") ? n.slice("mcp__openclaw__".length) : n;
}

function texts(event) {
  const out = [event?.error, event?.result?.message];
  const content = event?.result?.content;
  if (Array.isArray(content)) for (const c of content) out.push(c?.text);
  return out.filter((t) => typeof t === "string");
}

// The denial's own two lines (what was denied, and the effective policy) when
// the call is an exec OpenClaw refused for want of an approver, else null. The
// fix list after them is left out.
export function denialOf(event) {
  if (bareToolName(event?.toolName) !== "exec") return null;
  for (const t of texts(event)) {
    const at = t.search(DENIAL);
    if (at < 0) continue;
    const [first, second] = t.slice(at).split("\n");
    return POLICY_LINE.test(second ?? "") ? `${first.trim()} ${second.trim()}` : first.trim();
  }
  return null;
}

// The short name the owner knows a denied command by: an interpreter's
// script, the file a reader prints, else the command itself.
export function label(command) {
  const words = String(command ?? "").trim().split(/\s+/).filter(Boolean);
  if (words.length === 0) return "a command";
  const base = (w) => path.posix.basename(w.replace(/^['"]+|['"]+$/g, "")) || w;
  const verb = base(words[0]);
  if (INTERPRETERS.has(verb)) {
    const i = words.findIndex((w, k) => k > 0 && !w.startsWith("-"));
    if (i > 0 && !words.slice(1, i).some((w) => INLINE.has(w))) return base(words[i]);
  } else if (READERS.has(verb)) {
    for (let i = 1; i < words.length; i++) {
      if (VALUED.has(words[i])) i++;
      else if (!words[i].startsWith("-")) return base(words[i]);
    }
  }
  return verb;
}

function agentOf(sessionKey) {
  return /^agent:([^:]+):/.exec(String(sessionKey ?? ""))?.[1] ?? "";
}

function jobOf(sessionKey) {
  return /:cron:([^:]+)/.exec(String(sessionKey ?? ""))?.[1] ?? "";
}

function labels(run) {
  return [...new Set(run.denials.map((d) => d.label))];
}

function shown(names) {
  if (names.length <= SHOWN_LABELS) return names.join(", ");
  return `${names.slice(0, SHOWN_LABELS).join(", ")} and ${names.length - SHOWN_LABELS} more`;
}

// One intake item for a run's denials. The fingerprint is the agent and the
// cron job, so a job that is denied again the same UTC day is the same Inbox
// event, and a later day's run is heard again.
export function intakeItem(run) {
  const agent = run.agentId || agentOf(run.sessionKey) || "unknown";
  const job = jobOf(run.sessionKey);
  const said = [...new Set(run.denials.map((d) => d.denial))];
  const body = [
    `OpenClaw denied ${run.denials.length === 1 ? "this exec call" : "these exec calls"} in a scheduled run of ${agent}: the run cannot ask anyone to approve a command its allowlist does not cover.`,
    ...run.denials.map((d) => `- ${new Date(d.at).toISOString()} ${d.command.slice(0, MAX_COMMAND)}`),
    ...said.map((s) => `OpenClaw: ${s}`),
    "The fix is an exec grant for a command the job needs (scripts/agents/manifest.yaml, exec_grants), or a prompt or skill that names the command by its granted path. OpenClaw's own fix list (tools.exec.mode full, host security full, ask off) would let the agent run any command unasked.",
    "A message this run sends the owner goes out without the lines that carry OpenClaw's exec policy.",
  ].join("\n");
  return {
    project: PROJECT,
    title: `Scheduled run of ${agent}${job ? ` (cron job ${job.slice(0, 8)})` : ""} was denied exec: ${shown(labels(run))}`,
    body,
    fingerprint: `exec-denied.${agent}${job ? `.${job.slice(0, 8)}` : ""}`,
    envelope: {
      origin: `${agent} scheduled run`,
      owner: PROJECT,
      class: "dev",
      acceptance: "Each denied command runs unasked in the job's next scheduled run, or the job no longer sends it.",
      thread: run.sessionKey,
    },
  };
}

// The run's message without the lines that carry OpenClaw's exec policy, or
// null when no line carries it, so a message that keeps to the routine's own
// lines goes out as written. Nothing is added: a run's failure is filed, never
// told to the owner (the dev-problems rule). An empty result is a message of
// policy lines only, which OpenClaw then does not send
// (empty_after_message_sending_hook).
export function cleanMessage(content) {
  if (typeof content !== "string") return null;
  const lines = content.split("\n");
  const kept = lines.filter((l) => !POLICY.some((re) => re.test(l)));
  if (kept.length === lines.length) return null;
  return kept.join("\n").replace(/\n{3,}/g, "\n\n").trim();
}
