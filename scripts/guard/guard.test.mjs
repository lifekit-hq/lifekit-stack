// Intent: the captain's ask that Infinitary raises a consent card before a crewmate deletes
// production data, changes the host outside a deploy or reads a secret file, and nothing for
// read-only commands. Commands are real ones from fleet-policy's tests (fixtures.json).
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync, rmSync, existsSync } from 'node:fs';
import path from 'node:path';
import { spawnSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import { evaluate, answer } from './lifekit-guard.mjs';

const fx = JSON.parse(readFileSync(new URL('./fixtures.json', import.meta.url), 'utf8'));
const HOME = '/home/denys';
const call = (command, cwd = '/home/denys/work') => evaluate({ tool_name: 'Bash', tool_input: { command }, cwd }, { home: HOME });

for (const [kind, cmds] of Object.entries(fx.ask)) {
  for (const c of cmds) test(`asks (${kind}): ${c.split('\n')[0]}`, () => assert.ok(call(c).length > 0, `no ask for: ${c}`));
}
for (const c of fx.allow) {
  test(`runs without a card: ${c.split('\n')[0]}`, () => assert.deepEqual(call(c), [], `asked for: ${c}`));
}

test('Read, Grep: secret paths ask, public keys and ordinary files do not', () => {
  const r = (tool, input) => evaluate({ tool_name: tool, tool_input: input, cwd: '/home/denys/work' }, { home: HOME });
  assert.ok(r('Read', { file_path: '/srv/lifekit-secrets/stack.env' }).length);
  assert.ok(r('Read', { file_path: '/home/denys/.ssh/id_ed25519' }).length);
  assert.ok(r('Read', { file_path: '/home/denys/.claude/.credentials.json' }).length);
  assert.ok(r('Read', { file_path: '/etc/shadow' }).length);
  assert.ok(r('Grep', { pattern: 'x', path: '/home/denys/.config/sops' }).length);
  assert.ok(r('Grep', { pattern: 'x', path: '/srv' }).length);
  assert.deepEqual(r('Read', { file_path: '/home/denys/.ssh/id_ed25519.pub' }), []);
  assert.deepEqual(r('Read', { file_path: '/home/denys/work/AGENTS.md' }), []);
  assert.deepEqual(r('Grep', { pattern: 'x' }), []);
});

test('Windows-style Read paths of the PC resolve to the same secret roots', () => {
  const r = evaluate({ tool_name: 'Read', tool_input: { file_path: 'C:\\Users\\denys\\.ssh\\id_ed25519' }, cwd: 'C:\\Users\\denys\\work' }, { home: 'C:\\Users\\denys' });
  assert.equal(r.length, 1);
});

test('the answer is ask, never deny', () => {
  const out = answer(call('sudo reboot'));
  assert.equal(out.hookSpecificOutput.permissionDecision, 'ask');
  assert.equal(answer([]), null);
});

const script = fileURLToPath(new URL('./lifekit-guard.mjs', import.meta.url));
const run = (stdin) => spawnSync(process.execPath, [script], { input: stdin, encoding: 'utf8' });

test('as a process: ask exits 0 with the ask JSON; a read-only call prints nothing', () => {
  const asked = run(JSON.stringify({ tool_name: 'Bash', tool_input: { command: 'sudo systemctl restart docker' }, cwd: '/tmp' }));
  assert.equal(asked.status, 0);
  assert.equal(JSON.parse(asked.stdout).hookSpecificOutput.permissionDecision, 'ask');
  const quiet = run(JSON.stringify({ tool_name: 'Bash', tool_input: { command: 'systemctl status docker' }, cwd: '/tmp' }));
  assert.equal(quiet.status, 0);
  assert.equal(quiet.stdout, '');
});

test('as a process: unreadable input lets the call run (non-blocking exit 1) and says so on stderr', () => {
  const r = run('not json');
  assert.equal(r.status, 1);
  assert.equal(r.stdout, '');
  assert.match(r.stderr, /NOT GUARDING/);
});

test('on Denys-PC (win32) production rules stay quiet, secret reads and remote daemons still ask', () => {
  const pc = (command) => evaluate({ tool_name: 'Bash', tool_input: { command }, cwd: '/home/denys/work' }, { home: HOME, platform: 'win32' });
  for (const c of ['docker compose down', 'docker stop compose-grafana-1', 'docker volume rm foo', 'sudo systemctl restart docker', 'rm -rf /srv/memory/x', 'cat /dev/null > /srv/memory/x']) {
    assert.deepEqual(pc(c), [], c);
  }
  for (const c of ['cat ~/.ssh/id_ed25519', 'DOCKER_HOST=ssh://root@box docker stop compose-grafana-1', 'docker -H tcp://h:2375 volume rm foo', 'docker exec c printenv']) {
    assert.ok(pc(c).length, c);
  }
});

import { register, COMMAND } from './install.mjs';
import { chmodSync, mkdtempSync, mkdirSync, statSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

test('installer: keeps the other hooks and settings, adds the guard once', () => {
  const existing = { permissions: { allow: ['Bash(x)'] }, hooks: { PreToolUse: [{ matcher: 'Write', hooks: [{ type: 'command', command: 'other.sh' }] }], Stop: [{ hooks: [] }] } };
  const first = register(existing);
  assert.equal(first.changed, true);
  assert.equal(first.settings.hooks.PreToolUse.length, 2);
  assert.deepEqual(first.settings.permissions, existing.permissions);
  assert.equal(first.settings.hooks.PreToolUse[1].hooks[0].command, COMMAND);
  const second = register(first.settings);
  assert.equal(second.changed, false);
  assert.deepEqual(second.settings, first.settings);
});

test('installer as a process: writes into a scratch home and a second run is a no-op', () => {
  const home = mkdtempSync(join(tmpdir(), 'guard-home-'));
  mkdirSync(join(home, '.claude'));
  writeFileSync(join(home, '.claude', 'settings.json'), JSON.stringify({ env: { A: '1' } }));
  const install = fileURLToPath(new URL('./install.mjs', import.meta.url));
  const go = (...a) => spawnSync(process.execPath, [install, ...a], { env: { ...process.env, LIFEKIT_GUARD_HOME: home }, encoding: 'utf8' });
  assert.equal(go('--check').status, 1);
  assert.equal(go().status, 0);
  assert.equal(go('--check').status, 0);
  const s = JSON.parse(readFileSync(join(home, '.claude', 'settings.json'), 'utf8'));
  assert.equal(s.env.A, '1');
  assert.equal(s.hooks.PreToolUse[0].matcher, 'Bash|Read|Grep');
});

// Intent: the bug where the turned-on hook stopped every Bash call on Denys-PC. The installer
// left the hook executable, and Windows cannot keep that bit, so the PC refused the copy
// Infinitary sent it. The hook runs as `node <file>` and needs no executable bit.
test('installer as a process: leaves the hook without an executable bit, and clears one an earlier install left', () => {
  const home = mkdtempSync(join(tmpdir(), 'guard-home-'));
  const install = fileURLToPath(new URL('./install.mjs', import.meta.url));
  const go = (...a) => spawnSync(process.execPath, [install, ...a], { env: { ...process.env, LIFEKIT_GUARD_HOME: home }, encoding: 'utf8' });
  const hook = join(home, '.claude', 'hooks', 'lifekit-guard.mjs');
  const execBits = () => statSync(hook).mode & 0o111;
  assert.equal(go().status, 0);
  assert.equal(execBits(), 0);
  chmodSync(hook, 0o755);
  const checked = go('--check');
  assert.equal(checked.status, 1);
  assert.match(checked.stdout, /hook file: executable/);
  assert.equal(go().status, 0);
  assert.equal(execBits(), 0);
  assert.equal(go('--check').status, 0);
  assert.ok(readFileSync(hook).equals(readFileSync(script)), 'the hook bytes are the source bytes');
});

// Intent: crew npm runs in Denys-PC's WSL never pick up the captain's gh token (the WSL home has a
// ~/.local/bin/npm shim that exports `gh auth token`), enforced in one entry rather than by each crewmate.
const crewWsl = fileURLToPath(new URL('./crew-wsl.sh', import.meta.url));
test('crew-wsl: runs a command with no inherited tokens and a PATH without ~/.local/bin', { skip: process.platform === 'win32' }, () => {
  const home = mkdtempSync(path.join(tmpdir(), 'crew-wsl-'));
  try {
    mkdirSync(path.join(home, '.local', 'bin'), { recursive: true });
    mkdirSync(path.join(home, '.nvm', 'versions', 'node', 'v22.24.0', 'bin'), { recursive: true });
    mkdirSync(path.join(home, '.nvm', 'versions', 'node', 'v24.21.0', 'bin'), { recursive: true });
    const r = spawnSync('sh', [crewWsl, 'env'], {
      encoding: 'utf8',
      env: { PATH: `${home}/.local/bin:/usr/bin:/bin`, HOME: home, NODE_AUTH_TOKEN: 'leak1', GH_TOKEN: 'leak2', GITHUB_TOKEN: 'leak3', NPM_TOKEN: 'leak4' },
    });
    assert.equal(r.status, 0, r.stderr);
    assert.doesNotMatch(r.stdout, /leak\d|NODE_AUTH_TOKEN|GH_TOKEN=leak|GITHUB_TOKEN/);
    const vars = Object.fromEntries(r.stdout.trim().split('\n').map((l) => [l.slice(0, l.indexOf('=')), l.slice(l.indexOf('=') + 1)]));
    assert.equal(vars.PATH, `${home}/.nvm/versions/node/v24.21.0/bin:/usr/local/bin:/usr/bin:/bin`);
    assert.equal(vars.GIT_CONFIG_GLOBAL, '/dev/null');
    assert.ok(vars.GH_CONFIG_DIR && !vars.GH_CONFIG_DIR.startsWith(home));
    assert.ok(!existsSync(vars.GH_CONFIG_DIR), 'scratch directory is removed after the command');
  } finally { rmSync(home, { recursive: true, force: true }); }
});

test('crew-wsl: --node picks a version, the command status passes through, no command is a usage error', { skip: process.platform === 'win32' }, () => {
  const home = mkdtempSync(path.join(tmpdir(), 'crew-wsl-'));
  try {
    mkdirSync(path.join(home, '.nvm', 'versions', 'node', 'v22.24.0', 'bin'), { recursive: true });
    mkdirSync(path.join(home, '.nvm', 'versions', 'node', 'v24.21.0', 'bin'), { recursive: true });
    const env = { PATH: '/usr/bin:/bin', HOME: home };
    const pick = spawnSync('sh', [crewWsl, '--node', 'v22.24.0', 'sh', '-c', 'echo $PATH; exit 3'], { encoding: 'utf8', env });
    assert.equal(pick.status, 3);
    assert.ok(pick.stdout.startsWith(`${home}/.nvm/versions/node/v22.24.0/bin:`));
    assert.equal(spawnSync('sh', [crewWsl], { encoding: 'utf8', env }).status, 64);
  } finally { rmSync(home, { recursive: true, force: true }); }
});
