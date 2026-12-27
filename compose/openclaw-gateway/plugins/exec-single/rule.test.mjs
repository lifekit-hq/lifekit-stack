// Intent: a scheduled run that chains exec commands (LIS-483: the 26 Dec
// today-brief and the digest) gets a refusal listing each part as its own call;
// a single command, and a chat turn, pass untouched. LIS-579: each listed step
// is one the agent's tools take unasked, so a path after a cd carries the
// directory and a cat or head of a file is a read-tool step.
import test from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { decide, isAutomationRun, isExecTool, isGrantedAgent } from "./rule.js";
import plugin from "./index.js";

const GH = "gh search prs --owner lifekit-hq --state open --json repository,number,title,isDraft,author";
const WATCH = "python3 /home/node/.openclaw/gates/watch-list/watch.py";
const DIGEST = "node /home/node/.openclaw/agents/kit/workspace/skills/secondmate-relay/needs-you-digest.mjs --window 12h";
const NEEDS = "python3 /home/node/.openclaw/agents/kit/workspace/skills/needs-you/needs_you.py reply --json '{\"id\":\"a;b|c\",\"text\":\"x > y\"}'";
const KIT = "/home/node/.openclaw/agents/kit/workspace";
// Kit's today-brief line of 27 Dec, as its trajectory holds it.
const BRIEF_27 = readFileSync(new URL("./fixtures/kit-today-brief-2026-12-27.txt", import.meta.url), "utf8").trim();

const reasons = (cmd) => {
  const d = decide(cmd);
  assert.equal(d.allow, false, cmd);
  return d.reason;
};

test("the 26 Dec today-brief chain lists the two commands, no echo", () => {
  const r = reasons(`${GH}; echo ---; ${WATCH}`);
  assert.ok(r.endsWith(`1. ${GH}\n2. ${WATCH}`), r);
  assert.ok(!r.includes("echo ---"));
});

test("the digest chain lists both parts", () => {
  const r = reasons(`${DIGEST}; echo ----; ${WATCH}`);
  assert.ok(r.endsWith(`1. ${DIGEST}\n2. ${WATCH}`), r);
});

test("the 23 Dec form drops cd, the pipe filter and the redirect", () => {
  const r = reasons(`cd /home/node/.openclaw/gates/watch-list && ${WATCH} 2>&1 | head -5`);
  assert.ok(r.endsWith(`1. ${WATCH}`), r);
});

test("the 27 Dec today-brief line lists card.py by its full path and the note as a read step", () => {
  const r = reasons(BRIEF_27);
  const list = [
    `1. python3 ${KIT}/skills/kit-cards/card.py deadlines`,
    `2. read tool: ${KIT}/memory/2026-12-27.md`,
    `3. ${GH}`,
    `4. ${WATCH}`,
  ];
  assert.ok(r.endsWith(list.join("\n")), r);
});

test("after a cd only the script takes the directory; an argument stays as written", () => {
  // relay.sh's grant pins its argument relative to Kit's workspace.
  const r = reasons(`cd ${KIT} && sh skills/secondmate-relay/relay.sh note secondmate-relay/body.txt; cd skills/kit-cards; python3 card.py deadlines`);
  const list = [
    `1. sh ${KIT}/skills/secondmate-relay/relay.sh note secondmate-relay/body.txt`,
    `2. python3 ${KIT}/skills/kit-cards/card.py deadlines`,
  ];
  assert.ok(r.endsWith(list.join("\n")), r);
});

test("each chaining operator is refused", () => {
  for (const op of ["&&", "||", ";", "|", "&", "\n"]) {
    assert.equal(decide(`${GH} ${op} ${WATCH}`).allow, false, JSON.stringify(op));
  }
  for (const c of [`${WATCH} > out.txt`, `${WATCH} 2>&1`, `cat < f`, `echo $(date)`, "echo `date`", 'echo "$(date)"', "cd /tmp"]) {
    assert.equal(decide(c).allow, false, c);
  }
});

test("a line with nothing to run says to send one command", () => {
  assert.match(reasons("echo ---; echo ----"), /exactly one command/);
});

test("negative control: a single command passes, and quoted syntax is data", () => {
  for (const c of [GH, WATCH, DIGEST, NEEDS, "grep 'kcal target\\|protein target' /home/node/memory/domains/health.md", 'echo "a;b"', "echo a\\;b"]) {
    assert.deepEqual(decide(c), { allow: true }, c);
  }
});

test("scope: automation runs of agents with grants only, exec only", () => {
  assert.equal(isAutomationRun({ trigger: "cron", sessionKey: "agent:kit:main" }), true);
  assert.equal(isAutomationRun({ sessionKey: "agent:kit:cron:4d30fae7" }), true);
  assert.equal(isAutomationRun({ trigger: "user", sessionKey: "agent:kit:main" }), false);
  assert.equal(isAutomationRun({}), false);
  assert.equal(isGrantedAgent("kit"), true);
  assert.equal(isGrantedAgent("reader"), false);
  assert.equal(isExecTool("exec"), true);
  assert.equal(isExecTool("mcp__openclaw__exec"), true);
  assert.equal(isExecTool("send_gmail_message"), false);
});

function hook(ctx, command, toolName = "exec", workdir = undefined) {
  let fn;
  plugin.register({ on: (n, f) => { if (n === "before_tool_call") fn = f; }, logger: { info() {}, warn() {} } });
  return fn({ toolName, params: { command, workdir } }, ctx);
}

test("the hook blocks a cron chain with the reason and lets chat through", () => {
  const chain = `${GH}; echo ---; ${WATCH}`;
  const res = hook({ agentId: "kit", sessionKey: "agent:kit:main", trigger: "cron" }, chain);
  assert.equal(res.block, true);
  assert.match(res.blockReason, /1\. gh search prs/);
  assert.equal(hook({ agentId: "kit", sessionKey: "agent:kit:main", trigger: "user" }, chain), undefined);
  assert.equal(hook({ agentId: "reader", trigger: "cron" }, chain), undefined);
  assert.equal(hook({ agentId: "kit", trigger: "cron" }, chain, "read"), undefined);
  assert.equal(hook({ agentId: "kit", trigger: "cron" }, WATCH), undefined);
});

test("the exec call's workdir is the directory too, and a head of a file is a read step", () => {
  const res = hook({ agentId: "kit", trigger: "cron" }, "head -n 40 memory/2026-12-27.md; echo ---; python3 skills/kit-cards/card.py deadlines", "exec", KIT);
  assert.equal(res.block, true);
  assert.ok(res.blockReason.endsWith(`1. read tool: ${KIT}/memory/2026-12-27.md\n2. python3 ${KIT}/skills/kit-cards/card.py deadlines`), res.blockReason);
});

test("a fault lets the call through", () => {
  assert.equal(hook({ agentId: "kit", trigger: "cron" }, null), undefined);
  assert.equal(hook(null, WATCH), undefined);
});
