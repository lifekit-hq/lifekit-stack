// Intent: the captain's ask that Infinitary raises a consent card before a crewmate deletes
// production data, changes the host outside a deploy or reads a secret file, and nothing for
// read-only commands or for an inline script that can start no process, whatever text it writes.
// Commands are real ones from fleet-policy's tests and the fleet's own calls (fixtures.json).
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync, rmSync, existsSync } from 'node:fs';
import path from 'node:path';
import { spawnSync } from 'node:child_process';
import { fileURLToPath } from 'node:url';
import { evaluate, answer, localDocker } from './lifekit-guard.mjs';

const fx = JSON.parse(readFileSync(new URL('./fixtures.json', import.meta.url), 'utf8'));
const HOME = '/home/denys';
// The stand-in daemon lists lifekit-vps's production containers, so a fixture naming one asks as it does live.
const production = () => daemon({ 'identity-logto-1': { found: true, restart: 'unless-stopped', project: 'identity', dir: '/srv/lifekit-stack/identity' } });
const call = (command, cwd = '/home/denys/work') => evaluate({ tool_name: 'Bash', tool_input: { command }, cwd }, { home: HOME, docker: production() });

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
  assert.match(checked.stdout, /hook files: executable/);
  assert.equal(go().status, 0);
  assert.equal(execBits(), 0);
  assert.equal(go('--check').status, 0);
  assert.ok(readFileSync(hook).equals(readFileSync(script)), 'the hook bytes are the source bytes');
});

