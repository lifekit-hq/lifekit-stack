// The exec single-command rule, kept apart from the gateway so it can be tested
// alone (index.js wires it to before_tool_call; docs/runbook.md, "Exec single-command rule").
//
// An unattended run cannot ask the owner, and OpenClaw refuses a command line
// of several parts unless every part passes its allowlist, which a part that
// is a python3 call never does (docs/runbook.md, Kit's exec paragraph). It
// answers with operator fixes only, which the agent cannot apply, and the
// agent then stops. This rule refuses such a line first and tells the agent to
// send each part as its own exec call. It only ever refuses; it grants nothing.

export const EXEC_TOOL = "exec";
// Agents that have exec_grants in scripts/agents/manifest.yaml; a scripts/tests
// test keeps the two lists equal.
export const GRANTED_AGENTS = ["kit", "finance", "career", "learnclaw"];

function bareName(toolName) {
  const name = String(toolName ?? "").trim();
  return name.startsWith("mcp__openclaw__") ? name.slice("mcp__openclaw__".length) : name;
}

export function isExecTool(toolName) {
  return bareName(toolName) === EXEC_TOOL;
}

export function isAutomationRun(ctx) {
  return ctx?.trigger === "cron" || String(ctx?.sessionKey ?? "").includes(":cron:");
}

export function isGrantedAgent(agentId) {
  return GRANTED_AGENTS.includes(String(agentId ?? ""));
}

// Splits a command line at its unquoted control operators. Returns the parts as
// {text, afterPipe} and whether the line held any control, expansion or
// redirect syntax. Single quotes and a backslash hide everything; double quotes
// hide everything but `$(` and backticks.
export function parseCommand(command) {
  const parts = [];
  let cur = "";
  let chained = false;
  let afterPipe = false;
  let quote = "";
  const cut = (pipe) => {
    parts.push({ text: cur.trim(), afterPipe });
    cur = "";
    afterPipe = pipe;
    chained = true;
  };
  for (let i = 0; i < command.length; i++) {
    const c = command[i];
    const next = command[i + 1];
    if (quote === "'") {
      if (c === "'") quote = "";
      cur += c;
      continue;
    }
    if (c === "\\" && next !== undefined) {
      cur += c + next;
      i++;
      continue;
    }
    if (quote === '"') {
      if (c === '"') quote = "";
      else if (c === "`" || (c === "$" && next === "(")) chained = true;
      cur += c;
      continue;
    }
    if (c === "'" || c === '"') {
      quote = c;
      cur += c;
    } else if (c === "`" || (c === "$" && next === "(")) {
      chained = true;
      cur += c;
    } else if (c === ";" || c === "\n") {
      cut(false);
    } else if (c === "&" && next === "&") {
      cut(false);
      i++;
    } else if (c === "|" && next === "|") {
      cut(false);
      i++;
    } else if (c === "|") {
      cut(true);
    } else if (c === "&" && (cur.endsWith(">") || cur.endsWith("<"))) {
      cur += c; // the & of 2>&1 is part of a redirect, handled below
    } else if (c === "&") {
      cut(false);
    } else if (c === ">" || c === "<") {
      chained = true;
      cur += c;
    } else {
      cur += c;
    }
  }
  parts.push({ text: cur.trim(), afterPipe });
  return { parts: parts.filter((p) => p.text !== ""), chained };
}

// Removes redirect words (`2>&1`, `> file`, `<<EOF`) from one part's text.
function stripRedirects(text) {
  return text.replace(/(?:^|\s)\d*[<>]+&?\S*(?:\s+(?=[^\s<>]))?/g, " ").replace(/\s+/g, " ").trim();
}

const SEPARATOR_VERBS = new Set(["echo", "printf", "cd", "true", ":"]);

function runnable(part) {
  if (part.afterPipe) return false; // a filter on the output; the run reads it whole
  const text = stripRedirects(part.text);
  if (text === "") return null;
  return SEPARATOR_VERBS.has(text.split(/\s+/)[0]) ? null : text;
}

export function refusal(parts) {
  const head =
    "A scheduled run cannot chain commands, redirect output or start with cd: nobody is there to approve a command line of several parts, so OpenClaw would deny the whole call.";
  if (parts.length === 0) {
    return `${head} Send nothing for this line; your next call must hold exactly one command.`;
  }
  const list = parts.map((p, i) => `${i + 1}. ${p}`).join("\n");
  return `${head} Run each of these as its own exec call, exactly as written, with no cd, echo, cat, pipe or redirect, and read each result whole:\n${list}`;
}

// Returns {allow: true} or {allow: false, reason}.
export function decide(command) {
  const text = String(command ?? "");
  const { parts, chained } = parseCommand(text);
  const opensWithCd = /^\s*cd(\s|$)/.test(text);
  if (!chained && !opensWithCd) return { allow: true };
  const list = parts.map(runnable).filter((p) => p);
  return { allow: false, reason: refusal(list) };
}
