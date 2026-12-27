// The exec single-command rule, kept apart from the gateway so it can be tested
// alone (index.js wires it to before_tool_call; docs/runbook.md, "Exec single-command rule").
//
// An unattended run cannot ask the owner, and OpenClaw refuses a command line
// of several parts unless every part passes its allowlist, which a part that
// is a python3 call never does (docs/runbook.md, Kit's exec paragraph). It
// answers with operator fixes only, which the agent cannot apply, and the
// agent then stops. This rule refuses such a line first and tells the agent to
// send each part as its own call. It only ever refuses; it grants nothing.

import { posix } from "node:path";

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

const SEPARATOR_VERBS = new Set(["echo", "printf", "true", ":"]);
// An interpreter's first operand is the script, which a grant names by its
// full path (scripts/agents/manifest.yaml, exec_grants).
const INTERPRETERS = new Set(["python3", "python", "node", "bash", "sh"]);
// After one of these the interpreter runs inline code or a module, not a file.
const INLINE = new Set(["-c", "-m", "-e", "-p", "--eval", "--print"]);
// A part that only prints files becomes a read-tool step. The rule reads no
// grants: most agents have none for cat, head or tail, and Kit's cover only
// absolute paths under its workspace, the vault and the docs.
const READERS = new Set(["cat", "head", "tail"]);
// head and tail options that take the next word as their value.
const VALUED = new Set(["-n", "-c", "--lines", "--bytes"]);
// A word the shell takes literally: no quote, escape, expansion or glob.
const PLAIN = /^[^\s'"`$\\~*?[\]{}]+$/;

function inDir(dir, word) {
  if (!dir || !PLAIN.test(word) || word.startsWith("/")) return word;
  return posix.join(dir, word);
}

// The directory a cd word list moves to, or null when the line does not say
// it literally (no operand means HOME, `-` the previous directory).
function cdTarget(words, dir) {
  const target = words.slice(1).find((w) => !(w.startsWith("-") && w !== "-"));
  if (target === undefined || target === "-" || !PLAIN.test(target)) return null;
  if (target.startsWith("/")) return posix.normalize(target);
  return dir ? posix.join(dir, target) : null;
}

// Only an interpreter's script takes the directory, since OpenClaw matches a
// grant's argPattern against the arguments as written. Every other argument
// stays as written, because a grant may pin one relative to the agent's
// workspace (relay.sh's `note secondmate-relay/body.txt`).
function execStep(words, dir) {
  const out = [...words];
  if (INTERPRETERS.has(out[0])) {
    const i = out.findIndex((w, k) => k > 0 && !w.startsWith("-"));
    if (i > 0 && !out.slice(1, i).some((w) => INLINE.has(w))) out[i] = inDir(dir, out[i]);
  }
  return { exec: out.join(" ") };
}

function readSteps(words, dir) {
  const files = [];
  for (let i = 1; i < words.length; i++) {
    if (VALUED.has(words[i])) i++;
    else if (!words[i].startsWith("-")) files.push(words[i]);
  }
  if (!files.every((f) => PLAIN.test(f))) return [{ exec: words.join(" ") }];
  return files.map((f) => ({ read: inDir(dir, f) }));
}

// The calls a refused line becomes, in order: {exec: command} or {read: path}.
// workdir is the exec call's own working directory, the start of any cd.
export function steps(command, workdir) {
  const { parts } = parseCommand(String(command ?? ""));
  let dir = typeof workdir === "string" && workdir.startsWith("/") && PLAIN.test(workdir) ? posix.normalize(workdir) : null;
  const out = [];
  parts.forEach((part, i) => {
    const text = stripRedirects(part.text);
    if (text === "") return;
    const words = text.split(" ");
    if (words[0] === "cd") {
      // A cd inside a pipeline runs in a subshell and moves nothing.
      if (!part.afterPipe && !parts[i + 1]?.afterPipe) dir = cdTarget(words, dir);
      return;
    }
    // A filter on the output, which the run reads whole, or a separator.
    if (part.afterPipe || SEPARATOR_VERBS.has(words[0])) return;
    if (READERS.has(words[0])) out.push(...readSteps(words, dir));
    else out.push(execStep(words, dir));
  });
  return out;
}

export function refusal(list) {
  const head =
    "A scheduled run cannot chain commands, redirect output or start with cd: nobody is there to approve a command line of several parts, so OpenClaw would deny the whole call.";
  if (list.length === 0) {
    return `${head} Send nothing for this line; your next call must hold exactly one command.`;
  }
  const lines = list.map((s, i) => `${i + 1}. ${s.read !== undefined ? `read tool: ${s.read}` : s.exec}`).join("\n");
  return `${head} Make each numbered step its own tool call and read each result whole. Send a command as one exec call, exactly as written, with no cd, echo, cat, head, pipe or redirect. For a step that starts with read tool, call the read tool with that path instead of exec:\n${lines}`;
}

// Returns {allow: true} or {allow: false, reason}.
export function decide(command, workdir) {
  const text = String(command ?? "");
  const { chained } = parseCommand(text);
  const opensWithCd = /^\s*cd(\s|$)/.test(text);
  if (!chained && !opensWithCd) return { allow: true };
  return { allow: false, reason: refusal(steps(text, workdir)) };
}
