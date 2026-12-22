#!/usr/bin/env node
// Installs lifekit-guard for the current user: copies the hook next to Claude Code's user hooks and
// registers one PreToolUse entry in ~/.claude/settings.json. The settings file is read, merged and
// written back, never replaced, so another change to it (a hook, an allow rule) survives, and a
// second run changes nothing. `--check` only reports. Infinitary runs the hook only after the
// captain turns it on in Settings, General, Hooks.
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

export const COMMAND = 'node ~/.claude/hooks/lifekit-guard.mjs';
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
  if (!present) out.hooks.PreToolUse.push({ matcher: MATCHER, hooks: [{ type: 'command', command: COMMAND, timeout: 10 }] });
  return { settings: out, changed: !present };
}

function main() {
  const home = process.env.LIFEKIT_GUARD_HOME ?? os.homedir();
  const check = process.argv.includes('--check');
  const src = path.join(path.dirname(fileURLToPath(import.meta.url)), 'lifekit-guard.mjs');
  const dstDir = path.join(home, '.claude', 'hooks');
  const dst = path.join(dstDir, 'lifekit-guard.mjs');
  const file = path.join(home, '.claude', 'settings.json');
  const want = fs.readFileSync(src);
  const sameBytes = fs.existsSync(dst) && fs.readFileSync(dst).equals(want);
  const haveHook = sameBytes && !executable(dst);
  const current = fs.existsSync(file) ? JSON.parse(fs.readFileSync(file, 'utf8')) : {};
  const { settings, changed } = register(current);
  const hookState = haveHook ? 'current' : sameBytes ? 'executable, which Windows cannot keep' : 'differs';
  console.log(`hook file: ${hookState}; settings entry: ${changed ? 'missing' : 'present'}`);
  if (check) process.exit(haveHook && !changed ? 0 : 1);
  if (!haveHook) {
    fs.mkdirSync(dstDir, { recursive: true });
    if (!sameBytes) fs.writeFileSync(dst, want, { mode: HOOK_MODE });
    // The write's mode applies only to a new file; an earlier install left an executable one.
    fs.chmodSync(dst, HOOK_MODE);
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
