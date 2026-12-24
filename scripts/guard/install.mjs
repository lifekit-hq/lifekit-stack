#!/usr/bin/env node
// Installs lifekit-guard for the current user: copies the hook's three files next to Claude Code's user hooks and
// registers one PreToolUse entry in ~/.claude/settings.json. The settings file is read, merged and
// written back, never replaced, so another change to it (a hook, an allow rule) survives, and a
// second run changes nothing. `--check` only reports. Infinitary runs the hook only after the
// captain turns it on in Settings, General, Hooks.
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

// The hook is three files, each under the K3 cap. Infinitary keeps a copy of each file the command
// names, so the command names all three, and the hook finds the two modules among its own arguments.
export const FILES = ['lifekit-guard.mjs', 'lifekit-guard-shell.mjs', 'lifekit-guard-judge.mjs'];
export const COMMAND = `node ${FILES.map((f) => `~/.claude/hooks/${f}`).join(' ')}`;
// What the single-file hook registered; an install replaces it, or the old entry would run beside the new.
const OLD_COMMAND = 'node ~/.claude/hooks/lifekit-guard.mjs';
export const MATCHER = 'Bash|Read|Grep';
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
  const present = out.hooks.PreToolUse.some((g) => (g.hooks ?? []).some((h) => h.command === COMMAND));
  let replaced = false;
  for (const g of out.hooks.PreToolUse) for (const h of g.hooks ?? []) if (h.command === OLD_COMMAND) { h.command = COMMAND; replaced = true; }
  if (!present && !replaced) out.hooks.PreToolUse.push({ matcher: MATCHER, hooks: [{ type: 'command', command: COMMAND, timeout: 10 }] });
  return { settings: out, changed: !present };
}

function main() {
  const home = process.env.LIFEKIT_GUARD_HOME ?? os.homedir();
  const check = process.argv.includes('--check');
  const srcDir = path.dirname(fileURLToPath(import.meta.url));
  const dstDir = path.join(home, '.claude', 'hooks');
  const file = path.join(home, '.claude', 'settings.json');
  const wanted = FILES.map((f) => ({ dst: path.join(dstDir, f), want: fs.readFileSync(path.join(srcDir, f)) }));
  const sameBytes = wanted.every((w) => fs.existsSync(w.dst) && fs.readFileSync(w.dst).equals(w.want));
  const haveHook = sameBytes && wanted.every((w) => !executable(w.dst));
  const current = fs.existsSync(file) ? JSON.parse(fs.readFileSync(file, 'utf8')) : {};
  const { settings, changed } = register(current);
  const hookState = haveHook ? 'current' : sameBytes ? 'executable, which Windows cannot keep' : 'differs';
  console.log(`hook files: ${hookState}; settings entry: ${changed ? 'missing' : 'present'}`);
  if (check) process.exit(haveHook && !changed ? 0 : 1);
  if (!haveHook) {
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
