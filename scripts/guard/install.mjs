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
  const haveHook = fs.existsSync(dst) && fs.readFileSync(dst).equals(want);
  const current = fs.existsSync(file) ? JSON.parse(fs.readFileSync(file, 'utf8')) : {};
  const { settings, changed } = register(current);
  console.log(`hook file: ${haveHook ? 'current' : 'differs'}; settings entry: ${changed ? 'missing' : 'present'}`);
  if (check) process.exit(haveHook && !changed ? 0 : 1);
  if (!haveHook) { fs.mkdirSync(dstDir, { recursive: true }); fs.writeFileSync(dst, want, { mode: 0o755 }); }
  if (changed) {
    if (fs.existsSync(file)) fs.copyFileSync(file, `${file}.bak-lifekit-guard`);
    const tmp = `${file}.tmp-lifekit-guard`;
    fs.writeFileSync(tmp, `${JSON.stringify(settings, null, 2)}\n`);
    fs.renameSync(tmp, file);
  }
  console.log('installed');
}

if (path.basename(process.argv[1] ?? '') === 'install.mjs') main();