// Intent: the captain's ask (SCR-434, part guard-hook-scratch) that the hook stops holding the crew's
// own throwaway work: containers the task started, edits inside the task's own folders whose text names
// a held path or command, and greps or help reads whose pattern names one. Real production changes,
// data-root deletes and secret-file reads keep asking. The fixtures are the 75 holds of Dec 17 to Dec 24
// (holds-dec17-24.json): 44 false holds and 31 real ones.
const holds = JSON.parse(readFileSync(new URL('./holds-dec17-24.json', import.meta.url), 'utf8'));
// A daemon's answers in the shape the adapter returns. `containers` are the throwaway ones of the fixtures and
// the production ones of lifekit-vps; a name it does not list is not found. `ps` answers the two listings the
// fixtures pipe into xargs: the dotnet build containers of row 10 and an empty volume filter of row 32.
const SCRATCH_IDS = ['0d0e9631458d', '44ca3c575119', 'af11bf3c257d'];
const BENIGN = { name: 'dep', services: { a: { image: 'alpine', volumes: [{ type: 'volume', source: 'cache', target: '/c' }] } }, volumes: { cache: { name: 'dep_cache' } } };
// What compose prints for a project, worked out from the texts it is handed (the few forms the tests use):
// a bind for each /srv path or ${D:-./data} source, and the volume options written under `data`.
const fromText = ({ files, environment, projectDir }) => {
  const text = files.join('\n').replace(/\\x2f/g, '/');
  const sources = [...text.matchAll(/(\/srv[^\s"':]*)/g)].map((m) => m[1]);
  for (const m of text.matchAll(/\$\{(\w+):-([^}]*)\}/g)) {
    const v = environment[m[1]] ?? m[2];
    sources.push(v.startsWith('/') ? v : `${projectDir}/${v.replace(/^\.\//, '')}`);
  }
  return {
    name: 'dep',
    services: { a: { image: 'alpine', volumes: sources.map((source) => ({ type: 'bind', source, target: '/x' })) } },
    volumes: /driver_opts/.test(text) ? { data: { name: 'dep_data', driver: 'local', driver_opts: { device: '/srv/openclaw/state' } } } : {},
  };
};
const daemon = (extra = {}, config = fromText) => {
  const known = { ...holds.containers, ...extra };
  const all = [
    ...holds.compose.map((c) => ({ id: `p${c.name}`, ...c })),
    ...Object.entries(known).filter(([, v]) => v.found && !v.project).map(([name, v]) => ({
      id: SCRATCH_IDS.includes(name) ? name : `s${name}`, name, image: SCRATCH_IDS.includes(name) ? 'mcr.microsoft.com/dotnet/sdk:8.0' : 'alpine', project: '', dir: '',
    })),
  ];
  return {
    inspect: (names) => Object.fromEntries(names.map((n) => [n, known[n] ?? (all.some((r) => r.name === n || r.id.startsWith(n)) ? { found: true, restart: 'unless-stopped', project: 'x', dir: '/srv/x' } : { found: false })])),
    all: () => all,
    config: (input) => (typeof config === 'function' ? config(input) : config),
    ps: (args) => {
      const joined = args.join(' ');
      if (/volume=|status=exited/.test(joined)) return '';
      const format = /--format\s+(\S.*?)(?= -|$)/.exec(joined)?.[1]?.replace(/^['"]|['"]$/g, '');
      const only = /label=|network=/.test(joined) ? all.filter((r) => r.project) : all;
      const cell = (r, k) => ({ ID: r.id, Names: r.name, Image: r.image, Status: r.project ? 'Up 3 hours' : 'Up 1 minute' })[k];
      const quiet = /(^| )-\w*q|--quiet/.test(joined);
      const table = (r) => `${r.id} ${r.image} "cmd" 1 hour ago ${cell(r, 'Status')} ${r.name}`;
      return only.map((r) => (format ? format.replace(/\{\{\.(\w+)\}\}/g, (_, k) => cell(r, k)) : quiet ? r.id : table(r))).join('\n');
    },
  };
};
const onHost = (command, cwd, docker = daemon()) => evaluate({ tool_name: 'Bash', tool_input: { command }, cwd }, { home: HOME, docker });
const TASK = '/home/denys/.config/infinitary/worktrees/dc49229c';
const TEMP = '/home/denys/.config/infinitary/crewmates/dc49229c/temp';

for (const h of holds.falseHolds) {
  test(`false hold ${h.row} (${h.task}, ${h.kind}) runs without a card`, () => assert.deepEqual(onHost(h.command, h.cwd), []));
}
for (const h of holds.realHolds) {
  test(`real hold ${h.row} (${h.task}, ${h.kind}) still asks`, () => assert.ok(onHost(h.command, h.cwd).length > 0, h.command));
}

test('containers: production ones, unknown ones and unnarrowed lists still ask', () => {
  for (const c of [
    'docker stop compose-grafana-1', 'docker rm -f openclaw-openclaw-gateway-1', 'docker restart finance-sentry-postgres',
    'docker stop -t 5 compose-grafana-1', 'docker kill -s KILL openclaw-openclaw-gateway-1',
    'docker ps -q | xargs -r docker rm -f',
    'docker ps -q --filter name=grafana | xargs docker stop', 'docker ps --format "{{.ID}} {{.Names}}" | grep openclaw | awk \'{print $1}\' | xargs docker stop',
    'docker ps --format "{{.ID}} {{.Image}}" | grep -v alpine | xargs docker stop',
    'docker rm -f $(docker ps -aq)', 'docker stop $OTHER', 'cid=$(docker ps -q | head -1); docker stop $cid',
    `cd ${TEMP} && docker compose -p compose up -d`, `docker compose -f ${TASK}/compose/docker-compose.yml up -d`,
  ]) assert.ok(onHost(c, TASK).length > 0, c);
});

test('containers: a daemon that does not answer, a remote one and an unreadable list ask', () => {
  const silent = { inspect: () => null, all: () => null, ps: () => null };
  assert.ok(onHost('docker stop scratch-a', TASK, silent).length, 'no answer');
  assert.ok(onHost('docker ps -q | xargs -r docker rm -f', TASK, silent).length, 'no list');
  for (const c of [
    'docker --context vps stop compose-grafana-1', 'docker -H ssh://root@box stop scratch-a', 'DOCKER_HOST=ssh://root@box docker stop scratch-a',
    'DOCKER_CONTEXT=vps docker rm -f scratch-a', 'podman stop compose-grafana-1',
    'export DOCKER_HOST=ssh://root@box; docker rm -f scratch-a', 'export DOCKER_CONTEXT=vps; docker rm -f scratch-a',
    "DOCKER_HOST=ssh://root@box bash -c 'docker rm -f scratch-a'", 'DOCKER_HOST=$REMOTE docker rm -f scratch-a',
    "DOCKER_HOST=ssh://root@box python3 -c 'import os, sys; os.system(sys.argv[1])' 'docker rm -f scratch-a'",
    `DOCKER_HOST=ssh://root@box python3 -c 'import os; os.system("docker rm -f scratch-a")'`,
  ]) assert.ok(onHost(c, TASK).length, c);
});

test('containers: a list piped into xargs is judged by the containers it names', () => {
  for (const c of [
    'docker ps -aq | xargs -I{} docker rm -f {}', 'docker ps -aq | xargs -n1 docker stop',
    "docker ps --format '{{.ID}} {{.Names}}' | grep -i GRAFANA | awk '{print $1}' | xargs docker stop",
    "docker ps --format '{{.ID}} {{.Names}}' | grep 'openclaw.*gateway' | awk '{print $1}' | xargs docker stop",
    "docker ps --format '{{.Names}} {{.Status}}' | grep Up | awk '{print $1}' | xargs docker stop",
    'docker ps -q --filter label=com.docker.compose.project=compose | xargs -r docker stop',
    'docker ps -a | grep alpine | xargs -r docker rm -f',
    "docker ps --format '{{.ID}} {{.Names}}' | grep --ignore-case GRAFANA | awk '{print $1}' | xargs docker stop",
    "docker ps --format '{{.ID}} {{.Names}}' | grep --extended-regexp 'scratch|grafana' | awk '{print $1}' | xargs docker stop",
    "docker ps --format '{{.ID}} {{.Names}}' | grep '[[:alpha:]]*grafana' | awk '{print $1}' | xargs docker stop",
    "docker ps --format '{{.ID}} {{.Names}}' | grep grafana | cut -d' ' -f1 | xargs docker stop",
    "docker ps --format '{{.Names}}' | grep -E 'compose-[a-z]{,20}-1' | xargs docker stop",
    "docker ps --format '{{.Names}}' | grep 'nothing\ncompose-grafana-1' | xargs docker stop",
    "docker ps --format '{{.Names}}' | grep compose | uniq -c | xargs docker stop",
    "docker ps --format '{{.Names}}' | grep compose | head -c 40 | xargs docker stop",
    "docker ps --format '{{.Names}}' | grep -f /srv/lifekit-secrets/x | xargs docker stop",
    'docker ps -q --filter network=edge | xargs -r docker stop',
  ]) assert.ok(onHost(c, TASK).length, c);
});

test('containers: names the command creates, ids it captures and no-longer-existing names run', () => {
  for (const c of [
    'docker run -d --name scratch-a alpine sleep 9; docker stop scratch-a',
    'docker rm -f x1 2>/dev/null; docker run -d --name x1 alpine sleep 9',
    'cid=$(docker create alpine); docker rm $cid',
    'docker stop -t 2 4362350a02cb',
    'docker container rm -f quizzical_bell',
  ]) assert.deepEqual(onHost(c, TASK), [], c);
});

test('containers: a compose service of the task\'s own temp folder runs, one of production does not', () => {
  const own = daemon({ 'inf-x-front-1': { found: true, restart: 'no', project: 'inf-x', dir: `${TEMP}/depstest` } });
  assert.deepEqual(onHost('docker stop inf-x-front-1', TASK, own), []);
  assert.ok(onHost('docker stop compose-grafana-1', TASK, own).length);
});

test('containers: a compose file of the task folder that names a production project, a name reused or a variable reset asks', () => {
  const dir = `${TEMP}/dep`;
  const withFile = (text) => ({ readText: (f) => (f === `${dir}/docker-compose.yml` ? text : null) });
  const run = (command, opts = {}) => evaluate({ tool_name: 'Bash', tool_input: { command }, cwd: TASK }, { home: HOME, docker: daemon(), ...opts });
  assert.deepEqual(run(`cd ${dir} && docker compose up -d`, withFile('services:\n  a:\n    image: alpine\n')), []);
  assert.ok(run(`cd ${dir} && docker compose up -d`, withFile('name: compose\nservices:\n  a:\n    image: alpine\n')).length, 'name: of the file');
  assert.ok(run(`cd ${dir} && printf 'name: openclaw\\n' > docker-compose.yml && docker compose up -d`).length, 'written in the same line');
  assert.ok(run(`cd ${dir} && cat > docker-compose.yml <<'EOF'\nname: compose\nservices: {}\nEOF\ndocker compose up -d`).length, 'heredoc');
  assert.ok(run('docker rm -f compose-grafana-1; docker run -d --name compose-grafana-1 alpine sleep 1').length, 'name reused');
  assert.ok(run('cid=$(docker run -d alpine sleep 1); cid=compose-grafana-1; docker stop $cid').length, 'variable reset');
  assert.ok(run('cid=$(docker run --rm alpine echo compose-grafana-1); docker stop $cid').length, 'attached run prints text');
  assert.ok(run('a=$(docker run -d alpine) b=$(echo compose-grafana-1); docker stop $b').length, 'another substitution of the segment');
  assert.deepEqual(run('a=$(docker run -d alpine) b=x; docker stop $a'), [], 'detached run prints the id');
  const plain = withFile('services:\n  a:\n    image: alpine\n');
  const up = `cd ${dir} && `;
  assert.ok(run(`${up}COMPOSE_PROJECT_NAME=openclaw docker compose up -d`, plain).length, 'name in the line');
  assert.ok(run(`${up}export COMPOSE_PROJECT_NAME=openclaw; docker compose up -d`, plain).length, 'exported name');
  assert.ok(run(`${up}COMPOSE_FILE=/srv/lifekit-stack/compose/openclaw-gateway/docker-compose.yml docker compose up -d`, plain).length, 'COMPOSE_FILE');
  assert.ok(run(`${up}docker compose --env-file /srv/x.env up -d`, plain).length, '--env-file');
  assert.ok(run(`${up}docker compose up -d`, withFile('name: ${P}\nservices: {}\n')).length, 'name with a variable');
  assert.ok(run(`cd ${TEMP}/_compose && docker compose up -d`, { readText: () => 'services: {}\n' }).length, 'folder name compose rewrites');
  assert.deepEqual(run(`${up}COMPOSE_PROJECT_NAME=inf-ok docker compose up -d`, plain), []);
  const mounts = (body) => run(`${up}docker compose up -d`, withFile(`services:\n  a:\n    image: alpine\n${body}`));
  assert.ok(mounts('    volumes:\n      - /srv/openclaw/config:/cfg\n').length, 'bind outside');
  assert.ok(mounts('    volumes:\n      - ${CFG:-/srv/openclaw/config}:/cfg\n').length, 'default outside');
  assert.ok(mounts('    volumes:\n      - ../../../../../../srv/lifekit-secrets:/s\n').length, 'climbing relative');
  assert.ok(mounts('    volumes:\n      - type: bind\n        source: /srv/openclaw/workspace\n        target: /w\n').length, 'long form');
  assert.ok(mounts('    env_file: /srv/lifekit-secrets/stack.env\n').length, 'env_file');
  assert.ok(mounts('    volumes:\n      - ${CFG:-./x}:/cfg\n').length === 0, 'default inside');
  assert.ok(run(`${up}CFG=/srv/openclaw/config docker compose up -d`, withFile('services:\n  a:\n    image: alpine\n    volumes:\n      - ${CFG:-./x}:/cfg\n')).length, 'variable replaces the default');
  // The stand-in answers what compose prints for spellings the YAML checks cannot read (an escaped or
  // tagged path, a block scalar item, a long source that climbs out of the folder); the hook judges that.
  const resolved = (cfg) => run(`${up}docker compose up -d`, { ...plain, docker: daemon({}, cfg) });
  const svc = (volumes) => ({ name: 'dep', services: { a: { image: 'alpine', volumes } } });
  assert.ok(resolved(svc([{ type: 'bind', source: '/srv/openclaw/state', target: '/s' }])).length, 'bind outside, however spelled');
  assert.deepEqual(resolved(svc([{ type: 'bind', source: `${dir}/data`, target: '/s' }])), []);
  assert.ok(resolved(null).length, 'compose cannot read the project');
  assert.ok(resolved({ ...svc([]), name: 'compose' }).length, 'resolved name of production');
  assert.ok(resolved({ ...svc([]), volumes: { data: { name: 'docker_grafana_data', external: true } } }).length, 'external volume');
  assert.ok(resolved({ ...svc([]), volumes: { data: { name: 'docker_grafana_data' } } }).length, 'volume named elsewhere');
  assert.deepEqual(resolved({ ...svc([]), volumes: { data: { name: 'dep_data' } } }), []);
  assert.ok(resolved({ name: 'dep', services: { a: { image: 'alpine', volumes_from: ['compose-grafana-1'] } } }).length, 'volumes_from');
  assert.ok(resolved({ ...svc([]), secrets: { k: { file: '/srv/lifekit-secrets/stack.env' } } }).length, 'secret file outside');
  assert.ok(resolved({ name: 'dep', services: { a: { image: 'alpine', devices: ['/dev/sda:/dev/x'] } } }).length, 'device');
  assert.ok(run(`${up}docker compose up -d`, { ...plain, docker: { ...daemon(), all: () => null } }).length, 'no production list');
  // Compose gets the text the line writes, not the file already on disk, and a variable the hook cannot
  // read gets a stand-in path outside the task's folders.
  const heredoc = (body) => `${up}cat > docker-compose.yml <<'EOF'\nservices:\n  a:\n    image: alpine\n${body}EOF\ndocker compose up -d`;
  assert.deepEqual(run(heredoc('')), [], 'written file without mounts');
  assert.ok(run(heredoc('    volumes:\n      - "\\x2fsrv/openclaw/state:/s"\n'), plain).length, 'written file, escaped path, benign file already on disk');
  assert.ok(run(`${up}export D=$(echo x); docker compose up -d`, withFile('services:\n  a:\n    image: alpine\n    volumes:\n      - ${D:-./data}:/d\n')).length, 'variable set from an unreadable value');
  assert.deepEqual(run(`${up}docker compose up -d`, withFile('services:\n  a:\n    image: alpine\n    volumes:\n      - ${D:-./data}:/d\n')), [], 'default read by compose itself');
  assert.ok(run(`${up}docker compose up -d`, { ...plain, docker: daemon({}, () => null) }).length, 'no file, compose fails');
  assert.ok(resolved({ ...svc([]), volumes: { data: { name: 'dep_data', driver: 'local', driver_opts: { type: 'none', o: 'bind', device: '/srv/openclaw/state' } } } }).length, 'volume with driver_opts');
  const built = (build) => resolved({ name: 'dep', services: { a: { image: 'alpine', build } } });
  assert.ok(built({ context: '/home/denys/.config/sops/age', dockerfile: 'Dockerfile' }).length, 'build context outside');
  assert.ok(built({ context: `${dir}`, ssh: ['default'] }).length, 'build ssh');
  assert.ok(built({ context: `${dir}`, additional_contexts: { k: '/home/denys/.ssh' } }).length, 'additional context outside');
  assert.ok(built({ context: `${dir}`, dockerfile: '../../../x/Dockerfile' }).length, 'dockerfile climbs out');
  assert.deepEqual(built({ context: `${dir}`, dockerfile: 'Dockerfile' }), [], 'build inside');
  const external = (body) => run(`${up}docker compose up -d`, withFile(`services:\n  a:\n    image: alpine\n    volumes:\n      - data:/d\n${body}`));
  assert.ok(external('volumes:\n  data:\n    external: true\n').length, 'external volume');
  assert.ok(external('volumes:\n  data: {external: true}\n').length, 'flow mapping external');
  assert.ok(external('volumes:\n  data: {name: docker_grafana_data}\n').length, 'flow mapping name');
  assert.ok(external("volumes:\n  data:\n    'external': true\n").length, 'quoted key');
  assert.ok(external('volumes:\n  data:\n    name: docker_grafana_data\n').length, 'volume given a name');
  assert.ok(run(`${up}docker compose up -d`, withFile('services:\n  a:\n    image: alpine\n    volumes_from:\n      - compose-grafana-1\n')).length, 'volumes_from');
  assert.ok(mounts('    volumes: [/srv/openclaw/config:/c]\n').length, 'flow list');
  assert.ok(mounts('    volumes:\n      - source: /srv/openclaw/state\n        type: bind\n        target: /s\n').length, 'source-first item');
  assert.ok(mounts('    volumes:\n      - "source": /srv/openclaw/state\n').length, 'quoted key in an item');
  assert.ok(run(`${up}docker compose up -d`, withFile('x-state: &state /srv/openclaw/state:/s\nservices:\n  a:\n    image: alpine\n    volumes:\n      - *state\n')).length, 'anchor and alias');
  assert.ok(mounts('    <<: *common\n').length, 'merge key');
  assert.ok(mounts('    command: |\n      sh -c x\n').length, 'block scalar');
  assert.deepEqual(mounts('    volumes:\n      - type: volume\n        source: cache\n        target: /c\n'), [], 'named source item');
  assert.ok(mounts('    volumes:\n      - {type: bind, source: /srv/openclaw/config, target: /c}\n').length, 'flow item');
  assert.deepEqual(external('volumes:\n  data: {}\n'), [], 'plain project volume');
  assert.deepEqual(mounts('    volumes:\n      - ./data:/data\n      - cache:/c\n    ports:\n      - "8080:80"\n'), []);
  assert.ok(run(`docker compose run -v ~:/h svc`).length, 'compose run mounts home');
});

test('edit scripts: the same text in a script that launches, leaves the task folders or runs elsewhere still asks', () => {
  const edit = (body, extra = '') => `python3 - ${extra}<<'EOF'\n${body}\nEOF`;
  const text = "s = 'sudo tailscale funnel --bg localhost:3200 and /home/denys/.ssh/id_ed25519'\nopen('notes.md', 'w').write(s)";
  assert.deepEqual(onHost(edit(text), TASK), []);
  assert.ok(onHost(edit(text), '/home/denys/work').length, 'outside the task folders');
  assert.ok(onHost(edit(`import os\nos.system('sudo tailscale funnel --bg localhost:3200')`), TASK).length, 'launches');
  assert.ok(onHost(edit(`import subprocess\nsubprocess.run(['sudo', 'tailscale', 'funnel'])`), TASK).length, 'launches a list');
  assert.ok(onHost(edit(`open('/srv/openclaw/state.json', 'w').write('sudo systemctl stop docker')`), TASK).length, 'writes outside the task folders');
  assert.ok(onHost(edit(`print(open('/home/denys/.ssh/id_ed25519').read())`), TASK).length, 'reads a secret path');
  assert.ok(onHost(`python3 - <<'EOF' | bash\n${text}\nEOF`, TASK).length, 'fed to a shell');
  assert.ok(onHost(edit(text, '/srv/openclaw/state.json '), TASK).length, 'operand outside');
  assert.ok(onHost(`node -e "require('fs').writeFileSync('a.txt', 'x'); require('child_process').execSync('sudo reboot')"`, TASK).length, 'node launches');
});

test('shell state: HOME and stand-ins count only where the command line made them', () => {
  assert.deepEqual(onHost(`S=${TEMP}/h; export HOME=$S; cat ~/.config/sops/age/keys.txt`, TASK), []);
  assert.ok(onHost('export HOME=/srv; cat ~/lifekit-secrets/stack.env', TASK).length);
  assert.ok(onHost('F=/srv/lifekit-secrets/stack.env; cat $F', TASK).length);
  assert.ok(onHost(`S=${TEMP}/h; sops --decrypt docker/.env.sops`, TASK).length, 'default key place');
  assert.ok(onHost(`S=${TEMP}/h; HOME=$S SOPS_AGE_KEY_FILE=~/.config/sops/age/keys.txt sops --decrypt a.env.sops`, TASK).length, 'real key file');
  const stub = `S=${TEMP}/h; mkdir -p $S/bin; printf 'exit 0' > $S/bin/systemctl`;
  assert.ok(onHost(`S=${TEMP}/h; mkdir -p $S/bin; PATH=$S/bin:$PATH systemctl stop docker`, TASK).length, 'no stand-in written');
  assert.ok(onHost(`${stub}; PATH=$S/bin:$PATH systemctl stop docker`, TASK).length, 'not executable');
  assert.deepEqual(onHost(`${stub}; chmod +x $S/bin/systemctl; PATH=$S/bin:$PATH systemctl stop docker`, TASK), []);
  assert.ok(onHost(`${stub}; chmod +x $S/bin/systemctl; PATH=$S/bin:$PATH sudo systemctl stop docker`, TASK).length, 'behind sudo');
  assert.ok(onHost(`${stub}; chmod +x $S/bin/systemctl; PATH=$S/bin:$PATH env systemctl stop docker`, TASK).length, 'behind env');
  assert.ok(onHost(`${stub}; chmod +x $S/bin/systemctl; PATH=$S/bin:$PATH sudo bash -c 'systemctl restart docker'`, TASK).length, 'sudo script');
  assert.ok(onHost(`${stub}; chmod +x $S/bin/systemctl; export PATH=$S/bin:$PATH; sudo bash -c 'systemctl restart docker'`, TASK).length, 'exported before sudo');
  // sudo's secure_path hides the stand-in from an interpreter's script and its argument words too.
  assert.ok(onHost(`${stub}; chmod +x $S/bin/systemctl; PATH=$S/bin:$PATH bash -c 'sudo python3 -c "import os; os.system(\\"systemctl restart docker\\")"'`, TASK).length, 'sudo interpreter script');
  assert.ok(onHost(`${stub}; chmod +x $S/bin/systemctl; PATH=$S/bin:$PATH bash -c "sudo python3 -c 'import os, sys; os.system(sys.argv[1])' 'systemctl restart docker'"`, TASK).length, 'sudo interpreter argument');
  assert.ok(onHost(`S=${TEMP}/h; HOME=$S sudo sops --decrypt docker/.env.sops`, TASK).length, 'sops under sudo');
  assert.ok(onHost(`S=${TEMP}/h; SOPS_AGE_KEY_FILE=$KEY HOME=$S sops --decrypt docker/.env.sops`, TASK).length, 'key file the hook cannot read');
  assert.ok(onHost(`S=${TEMP}/h; export HOME=$S; sudo sops --decrypt docker/.env.sops`, TASK).length, 'exported home under sudo');
  assert.ok(onHost(`cd ${TEMP}/compose && COMPOSE_PROJECT_NAME=inf-ok sudo docker compose down`, TASK).length, 'project name under sudo');
  assert.ok(onHost(`S=${TEMP}/h; XDG_CONFIG_HOME=$S sops --decrypt docker/.env.sops`, TASK).length, 'home stays real');
  assert.ok(onHost(`S=${TEMP}/h; SOPS_AGE_KEY_FILE=/srv/k bash -c 'HOME=$S sops --decrypt x.env.sops'`, TASK).length, 'wrapper assignment');
  assert.ok(onHost(`S=${TEMP}/h; SOPS_AGE_KEY=x HOME=$S sops --decrypt a.env.sops`, TASK).length, 'inline key');
  assert.ok(onHost(`S=${TEMP}/h; SOPS_AGE_KEY_CMD='cat /srv/lifekit-secrets/age.key' HOME=$S sops --decrypt a.env.sops`, TASK).length, 'key command');
});

test('grep patterns and help reads: a pattern names no file, a path operand still does', () => {
  assert.deepEqual(onHost("grep -rn -e '/srv/lifekit-secrets' -e '~/.ssh' .", TASK), []);
  assert.deepEqual(onHost("grep -rn '/home/denys/.config/sops' docs", TASK), []);
  assert.deepEqual(onHost('tailscale serve --help; tailscale funnel --help | head', TASK), []);
  assert.deepEqual(onHost('docker stop --help; docker volume rm --help', TASK), []);
  assert.ok(onHost("grep -rn pattern /home/denys/.config/sops", TASK).length);
  assert.ok(onHost('grep -f /home/denys/.ssh/id_ed25519 notes.txt', TASK).length);
  assert.ok(onHost('rg token /srv/lifekit-secrets', TASK).length);
  assert.ok(onHost('sudo tailscale serve --bg http://127.0.0.1:1', TASK).length);
});

// A scratch folder that cannot be made reads as unknown (null) and so asks; an exception would reach
// main, which lets a broken hook through.
test('compose config adapter: an unwritable temp folder reads as unknown, not as a crash', () => {
  const was = process.env.TMPDIR;
  process.env.TMPDIR = '/nonexistent/lkg-no-tmp';
  try {
    assert.equal(localDocker.config({ files: ['services: {}\n'], envText: null, projectDir: null, project: 'x', cwd: '/', environment: {} }), null);
  } finally { if (was === undefined) delete process.env.TMPDIR; else process.env.TMPDIR = was; }
});

// Intent: a container the task started itself is stopped with no card. A plain `docker run` container
// carries no labels, and docker prints `<no value>` for an indexed label of such a container.
test('docker inspect adapter: a container with no labels has no compose project', () => {
  const bin = mkdtempSync(join(tmpdir(), 'lkg-docker-'));
  writeFileSync(join(bin, 'docker'), '#!/bin/sh\necho "/scratch|abc123|no|<no value>|<no value>"\n');
  chmodSync(join(bin, 'docker'), 0o755);
  const was = process.env.PATH;
  process.env.PATH = `${bin}:${was}`;
  try {
    assert.deepEqual(localDocker.inspect(['scratch']), { scratch: { found: true, restart: 'no', project: '', dir: '' } });
  } finally { process.env.PATH = was; }
});

// Intent: the captain chose to split the hook into three files under the K3 cap and have its command
// name all three. Infinitary keeps each named file in a folder of its own, so a relative import
// between them would fail there; this runs the hook the way the kept copies run.
import { copyFileSync } from 'node:fs';
import { FILES } from './install.mjs';

function keptCopies() {
  const root = mkdtempSync(join(tmpdir(), 'guard-kept-'));
  return FILES.map((f, k) => { const dir = join(root, `sha${k}`); mkdirSync(dir); copyFileSync(fileURLToPath(new URL(`./${f}`, import.meta.url)), join(dir, f)); return join(dir, f); });
}
const runKept = (files, command) => spawnSync(process.execPath, files, { input: JSON.stringify({ tool_name: 'Bash', tool_input: { command }, cwd: '/tmp' }), encoding: 'utf8' });

test('kept copies: the three files, each in a folder of its own, answer as the one file did', () => {
  const files = keptCopies();
  const held = runKept(files, 'sudo systemctl restart docker');
  assert.equal(held.status, 0);
  assert.equal(JSON.parse(held.stdout).hookSpecificOutput.permissionDecision, 'ask');
  const quiet = runKept(files, 'ls -la');
  assert.equal(quiet.status, 0);
  assert.equal(quiet.stdout, '');
});

test('kept copies: a module missing from the command makes the hook ask on every call, not pass them', () => {
  const [entry, shell] = keptCopies();
  const r = runKept([entry, shell], 'ls -la');
  assert.equal(r.status, 0);
  const out = JSON.parse(r.stdout);
  assert.equal(out.hookSpecificOutput.permissionDecision, 'ask');
  assert.match(out.hookSpecificOutput.permissionDecisionReason, /lifekit-guard-judge\.mjs/);
});

test('installer: the single-file entry of an earlier install is replaced, not left beside the new one', () => {
  const old = { hooks: { PreToolUse: [{ matcher: 'Bash|Read|Grep', hooks: [{ type: 'command', command: 'node ~/.claude/hooks/lifekit-guard.mjs', timeout: 10 }] }] } };
  const r = register(old);
  assert.equal(r.changed, true);
  assert.deepEqual(r.settings.hooks.PreToolUse.flatMap((g) => g.hooks.map((h) => h.command)), [COMMAND]);
  assert.equal(register(r.settings).changed, false);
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

// Intent: a crew task that runs inside a PC's WSL itself never hands npm the captain's gh token unless the
// captain said yes, fixed in the ~/.local/bin/npm shim that exports `gh auth token`, while the captain's own
// npm runs keep the token. The stand-in npm prints what it was handed; the stand-in gh logs each call.
const npmShim = fileURLToPath(new URL('./npm-shim.sh', import.meta.url));
const onLinux = { skip: process.platform !== 'linux' && 'the shim reads /proc, which only Linux and WSL have' };
const AXI_KEY = '/home/dev/.config/infinitary/axi/5d0c9e2b41a7f3e8.key';
function withStandIns(run) {
  const dir = mkdtempSync(path.join(tmpdir(), 'npm-shim-'));
  try {
    writeFileSync(join(dir, 'npm'), '#!/bin/sh\necho "token=${NODE_AUTH_TOKEN-unset} args=$*"\nexit 7\n', { mode: 0o755 });
    writeFileSync(join(dir, 'gh'), `#!/bin/sh\necho "$*" >> '${dir}/gh-calls'\necho gho_standin_token\n`, { mode: 0o755 });
    const env = { PATH: `${dir}:/usr/bin:/bin`, HOME: dir };
    return run(env, () => (existsSync(join(dir, 'gh-calls')) ? readFileSync(join(dir, 'gh-calls'), 'utf8') : ''));
  } finally { rmSync(dir, { recursive: true, force: true }); }
}
const shim = (env, ...args) => spawnSync('sh', [npmShim, ...args], { encoding: 'utf8', env });

test('npm shim: the captain\'s own run gets the gh token, its words and its exit status', {
  skip: onLinux.skip || ((process.env.CLAUDE_CODE_ENTRYPOINT === 'infinitary' || process.env.INFINITARY_AXI_KEY) &&
    'every process inside an Infinitary task descends from its markers; CI and a terminal run this case'),
}, () => withStandIns((env, ghCalls) => {
  const r = shim(env, 'ci', '--prefer-offline');
  assert.equal(r.stdout, 'token=gho_standin_token args=ci --prefer-offline\n', r.stderr);
  assert.equal(r.status, 7);
  assert.equal(ghCalls(), 'auth token\n');
}));

for (const [name, value] of [['CLAUDE_CODE_ENTRYPOINT', 'infinitary'], ['INFINITARY_AXI_KEY', AXI_KEY]]) {
  test(`npm shim: a task's command (${name}) gets no token and gh is never asked`, onLinux, () => withStandIns((env, ghCalls) => {
    const r = shim({ ...env, [name]: value }, 'ci');
    assert.equal(r.stdout, 'token=unset args=ci\n');
    assert.equal(ghCalls(), '');
    assert.match(r.stderr, /inside an Infinitary task NODE_AUTH_TOKEN stays unset/);
  }));
}

test('npm shim: a task\'s command that dropped its variables (env -i) still gets no token', onLinux, () => withStandIns((env, ghCalls) => {
  const r = spawnSync('sh', ['-c', `env -i PATH="$PATH" HOME="$HOME" sh '${npmShim}' ci`], { encoding: 'utf8', env: { ...env, INFINITARY_AXI_KEY: AXI_KEY } });
  assert.equal(r.stdout, 'token=unset args=ci\n');
  assert.equal(ghCalls(), '');
}));

test('npm shim: a token already set, such as one Secrets hands a run the captain allowed, passes through in a task', onLinux, () => withStandIns((env, ghCalls) => {
  const r = shim({ ...env, INFINITARY_AXI_KEY: AXI_KEY, NODE_AUTH_TOKEN: 'ghp_from_secrets' }, 'ci');
  assert.equal(r.stdout, 'token=ghp_from_secrets args=ci\n');
  assert.equal(ghCalls(), '');
  assert.equal(r.stderr, '');
}));
