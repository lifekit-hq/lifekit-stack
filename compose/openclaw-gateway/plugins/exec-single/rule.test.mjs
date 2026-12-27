// Intent: a scheduled run that chains exec commands (LIS-483: the 26 Dec
// today-brief and the digest) gets a refusal listing each part as its own call;
// a single command, and a chat turn, pass untouched. LIS-579: each listed step
// is one the agent's tools take unasked, so a path after a cd carries the
// directory and a cat or head of a file is a read-tool step. LIS-594: Kit's
// read tool refuses a vault path, while its read-only grants run a cat, head or
// tail of absolute paths under its workspace, the vault or /app/docs, so for
// Kit such a part is one exec step; every other agent and path keeps the read
// step. LIS-596: OpenClaw runs no ~ unasked, and on 27 Dec the refusal listed
// the goal check-in's grep of ~/memory as written, so the run sent it and was
// denied; each listed step writes the home folder in full, and a lone command
// with a ~ the shell expands is refused with that step.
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
const [EVENING_22, , CLEANUP_13, GOAL_27, GOAL_27_ALONE] = readFileSync(new URL("./fixtures/kit-vault-reads.txt", import.meta.url), "utf8")
  .split("\n")
  .filter((l) => l !== "" && !l.startsWith("#"));

const reasons = (cmd, agentId = undefined) => {
  const d = decide(cmd, undefined, agentId);
  assert.equal(d.allow, false, cmd);
  return d.reason;
};
const listed = (cmd, agentId) => reasons(cmd, agentId).split(":\n").pop();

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

test("the 27 Dec today-brief line lists card.py by its full path and Kit's note as a cat of it", () => {
  const list = [
    `1. python3 ${KIT}/skills/kit-cards/card.py deadlines`,
    `2. cat ${KIT}/memory/2026-12-27.md`,
    `3. ${GH}`,
    `4. ${WATCH}`,
  ];
  assert.equal(listed(BRIEF_27, "kit"), list.join("\n"));
  assert.equal(listed(BRIEF_27, "finance").split("\n")[1], `2. read tool: ${KIT}/memory/2026-12-27.md`);
});

test("Kit's 22 Dec evening-plan line lists each vault read as one exec call, Ledger's as read steps", () => {
  const ls = `3. ls ${KIT}/memory`;
  assert.equal(
    listed(EVENING_22, "kit"),
    ["1. cat /home/node/memory/system/goals.md", "2. cat /home/node/memory/domains/career.md", ls].join("\n"),
  );
  assert.equal(
    listed(EVENING_22, "finance"),
    ["1. read tool: /home/node/memory/system/goals.md", "2. read tool: /home/node/memory/domains/career.md", ls].join("\n"),
  );
  assert.equal(listed(EVENING_22), listed(EVENING_22, "finance"));
});

test("Kit's head keeps its line count, and a part's files stay one step", () => {
  assert.equal(
    listed(CLEANUP_13, "kit"),
    "1. head -20 /home/node/memory/audits/latest.md\n2. cat /home/node/memory/audits/needs-denys-state.json",
  );
  assert.equal(
    listed(`cd ${KIT} && head -n 40 memory/2026-12-27.md /app/docs/tools/exec.md; tail -n +5 state/deadlines.json`, "kit"),
    `1. head -n 40 ${KIT}/memory/2026-12-27.md /app/docs/tools/exec.md\n2. tail -n +5 ${KIT}/state/deadlines.json`,
  );
  // cat's -n numbers lines and takes no value, so the file stays a file.
  assert.equal(listed(`cat -n /home/node/memory/README.md; ${WATCH}`, "kit"), `1. cat -n /home/node/memory/README.md\n2. ${WATCH}`);
  assert.equal(listed(`cat -n /etc/hostname; ${WATCH}`, "finance"), `1. read tool: /etc/hostname\n2. ${WATCH}`);
});

test("an option Kit's grants do not take lists the files as a plain cat", () => {
  for (const part of ["tail -f /home/node/memory/log.md", "head --lines 40 /home/node/memory/log.md", "cat -- /home/node/memory/log.md"]) {
    assert.equal(listed(`${part}; ${WATCH}`, "kit"), `1. cat /home/node/memory/log.md\n2. ${WATCH}`, part);
  }
});

