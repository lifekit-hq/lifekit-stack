#!/usr/bin/env node
// lifekit-guard: a Claude Code PreToolUse hook that answers "ask" before a crewmate
//   - deletes production data (docker volumes, files under the data roots),
//   - changes the production host outside a deploy (stop/restart of production
//     containers and units, reboot, mkfs, dd to a device, tailscale serve, funnel, down, logout,
//     up and set, docker compose up), or
//   - reads, copies or decodes a secret file.
// Read-only commands and the crew's own throwaway work (containers it started, edits inside its own
// folders, greps and help reads) answer nothing, so the call runs. It never answers deny or exits 2:
// the captain's yes on Infinitary's consent card lets the exact call through, once.
// Design and limits: docs/runbook.md, "Guard hook (production and secret files)".
//
// Three files with no dependency beyond node: this one, lifekit-guard-shell.mjs and
// lifekit-guard-judge.mjs. Infinitary keeps a copy of only the files its command line names, so the
// command names all three and the two modules are found by name among its words (see `sibling`).
// It runs under cmd.exe on Windows as under sh on Linux.
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';

// Infinitary keeps a copy of each file the hook's command names, each in a folder of its own, so a
// sibling module cannot be a relative import: it is found by its name among the command's words, and
// beside this file when the hook runs from the repository (the tests).
const sibling = (name) => import(pathToFileURL(process.argv.find((a) => path.basename(a) === name) ?? path.join(path.dirname(fileURLToPath(import.meta.url)), name)).href);

// A module that is missing or will not load must not end the process before main: node's exit 1 lets the
// call go on unguarded, so the failure is kept and main answers ask on every call.
let loadError = null;
let { ARG_STARTS, INTERPRETERS, POLICY, SHELLS, base, daemonOf, interpreterScripts, judgeHost, makeEnv, parseShell, relate, scratchKeys, secretHit, shQuote, shellScriptAt, standsIn, stripWrappers, toPath, trackVariables, withParams, editCall, judgeData, judgeDocker, judgePaths, localDocker, makeEnvPath, memoDocker, readLiterals, readOnlyCall, readText, underData } = {};
try {
  ({ ARG_STARTS, INTERPRETERS, POLICY, SHELLS, base, daemonOf, interpreterScripts, judgeHost, makeEnv, parseShell, relate, scratchKeys, secretHit, shQuote, shellScriptAt, standsIn, stripWrappers, toPath, trackVariables, withParams } = await sibling('lifekit-guard-shell.mjs'));
  ({ editCall, judgeData, judgeDocker, judgePaths, localDocker, makeEnvPath, memoDocker, readLiterals, readOnlyCall, readText, underData } = await sibling('lifekit-guard-judge.mjs'));
} catch (e) { loadError = e; }
export { POLICY, localDocker, makeEnv, parseShell, relate };

function judgeArgs(words, ctx, v) {
  words.forEach(({ text }, k) => {
    const rest = words.slice(k); const lines = [text, /^-[^=]*=/.test(text) && text.replace(/^-[^=]*=/, '')];
    if (k < ARG_STARTS) lines.push(rest.map((w) => (w.dynamic ? w.text : shQuote(w.text))).join(' '), rest.map((w) => w.text).join(' '));
    for (const line of lines) if (line) judgeText(line, ctx, v);
  });
}


