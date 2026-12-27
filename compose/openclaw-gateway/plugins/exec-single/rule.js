// The exec single-command rule, kept apart from the gateway so it can be tested
// alone (index.js wires it to before_tool_call; docs/runbook.md, "Exec single-command rule").
//
// An unattended run cannot ask the owner, and OpenClaw refuses a command line
// of several parts unless every part passes its allowlist, which a part that
// is a python3 call never does (docs/runbook.md, Kit's exec paragraph). It
// answers with operator fixes only, which the agent cannot apply, and the
// agent then stops. This rule refuses such a line first and tells the agent to
// send each part as its own call. A command that writes the home folder as ~
// is refused the same way, since OpenClaw denies it unasked too, and every
// listed step writes it as the full path. It only ever refuses; it grants
// nothing.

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
// A part that only prints files becomes a read-tool step, unless every file
// lies under the agent's READ_ROOTS; then it is one exec step.
const READERS = new Set(["cat", "head", "tail"]);
// head and tail options that take the next word as their value. cat takes
// none: its -n numbers lines.
const VALUED = new Set(["-n", "-c", "--lines", "--bytes"]);
// The folders whose files an agent's exec_grants let cat, head and tail print
// unasked (scripts/agents/manifest.yaml, Kit's read-only rows, which take only
// absolute paths with no '..'); test_exec_single.py checks each against them.
// Kit's read tool stops at its workspace (fs.workspaceOnly), so a read step of
// a vault or docs file is refused, while its grants run the same read as exec.
export const READ_ROOTS = {
  kit: ["/home/node/.openclaw/agents/kit/workspace", "/home/node/memory", "/app/docs"],
};
// The option forms a listed cat, head or tail keeps, all of which Kit's grants
// take; a part with any other option is listed as a plain cat of its files.
const CAT_FLAGS = /^-[AbeEnstTuv]+$/;
const COUNT_FLAG = /^-(?:[nc][+-]?[0-9]+|[0-9]+)$/;
const COUNT = /^[+-]?[0-9]+$/;
// A word the shell takes literally: no quote, escape, expansion or glob.
const PLAIN = /^[^\s'"`$\\~*?[\]{}]+$/;
// The gateway's HOME, where every agent's exec runs. OpenClaw's allowlist runs
// no ~ unasked (a grant's argPattern sees the ~ as written), so a listed step
// carries this folder in its place.
export const HOME = "/home/node";

// The text with each ~ that the shell expands to HOME written as HOME: a ~ that
// starts an unquoted word and stands alone or before a slash. A ~ inside quotes
// or after a backslash is literal, and ~user names another user's home.
export function expandHome(text) {
  let out = "";
  let quote = "";
  for (let i = 0; i < text.length; i++) {
    const c = text[i];
    if (quote) {
      out += c;
      if (c === quote) quote = "";
      else if (c === "\\" && quote === '"' && i + 1 < text.length) out += text[++i];
      continue;
    }
    if (c === "\\" && i + 1 < text.length) {
      out += c + text[++i];
      continue;
    }
    if (c === "'" || c === '"') quote = c;
    const wordStart = i === 0 || /\s/.test(text[i - 1]);
    if (c === "~" && wordStart && (i + 1 === text.length || /[\s/]/.test(text[i + 1]))) out += HOME;
    else out += c;
  }
  return out;
}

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

function rootsOf(agentId) {
  const id = String(agentId ?? "");
  return Object.hasOwn(READ_ROOTS, id) ? READ_ROOTS[id] : [];
}

function underRoot(path, roots) {
  return !path.includes("..") && roots.some((r) => path === r || path.startsWith(`${r}/`));
}

function keptOption(verb, option) {
  const [word, value] = option;
  if (verb === "cat") return CAT_FLAGS.test(word);
  if (option.length === 2) return (word === "-n" || word === "-c") && COUNT.test(value ?? "");
  return COUNT_FLAG.test(word);
}

// An exec step lists the options before the files, the only place Kit's
// grants take them.
function readSteps(words, dir, roots) {
  const verb = words[0];
  const options = [];
  const files = [];
  for (let i = 1; i < words.length; i++) {
    const w = words[i];
    if (verb !== "cat" && VALUED.has(w)) options.push([w, words[++i]]);
    else if (w.startsWith("-")) options.push([w]);
    else files.push(w);
  }
  if (!files.every((f) => PLAIN.test(f))) return [{ exec: words.join(" ") }];
  const paths = files.map((f) => inDir(dir, f));
  if (paths.length > 0 && paths.every((p) => underRoot(p, roots))) {
    const lead = options.every((o) => keptOption(verb, o)) ? [verb, ...options.flat()] : ["cat"];
    return [{ exec: [...lead, ...paths].join(" ") }];
  }
  return paths.map((p) => ({ read: p }));
}

// The calls a refused line becomes, in order: {exec: command} or {read: path}.
// workdir is the exec call's own working directory, the start of any cd.
export function steps(command, workdir, agentId) {
  const roots = rootsOf(agentId);
  const { parts } = parseCommand(String(command ?? ""));
  let dir = typeof workdir === "string" && workdir.startsWith("/") && PLAIN.test(workdir) ? posix.normalize(workdir) : null;
  const out = [];
  parts.forEach((part, i) => {
    const text = expandHome(stripRedirects(part.text));
    if (text === "") return;
    const words = text.split(" ");
    if (words[0] === "cd") {
      // A cd inside a pipeline runs in a subshell and moves nothing.
      if (!part.afterPipe && !parts[i + 1]?.afterPipe) dir = cdTarget(words, dir);
      return;
    }
    // A filter on the output, which the run reads whole, or a separator.
    if (part.afterPipe || SEPARATOR_VERBS.has(words[0])) return;
    if (READERS.has(words[0])) out.push(...readSteps(words, dir, roots));
    else out.push(execStep(words, dir));
  });
  return out;
}

const CHAINED =
  "A scheduled run cannot chain commands, redirect output or start with cd: nobody is there to approve a command line of several parts, so OpenClaw would deny the whole call.";
const TILDE = `A scheduled run cannot use ~ for the home folder: OpenClaw runs no ~ unasked and nobody is there to approve it, so it would deny the call. Write the home folder as ${HOME}.`;

export function refusal(list, head = CHAINED) {
  if (list.length === 0) {
    return `${head} Send nothing for this line; your next call must hold exactly one command.`;
  }
  const lines = list.map((s, i) => `${i + 1}. ${s.read !== undefined ? `read tool: ${s.read}` : s.exec}`).join("\n");
  return `${head} Make each numbered step its own tool call and read each result whole. Send a command as one exec call, exactly as written: add no cd, echo, pipe or redirect. For a step that starts with read tool, call the read tool with that path instead of exec:\n${lines}`;
}

// Returns {allow: true} or {allow: false, kind, reason}, kind "compound" or
// "home". A single command that names the home folder as ~ is refused too:
// OpenClaw would deny it unasked, while the same command with the full path
// can match a grant.
export function decide(command, workdir, agentId) {
  const text = String(command ?? "");
  const { chained } = parseCommand(text);
  const opensWithCd = /^\s*cd(\s|$)/.test(text);
  if (chained || opensWithCd) return { allow: false, kind: "compound", reason: refusal(steps(text, workdir, agentId)) };
  if (expandHome(text) !== text) return { allow: false, kind: "home", reason: refusal(steps(text, workdir, agentId), TILDE) };
  return { allow: true };
}