test("a Kit read outside its three folders, with '..' or by a relative path keeps the read step", () => {
  for (const file of [
    "/etc/hostname",
    "/home/node/memoryX/notes.md",
    `${KIT}-old/state/deadlines.json`,
    "/home/node/memory/../.openclaw/agents/finance/workspace/AGENTS.md",
    "/app/docs/a..b.md",
    "state/deadlines.json",
  ]) {
    assert.equal(listed(`cat ${file}; ${WATCH}`, "kit"), `1. read tool: ${file}\n2. ${WATCH}`, file);
  }
  // One file outside the folders keeps every file of the part a read step.
  assert.equal(
    listed(`cat /home/node/memory/README.md /etc/hostname; ${WATCH}`, "kit"),
    `1. read tool: /home/node/memory/README.md\n2. read tool: /etc/hostname\n3. ${WATCH}`,
  );
  // A '..' that a cd join resolves to a folder outside them.
  assert.equal(listed(`cd ${KIT}; cat ../../finance/workspace/AGENTS.md`, "kit"), "1. read tool: /home/node/.openclaw/agents/finance/workspace/AGENTS.md");
});

test("Kit's 27 Dec goal check-in line lists its grep of ~/memory by the full path", () => {
  const list = [
    "1. python3 /home/node/.openclaw/agents/learnclaw/workspace/skills/leetcode-daily/daily.py week",
    "2. grep -n -i -A15 '90-day goal' /home/node/memory/domains/career.md",
    `3. grep -rn -i 'goal check-in' ${KIT}/memory/`,
  ];
  assert.equal(listed(GOAL_27, "kit"), list.join("\n"));
});

test("a lone command with a ~ the shell expands is refused with the full path", () => {
  const r = reasons(GOAL_27_ALONE, "kit");
  assert.match(r, /^A scheduled run cannot use ~ for the home folder/);
  assert.ok(r.endsWith("\n1. grep -n -i -A15 '90-day goal' /home/node/memory/domains/career.md"), r);
  assert.equal(listed("cat ~/memory/system/goals.md", "kit"), "1. cat /home/node/memory/system/goals.md");
  assert.equal(listed("cat ~/memory/system/goals.md", "finance"), "1. read tool: /home/node/memory/system/goals.md");
  assert.equal(listed("ls -la ~", "kit"), "1. ls -la /home/node");
  assert.equal(listed("python3 ~/.openclaw/gates/watch-list/watch.py", "kit"), `1. ${WATCH}`);
});

test("a cd to ~ carries the home folder into the listed read", () => {
  assert.equal(listed("cd ~/memory && cat domains/career.md", "kit"), "1. cat /home/node/memory/domains/career.md");
});

test("a ~ the shell leaves as written passes untouched", () => {
  for (const c of [
    "grep -n '~/memory' /home/node/memory/index.md",
    'grep -n "~/memory" /home/node/memory/index.md',
    "grep -n \\~/memory /home/node/memory/index.md",
    "grep -n a~/b /home/node/memory/index.md",
    "ls ~node/memory",
    "grep --file=~/patterns /home/node/memory/index.md",
  ]) {
    assert.deepEqual(decide(c, undefined, "kit"), { allow: true }, c);
  }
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

test("the hook blocks a cron command with a ~ and lets the same command through in chat", () => {
  const res = hook({ agentId: "kit", trigger: "cron" }, GOAL_27_ALONE);
  assert.equal(res.block, true);
  assert.ok(res.blockReason.endsWith("1. grep -n -i -A15 '90-day goal' /home/node/memory/domains/career.md"), res.blockReason);
  assert.equal(hook({ agentId: "kit", trigger: "user" }, GOAL_27_ALONE), undefined);
});

test("the exec call's workdir is the directory too, and the hook passes the agent on", () => {
  const line = "head -n 40 memory/2026-12-27.md; echo ---; python3 skills/kit-cards/card.py deadlines";
  const card = `2. python3 ${KIT}/skills/kit-cards/card.py deadlines`;
  const kit = hook({ agentId: "kit", trigger: "cron" }, line, "exec", KIT);
  assert.equal(kit.block, true);
  assert.ok(kit.blockReason.endsWith(`1. head -n 40 ${KIT}/memory/2026-12-27.md\n${card}`), kit.blockReason);
  const finance = hook({ agentId: "finance", trigger: "cron" }, line, "exec", KIT);
  assert.ok(finance.blockReason.endsWith(`1. read tool: ${KIT}/memory/2026-12-27.md\n${card}`), finance.blockReason);
});

test("a fault lets the call through", () => {
  assert.equal(hook({ agentId: "kit", trigger: "cron" }, null), undefined);
  assert.equal(hook(null, WATCH), undefined);
});