function judgeSegment(seg, ctx, v) {
  trackVariables(seg, ctx);
  const { env } = ctx;
  const { words, assignments, sudo } = stripWrappers(seg.words, { ...ctx.assignments });
  // What the shell exported before a sudo is not in the environment sudo gives its command.
  const view = sudo ? { ...ctx, vars: Object.fromEntries(Object.entries(ctx.vars).filter(([k]) => !/^(PATH|HOME|XDG_CONFIG_HOME|SOPS_\w+|COMPOSE_\w+)$/.test(k))) } : ctx;
  const named = (n) => assignments[n] ?? ctx.vars[n];
  const daemon = named('DOCKER_CONTEXT') != null ? 'remote' : named('DOCKER_HOST') != null ? daemonOf(named('DOCKER_HOST')) : ctx.daemon;
  // What a shell wrapper or `eval` runs inherits the assignments written before it.
  const inherit = { ...view, assignments: sudo ? { ...assignments } : { ...ctx.assignments, ...assignments }, daemon };
  const cwd = ctx.cwd;

  // Redirections: a read from a secret path, or any `>` overwrite of data under a production root.
  for (const r of seg.redirs) {
    const p = r.op === '<<<' ? null : toPath(r.target, env, cwd);
    if (r.op === '<<<') seg.herestring = r.target.text;
    else if (r.op === '<') {
      const hit = p && secretHit(p, env); if (hit) v.add(`reads secret path ${p} (${hit}) through a redirect`);
    } else if (p && ctx.hostRules && (r.op === '>' || r.op === '>|')) {
      const root = underData(p, env);
      if (root && relate(p, root) === 'inside') v.add(`overwrites ${p} under production data root ${root}`);
    }
  }
  if (!words.length) return;

  const cmd = words[0].text === 'sudo-shell' ? 'sudo-shell' : base(words[0].text);
  const args = words.slice(1);
  const texts = args.map((a) => a.text);

  if (cmd === 'sudo-shell') { v.add('opens a root shell through sudo, whose commands the hook cannot read'); return; }

  if (SHELLS.has(cmd)) {
    // -c's script gets the words after it as $0, $1, ...; -s reads its script from stdin and gets the
    // words after it as $1, ...; with neither, the first operand is a script file, which the hook cannot read.
    const at = shellScriptAt(texts); const si = at < 0 ? texts.findIndex((t) => /^-[a-z]*s[a-z]*$/.test(t)) : -1;
    const script = at >= 0 ? texts[at] : seg.heredoc ?? seg.herestring;
    const params = at >= 0 ? args.slice(at + 1) : si >= 0 ? [words[0], ...args.slice(si + 1).filter((w, k) => k || w.text !== '--')] : [];
    if (script != null) for (const s of [script, ...withParams(script, params)]) judgeText(s, inherit, v);
    if (at < 0 && si < 0) judgePaths(cmd, args, texts, env, cwd, v);
    return;
  }
  if (cmd === 'eval') { judgeText(texts.join(' '), inherit, v); return; }
  if (cmd === 'cd' || cmd === 'pushd') {
    const target = args.find((a) => !a.text.startsWith('-')); const p = target && toPath(target, env, cwd);
    if (p) ctx.cwd = p;
    return;
  }
  const key = Object.hasOwn(INTERPRETERS, cmd) ? cmd : cmd.replace(/[0-9.]+$/, '');
  const lang = Object.hasOwn(INTERPRETERS, key) ? INTERPRETERS[key] : null;
  if (lang) {
    // With no script option the interpreter reads its script from stdin: a heredoc or a here-string.
    const { scripts, at, end } = interpreterScripts(texts, lang); const stdin = seg.heredoc ?? seg.herestring;
    const fromStdin = !scripts.length && stdin != null;
    if (fromStdin) scripts.push(stdin);
    const readOnly = scripts.length > 0 && readOnlyCall(seg, words, ctx, key, scripts, fromStdin);
    if (scripts.length > 0 && !readOnly && editCall(seg, words, ctx, key, scripts)) return;
    for (const script of scripts) judgeScript(script, inherit, v, key, readOnly);
    // An inline script's arguments follow its text, or the `-` that reads it from stdin. A read-only
    // call can only print them. Every word but the script's text is read for paths, as any command's.
    const dash = fromStdin ? texts.indexOf('-') : -1;
    if (!readOnly) judgeArgs(end ? args.slice(end) : dash >= 0 ? args.slice(dash + 1) : [], inherit, v);
    const rest = args.filter((_, k) => !at.has(k));
    judgePaths(cmd, rest, rest.map((a) => a.text), env, cwd, v);
    return;
  }
  if (cmd === 'docker' || cmd === 'podman' || cmd === 'docker-compose') {
    const viaXargs = seg.words.some((w) => base(w.text) === 'xargs');
    judgeDocker(cmd, args, env, cwd, v, { daemon, hostRules: ctx.hostRules, ctx: view, seg, viaXargs, assignments });
  }

  if (standsIn(seg, words, assignments, ctx)) return;
  judgeHost(cmd, args, texts, v, ctx.hostRules, !sudo && scratchKeys(assignments, ctx));
  // Production data lives on the VPS, not on a PC.
  if (ctx.hostRules) judgeData(cmd, args, texts, env, cwd, v);
  judgePaths(cmd, args, texts, env, cwd, v);
}


