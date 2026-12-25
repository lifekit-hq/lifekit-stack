#!/usr/bin/env node
// Installs lifekit-guard for the current user: copies the hook's one file next to Claude Code's user hooks and
// registers one PreToolUse entry in ~/.claude/settings.json. The settings file is read, merged and
// written back, never replaced, so another change to it (a hook, an allow rule) survives, and a
// second run changes nothing. `--check` only reports. Infinitary runs the hook only after the
// captain turns it on in Settings, General, Hooks.
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

export const FILE = 'lifekit-guard.mjs';
export const COMMAND = `node ~/.claude/hooks/${FILE}`;
// The earlier hook was three files; its command is replaced by an
// install, or the old entry would run beside the new one. Its two modules are deleted from the hooks folder.
const OLD_MODULES = ['lifekit-guard-shell.mjs', 'lifekit-guard-judge.mjs'];
const OLD_COMMANDS = [`${COMMAND} ${OLD_MODULES.map((f) => `~/.claude/hooks/${f}`).join(' ')}`];
export const MATCHER = 'Bash|Read|Edit|Write|Grep';
// The hook runs as `node <file>`, so it needs no executable bit, and it must not carry one.
// Infinitary carries a turned-on hook's file to each computer that runs crew work, and that
// set's fingerprint includes each file's executable bit. Windows keeps no executable bit, so an
// executable hook made the PC refuse the whole set. Every call the hook covers then stopped
// there, because its kept copy was missing.
const HOOK_MODE = 0o644;

const executable = (file) => process.platform !== 'win32' && (fs.statSync(file).mode & 0o111) !== 0;

// Returns the settings with the guard registered once; `changed` says whether it had to add it.
export function register(settings) {
  const out = structuredClone(settings);
  out.hooks ??= {};
  out.hooks.PreToolUse ??= [];
  const guards = out.hooks.PreToolUse.filter((g) => (g.hooks ?? []).some((h) => h.command === COMMAND || OLD_COMMANDS.includes(h.command)));
  const current = guards.length === 1 && guards[0].matcher === MATCHER && guards[0].hooks.length === 1 && guards[0].hooks[0].command === COMMAND;
  if (current) return { settings: out, changed: false };
  // Another hook sharing a group with the old entry stays; only the guard's own command and matcher change.
  for (const g of guards) { g.hooks = g.hooks.filter((h) => h.command !== COMMAND && !OLD_COMMANDS.includes(h.command)); }
  out.hooks.PreToolUse = out.hooks.PreToolUse.filter((g) => !guards.includes(g) || g.hooks.length > 0);
  out.hooks.PreToolUse.push({ matcher: MATCHER, hooks: [{ type: 'command', command: COMMAND, timeout: 10 }] });
  return { settings: out, changed: true };
}

function main() {
  const home = process.env.LIFEKIT_GUARD_HOME ?? os.homedir();
  const check = process.argv.includes('--check');
  const srcDir = path.dirname(fileURLToPath(import.meta.url));
  const dstDir = path.join(home, '.claude', 'hooks');
  const file = path.join(home, '.claude', 'settings.json');
  const wanted = [{ dst: path.join(dstDir, FILE), want: fs.readFileSync(path.join(srcDir, FILE)) }];
  const leftovers = OLD_MODULES.map((f) => path.join(dstDir, f)).filter((f) => fs.existsSync(f));
  const sameBytes = wanted.every((w) => fs.existsSync(w.dst) && fs.readFileSync(w.dst).equals(w.want));
  const haveHook = sameBytes && leftovers.length === 0 && wanted.every((w) => !executable(w.dst));
  const current = fs.existsSync(file) ? JSON.parse(fs.readFileSync(file, 'utf8')) : {};
  const { settings, changed } = register(current);
  const hookState = haveHook ? 'current' : sameBytes && leftovers.length ? 'old modules still present' : sameBytes ? 'executable, which Windows cannot keep' : 'differs';
  console.log(`hook files: ${hookState}; settings entry: ${changed ? 'missing' : 'present'}`);
  if (check) process.exit(haveHook && !changed ? 0 : 1);
  if (!haveHook) {
    for (const f of leftovers) fs.rmSync(f);
    fs.mkdirSync(dstDir, { recursive: true });
    for (const w of wanted) {
      if (!fs.existsSync(w.dst) || !fs.readFileSync(w.dst).equals(w.want)) fs.writeFileSync(w.dst, w.want, { mode: HOOK_MODE });
      // The write's mode applies only to a new file; an earlier install left an executable one.
      fs.chmodSync(w.dst, HOOK_MODE);
    }
  }
  if (changed) {
    if (fs.existsSync(file)) fs.copyFileSync(file, `${file}.bak-lifekit-guard`);
    const tmp = `${file}.tmp-lifekit-guard`;
    fs.writeFileSync(tmp, `${JSON.stringify(settings, null, 2)}\n`);
    fs.renameSync(tmp, file);
  }
  console.log('installed');
}

if (path.basename(process.argv[1] ?? '') === 'install.mjs') main();