// Judges the commands a script visibly runs and the paths it names. Each literal is read as a command
// line, since os.system("sudo reboot") or a variable holding it runs it, unless a read-only call only
// compares text against it. Each is read for secret paths, and backticks and Perl's qx always run.
function judgeScript(script, ctx, v, lang, readOnly) {
  const quoted = [...script.matchAll(/"((?:[^"\\]|\\.)*)"|'((?:[^'\\]|\\.)*)'/g)];
  const { lists, tests } = readLiterals(script, quoted, lang);
  const literals = quoted.map((m, n) => ({ text: m[1] ?? m[2], runs: !(readOnly && tests.has(n)) }));
  for (const m of script.matchAll(/qx\s*[{(\[<]([^})\]>]*)[})\]>]|`([^`]*)`/g)) literals.push({ text: m[1] ?? m[2], runs: true });
  for (const { text, runs } of literals) {
    for (const piece of text.split(/[\s:,]+/)) {
      if (!piece.startsWith('/') && !piece.startsWith('~')) continue;
      const p = makeEnvPath(piece, ctx.env);
      const hit = secretHit(p, ctx.env, { recursive: false });
      if (hit) v.add(`a script names secret path ${p} (${hit})`);
    }
    if (runs) judgeText(text, ctx, v);
  }
  for (const words of lists) judgeText(words.join(' '), ctx, v);
}

export function judgeText(text, ctx, v) {
  if ((ctx.depth = (ctx.depth ?? 0) + 1) > 8) return;
  const segments = parseShell(text);
  const sub = { ...ctx, cwd: ctx.cwd, assignments: { ...ctx.assignments }, vars: { ...ctx.vars }, segments };
  for (const seg of segments) {
    for (const n of seg.nested) judgeText(n, sub, v);
    judgeSegment(seg, sub, v);
  }
  ctx.depth -= 1;
}

// ---------- hook entry ----------


export function evaluate(input, { home = os.homedir(), platform = process.platform, docker = localDocker, readText: read = readText } = {}) {
  const tool = input.tool_name;
  const ti = input.tool_input ?? {};
  const cwd = input.cwd || process.cwd();
  const env = makeEnv(home, cwd);
  const v = new Set();
  const ctx = { env, cwd: env.cwd, assignments: {}, vars: {}, daemon: process.env.DOCKER_CONTEXT ? 'remote' : daemonOf(process.env.DOCKER_HOST), hostRules: platform !== 'win32', depth: 0, docker: memoDocker(docker), readText: read, written: new Set(), executable: new Set(), heredocs: new Map(),
    created: { vars: new Set() }, unreadable: new Set() };
  if (tool === 'Bash' && typeof ti.command === 'string') judgeText(ti.command, ctx, v);
  else if (tool === 'Read' || tool === 'NotebookRead') {
    const p = ti.file_path ?? ti.notebook_path;
    if (typeof p === 'string') { const abs = toPath({ text: p, dynamic: false }, env, env.cwd); const hit = abs && secretHit(abs, env); if (hit) v.add(`the Read tool reads secret path ${abs} (${hit})`); }
  } else if (tool === 'Grep') {
    if (typeof ti.path === 'string') { const abs = toPath({ text: ti.path, dynamic: false }, env, env.cwd); const hit = abs && secretHit(abs, env, { recursive: true }); if (hit) v.add(`the Grep tool searches ${abs}, which holds secret path ${hit}`); }
  }
  return [...v];
}


export function answer(items) {
  if (!items.length) return null;
  const reason = `lifekit-guard: ${items.join('; ')}. Needs the captain's yes for this exact call.`;
  return { hookSpecificOutput: { hookEventName: 'PreToolUse', permissionDecision: 'ask', permissionDecisionReason: reason } };
}


async function main() {
  let raw = '';
  for await (const chunk of process.stdin) raw += chunk;
  // Exit 1 is non-blocking for Claude Code and Infinitary, and unlike exit 0 it carries the note
  // to the crewmate, so a hook that has broken stops guarding in plain sight.
  const failOpen = (why) => { process.stderr.write(`lifekit-guard: NOT GUARDING this call: ${why}\n`); process.exitCode = 1; };
  let input;
  try { input = JSON.parse(raw); } catch (e) { return failOpen(`unreadable hook input (${e.message})`); }
  let out = null;
  if (loadError) out = answer([`a module of the hook did not load (${loadError.message}), so this call cannot be judged`]);
  else try { out = answer(evaluate(input)); } catch (e) { return failOpen(e?.message ?? String(e)); }
  if (out) process.stdout.write(`${JSON.stringify(out)}\n`);
}

if (path.basename(process.argv[1] ?? '') === 'lifekit-guard.mjs') await main();
