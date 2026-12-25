// The guard hook's judgements of what a command does: Docker and compose, the daemon adapter, scripts,
// paths and the data roots.
import os from 'node:os';
import path from 'node:path';
import { spawnSync } from 'node:child_process';
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { fileURLToPath, pathToFileURL } from 'node:url';

// Infinitary keeps a copy of each file the hook's command names, each in a folder of its own, so a
// sibling module cannot be a relative import: it is found by its name among the command's words, and
// beside this file when the hook runs from the repository (the tests).
const sibling = (name) => import(pathToFileURL(process.argv.find((a) => path.basename(a) === name) ?? path.join(path.dirname(fileURLToPath(import.meta.url)), name)).href);

const { DOCKER_EXEC, DOCKER_GLOBAL_WITH_ARG, INTERPRETERS, LAUNCHERS, NOT_LOOP_TARGET, POLICY, PRINT_ONLY, QUIET_TARGETS, READ_ONLY, SHELLS, TEST_CALLS, argPaths, base, daemonOf, fnmatch, hasLong, hasShort, insideAny, nodeRuns, norm, parseShell, pythonRuns, readOption, relate, secretHit, shellOptions, stripWrappers, toPath, withParams, wrapperEnd } = await sibling('lifekit-guard-shell.mjs');

// The command `docker exec` and `docker compose exec` run: the words after exec's own options and
// the container or service. Docker reads no options of its own after that name.
function execCommand(after) {
  const texts = after.map((w) => w.text);
  let k = 0;
  while (k < texts.length && texts[k].startsWith('-')) k += readOption(texts, k, DOCKER_EXEC).used;
  return after.slice(k + 1);
}


// Whether a command prints its whole environment, which holds a container's secrets: printenv,
// env with no command after its options and NAME=value words, or a shell script that runs either.
function dumpsEnv(words) {
  if (!words.length) return false;
  const name = base(words[0].text);
  if (name === 'printenv') return true;
  if (name === 'env') { const { at } = wrapperEnd('env', words, {}); return at >= words.length || dumpsEnv(words.slice(at)); }
  if (SHELLS.has(name)) {
    const texts = words.slice(1).map((w) => w.text); const { letters, at } = shellOptions(name, texts);
    return letters.includes('c') && at < texts.length && [texts[at], ...withParams(texts[at], words.slice(at + 2))].some(scriptDumpsEnv);
  }
  return false;
}


function scriptDumpsEnv(text) {
  return parseShell(text).some((seg) => dumpsEnv(seg.words) || seg.nested.some(scriptDumpsEnv));
}


// Options of docker stop, restart, kill and rm that take a value, so the value is not a container.
const CONTAINER_VERB_WITH_ARG = new Set(['-t', '--time', '-s', '--signal']);

const STOPPING_VERBS = ['stop', 'restart', 'rm', 'kill'];


// What the hook may ask the local Docker daemon, read only. Every answer null means the daemon did not
// answer, which the callers read as "not known" and so ask. `inspect(names)`: per name, `{ found: false }`
// for one the daemon has no record of, else its restart policy and compose project and folder (one call
// for all names). `all()`: every container with its id, name, image and compose project. `ps(args)`: the
// output of `docker ps` with those arguments. Each call is bounded, and the hook has 10 seconds in all.
const LABEL_PROJECT = 'com.docker.compose.project';

const LABEL_DIR = 'com.docker.compose.project.working_dir';

const dockerOut = (args) => spawnSync('docker', args, { encoding: 'utf8', timeout: 3000 });

// A container with no labels at all prints `<no value>` for an indexed label, not an empty string.
const label = (text) => (text == null || text === '<no value>' ? '' : text);

export const localDocker = {
  inspect(names) {
    if (!names.length) return {};
    const r = dockerOut(['inspect', '--type', 'container', '--format',
      `{{.Name}}|{{.Id}}|{{.HostConfig.RestartPolicy.Name}}|{{index .Config.Labels "${LABEL_PROJECT}"}}|{{index .Config.Labels "${LABEL_DIR}"}}`, ...names]);
    const lines = (r.stdout ?? '').split('\n').filter(Boolean).map((l) => l.split('|'));
    const missing = (r.stderr ?? '').split('\n').filter(Boolean);
    if (r.status == null || (r.status !== 0 && !(missing.length && missing.every((l) => /No such (?:object|container)/i.test(l))))) return null;
    const out = {};
    for (const n of names) {
      const hit = lines.find(([name, id]) => name === `/${n}` || id.startsWith(n));
      out[n] = hit ? { found: true, restart: hit[2], project: label(hit[3]), dir: label(hit[4]) } : { found: false };
    }
    return out;
  },
  all() {
    const r = dockerOut(['ps', '-a', '--no-trunc', '--format', `{{.ID}}|{{.Names}}|{{.Image}}|{{.Label "${LABEL_PROJECT}"}}|{{.Label "${LABEL_DIR}"}}`]);
    if (r.status !== 0) return null;
    return r.stdout.split('\n').filter(Boolean).map((l) => { const [id, name, image, project = '', dir = ''] = l.split('|'); return { id, name, image, project, dir }; });
  },
  ps(args) {
    const r = dockerOut(['ps', ...args]);
    return r.status === 0 ? r.stdout : null;
  },
  // What compose itself makes of the project, read only, with every profile on. The texts the hook
  // judged go to compose as files of a scratch folder (a file this command line writes is not on disk
  // yet), with `--project-directory` the real folder; null when compose cannot (a missing file, a
  // variable it needs, an unreadable include).
  config({ files, envText, projectDir, project, cwd, environment }) {
    let scratch = null;
    try {
      scratch = mkdtempSync(path.join(os.tmpdir(), 'lkg-'));
      const flags = [];
      files.forEach((text, k) => { const f = path.join(scratch, `${k}.yml`); writeFileSync(f, text); flags.push('-f', f); });
      if (envText != null) { const f = path.join(scratch, 'env'); writeFileSync(f, envText); flags.push('--env-file', f); }
      const r = spawnSync('docker', ['compose', '--profile', '*', ...flags, ...(project ? ['-p', project] : []), ...(projectDir ? ['--project-directory', projectDir] : []), 'config', '--format', 'json'],
        { encoding: 'utf8', timeout: 3000, cwd: files.length ? scratch : cwd, env: environment, maxBuffer: 4 << 20 });
      if (r.status !== 0) return null;
      return JSON.parse(r.stdout);
    } catch { return null; } finally { if (scratch) rmSync(scratch, { recursive: true, force: true }); }
  },
};


// A container the task started itself: one the daemon has no record of (nothing to stop), or one
// with no restart policy that is no compose service, or a compose service of a project whose files
// sit in the task's temp folder. Every production container runs under compose with a restart policy.
function containerIsOwn(info, env) {
  if (!info) return false;
  if (!info.found) return true;
  const elsewhere = info.project !== '' && !insideAny(norm(info.dir), env.ownTemp);
  return !elsewhere && (info.restart === '' || info.restart === 'no');
}


// The words after a docker stop, restart, kill or rm verb that name containers.
function containerTargets(args, from) {
  const out = [];
  for (let k = from; k < args.length; k++) {
    const t = args[k].text;
    if (t.startsWith('-')) { if (CONTAINER_VERB_WITH_ARG.has(t)) k++; continue; }
    out.push(args[k]);
  }
  return out;
}


// The pattern words of a grep-family call and the other operands. -e and --regexp take a pattern, -f a
// file of them (a path, kept in `rest`); with no -e or -f the first operand is the pattern.
const GREP_WITH_ARG = new Set(['-m', '-A', '-B', '-C', '-d', '-D', '--max-count', '--after-context', '--before-context', '--context', '--directories', '--devices',
  '--binary-files', '--include', '--exclude', '--exclude-dir', '--exclude-from', '--label', '--max-depth', '-g', '--glob', '-t', '--type', '-T', '--type-not']);

function grepOperands(args) {
  const patterns = []; const rest = []; let explicit = false;
  for (let k = 0; k < args.length; k++) {
    const t = args[k].text;
    if (t === '--') { rest.push(...args.slice(k + 1)); break; }
    if (t === '-e' || t === '--regexp') { explicit = true; if (args[k + 1]) patterns.push(args[k + 1]); k++; continue; }
    if (t.startsWith('--regexp=')) { explicit = true; patterns.push({ ...args[k], text: t.slice(9) }); continue; }
    if (t === '-f' || t === '--file') { explicit = true; if (args[k + 1]) rest.push(args[k + 1]); k++; continue; }
    if (t.startsWith('-')) {
      if (GREP_WITH_ARG.has(t)) k++;
      else if (/^-[A-Za-z]*e$/.test(t)) { explicit = true; if (args[k + 1]) patterns.push(args[k + 1]); k++; }
      else if (/^-[A-Za-z]*f$/.test(t)) { explicit = true; if (args[k + 1]) rest.push(args[k + 1]); k++; }
      continue;
    }
    rest.push(args[k]);
  }
  if (!explicit && rest.length) patterns.push(rest.shift());
  return { patterns, rest };
}


// What a grep stage prints for the lines it is given: the real grep runs on them. Null when it would
// read a file or folder (an operand, -f, -r, -R, -d and their long forms), takes a value the hook could
// not expand, or fails.
function grepKeeps(rest, lines) {
  const { rest: operands, patterns } = grepOperands(rest);
  const options = rest.filter((w) => w.text.startsWith('-') && !patterns.includes(w));
  // Options that make grep read a file or a folder; everything else it does to its input is its own.
  const reads = (t) => (t.startsWith('--') ? /^--(file|recursive|dereference-recursive|directories|exclude-from|devices)\b/.test(t) : /^-[A-Za-z0-9]*[frRdD]/.test(t));
  if (operands.length || !patterns.length || rest.some((w) => w.dynamic) || options.some((w) => w.text === '-' || reads(w.text))) return null;
  const r = spawnSync('grep', rest.map((w) => w.text), { input: `${lines.join('\n')}\n`, encoding: 'utf8', timeout: 2000 });
  if (r.error || (r.status !== 0 && r.status !== 1)) return null;
  return r.stdout.split('\n').filter(Boolean);
}


// Whether every container a `docker ps ... | grep ... | xargs docker rm -f` pipeline hands on is the
// crew's own. The ps is run again (read only) and its lines go through the stages the way the shell
// would: the real grep, `awk '{print $N}'`, sort and uniq with no option, and head or tail with only a
// line count (which only drop or reorder lines, so the list stays a superset). Every word left on a line must be the name or
// the full 12-character id prefix of a container, since xargs hands on all of them, and the daemon is
// asked about each. Any other stage, any link but `|`, or a word that names no container is not known.
function xargsListIsOwn(ctx, seg, env) {
  const line = ctx.segments ?? [];
  const stages = []; let k = line.indexOf(seg);
  if (k < 0) return false;
  while (line[k].pipeIn) { k--; if (k < 0) return false; stages.unshift(line[k]); }
  const head = stripWrappers(stages[0]?.words ?? [], {}).words;
  if (head.length < 2 || base(head[0].text) !== 'docker' || head.some((w) => w.dynamic)) return false;
  const texts = head.slice(1).map((w) => w.text);
  const at = texts.findIndex((t) => !t.startsWith('-'));
  const verb = texts[at] === 'container' ? texts[at + 1] : texts[at];
  if (!['ps', 'ls'].includes(verb) || texts.some((t) => t === '-H' || t === '--host' || t === '-c' || t === '--context' || t.startsWith('--host=') || t.startsWith('--context='))) return false;
  const out = ctx.docker.ps(texts.slice(at + (texts[at] === 'container' ? 2 : 1)));
  if (out == null) return false;
  let lines = out.split('\n').filter(Boolean);
  for (const stage of stages.slice(1)) {
    const { words } = stripWrappers(stage.words, {}); const name = base(words[0]?.text ?? '');
    if (['grep', 'egrep', 'fgrep'].includes(name)) {
      const rest = name === 'grep' ? words.slice(1) : [{ text: name === 'egrep' ? '-E' : '-F', dynamic: false }, ...words.slice(1)];
      lines = grepKeeps(rest, lines);
      if (!lines) return false;
    } else if (name === 'awk') {
      const n = words.length === 2 && !words[1].dynamic ? /^\{\s*print\s+\$(\d)\s*\}$/.exec(words[1].text)?.[1] : null;
      if (n == null) return false;
      lines = lines.map((l) => (n === '0' ? l : l.trim().split(/\s+/)[Number(n) - 1] ?? '')).filter(Boolean);
    } else if (['head', 'tail'].includes(name)) {
      // Only a line count: -c and -z would change the text, not drop lines.
      const rest = words.slice(1).map((w) => w.text);
      if (words.some((w) => w.dynamic) || !(rest.length === 0 || rest.join(' ').match(/^(-\d+|-n ?\d+)$/))) return false;
    } else if (!['sort', 'uniq'].includes(name) || words.length > 1) return false;
  }
  const all = ctx.docker.all();
  if (!all) return false;
  const names = [];
  for (const token of lines.flatMap((l) => l.split(/\s+/).filter(Boolean))) {
    const hit = all.find((c) => token === c.name || (token.length >= 12 && c.id.startsWith(token)));
    if (!hit) return false;
    names.push(hit.name);
  }
  const info = ctx.docker.inspect(names);
  return Boolean(info) && names.every((n) => containerIsOwn(info[n], env));
}


// What compose reads for a project: the folder it resolves paths against, the texts of its files (the
// ones named, else the first of the default names and its override), and whether any is unreadable. A
// file this command line writes with a heredoc counts as on disk; one written any other way has no
// text yet and is unknown.
function composeSources(files, projectDir, ctx, cwd) {
  const abs = (f) => norm(f.startsWith('/') ? f : `${cwd}/${f}`);
  const dir = projectDir ? abs(projectDir) : files.length ? path.posix.dirname(abs(files[0])) : cwd;
  const read = (f) => ctx.heredocs.get(f) ?? ctx.readText(f);
  const first = (names) => names.map((n) => `${dir}/${n}`).find((f) => ctx.written.has(f) || read(f) != null);
  const paths = files.length ? files.map(abs)
    : [first(['compose.yaml', 'compose.yml', 'docker-compose.yaml', 'docker-compose.yml']), first(['compose.override.yaml', 'compose.override.yml', 'docker-compose.override.yaml', 'docker-compose.override.yml'])].filter(Boolean);
  const texts = paths.map((f) => (ctx.written.has(f) && !ctx.heredocs.has(f) ? null : read(f)));
  const envText = ctx.written.has(`${dir}/.env`) && !ctx.heredocs.has(`${dir}/.env`) ? null : read(`${dir}/.env`);
  const unknown = texts.some((t) => t == null) || (ctx.written.has(`${dir}/.env`) && envText == null);
  return { dir, paths, texts, envText, unknown };
}


// Compose lowercases a project name and drops what a name may not hold.
const composeName = (n) => n.toLowerCase().replace(/[^a-z0-9_-]/g, '').replace(/^[_-]+/, '');


// The name compose gives a project, in the order compose takes it: -p, COMPOSE_PROJECT_NAME, an `.env`
// next to the project, the top-level `name:` of the last compose file, the project folder's name. Null
// when something that sets it cannot be read: COMPOSE_FILE or --env-file choose other files, and a
// name holding `$` is expanded by compose from a place the hook does not read.
function composeProjectName(src, project, projectDir, ctx, assignments, otherFiles) {
  const value = (n) => assignments[n] ?? ctx.vars[n] ?? process.env[n];
  if (otherFiles || value('COMPOSE_FILE') != null || /^COMPOSE_FILE=/m.test(src.envText ?? '')) return null;
  const given = project ?? value('COMPOSE_PROJECT_NAME') ?? src.envText?.match(/^COMPOSE_PROJECT_NAME=["']?([^\s"']+)/m)?.[1];
  const named = given ?? src.texts.map((t) => t.match(/^name:\s*["']?([^\s"'#]+)/m)?.[1]).filter(Boolean).at(-1) ?? path.posix.basename(src.dir);
  return named.includes('$') ? null : composeName(named);
}


// Whether the project a compose command acts on is the task's own: every file in a folder of the task's
// temp folder, readable, and named differently from every project a production container runs under.
function composeIsOwn(files, project, projectDir, env, cwd, ctx, assignments, otherFiles) {
  const src = composeSources(files, projectDir, ctx, cwd);
  const abs = (f) => norm(f.startsWith('/') ? f : `${cwd}/${f}`);
  const dirs = [src.dir, ...files.map((f) => path.posix.dirname(abs(f)))];
  if (src.unknown || !dirs.every((d) => insideAny(d, env.ownTemp))) return false;
  const name = composeProjectName(src, project, projectDir, ctx, assignments, otherFiles);
  const live = ctx.docker.all();
  if (!name || !live) return false;
  return !live.some((c) => c.project !== '' && composeName(c.project) === name && !insideAny(norm(c.dir), env.ownTemp));
}


// Whether the project as compose resolves it (`docker compose config`, read only, every profile) mounts
// nothing outside the task's folders: every bind source, device and secret or config file inside them,
// no volume that already exists (external, named other than compose names it, or with a driver), no
// volumes_from, no build whose context, extra contexts or Dockerfile lies outside them or forwards ssh,
// and a project name no production container runs under. Compose is given the texts the hook judged and
// a stand-in path outside the task's folders for each variable the hook could not read. An error from
// compose is unknown.
function composeConfigIsOwn(src, project, projectDir, env, cwd, ctx, assignments) {
  const unreadable = (text) => /[$`]/.test(text);
  const standIns = Object.fromEntries([...ctx.unreadable, ...Object.entries(assignments).filter(([, x]) => unreadable(x)).map(([k]) => k)].map((k) => [k, `/nonexistent/unreadable/${k}`]));
  const environment = { ...process.env, ...Object.fromEntries(Object.entries(ctx.vars).filter(([, x]) => typeof x === 'string')), ...assignments, ...standIns };
  const cfg = ctx.docker.config({ files: src.texts, envText: src.envText, projectDir: src.dir, project, cwd, environment });
  const live = ctx.docker.all();
  if (!cfg || typeof cfg !== 'object' || !live || typeof cfg.name !== 'string') return false;
  const inside = (p) => typeof p === 'string' && p.startsWith('/') && insideAny(norm(p), env.own);
  if (live.some((c) => c.project !== '' && composeName(c.project) === composeName(cfg.name) && !insideAny(norm(c.dir), env.ownTemp))) return false;
  for (const svc of Object.values(cfg.services ?? {})) {
    if (svc.volumes_from?.length || svc.env_file || svc.extends) return false;
    for (const vol of svc.volumes ?? []) if (vol.type === 'bind' && !inside(vol.source)) return false;
    for (const dev of svc.devices ?? []) if (!inside(typeof dev === 'string' ? dev.split(':')[0] : dev.source)) return false;
    const build = svc.build;
    if (build) {
      const context = typeof build === 'string' ? build : build.context;
      const dockerfile = typeof build === 'object' && build.dockerfile ? (build.dockerfile.startsWith('/') ? build.dockerfile : `${context}/${build.dockerfile}`) : context;
      const extra = typeof build === 'object' ? Object.values(build.additional_contexts ?? {}) : [];
      if (![context, dockerfile, ...extra].every(inside) || (typeof build === 'object' && build.ssh)) return false;
    }
  }
  for (const [key, vol] of Object.entries(cfg.volumes ?? {})) {
    if (vol?.external || vol?.driver || vol?.driver_opts || (vol?.name != null && vol.name !== `${cfg.name}_${key}`)) return false;
  }
  for (const group of [cfg.secrets, cfg.configs]) {
    for (const item of Object.values(group ?? {})) if (item?.external || (item?.file != null && !inside(item.file))) return false;
  }
  return true;
}


// Whether what a compose project mounts is the task's own. The compose files are first read here for the
// forms that make compose fetch or read more (include, env_file, extends) or that this reader cannot
// follow (flow style, quoted keys, anchors, block scalars), which ask without calling compose; a bind
// source this reader reads outside the task's folders asks too. Then compose is asked what it resolves.
function composeMountsOwn(files, project, projectDir, env, cwd, ctx, assignments) {
  const src = composeSources(files, projectDir, ctx, cwd);
  if (src.unknown || assignments.COMPOSE_FILE != null || ctx.vars.COMPOSE_FILE != null || process.env.COMPOSE_FILE != null) return false;
  const set = (n) => assignments[n] != null || ctx.vars[n] != null || process.env[n] != null || new RegExp(`^${n}=`, 'm').test(src.envText ?? '');
  for (const text of src.texts) {
    // Pulls in files, existing volumes or other containers' volumes, or is written where the line patterns
    // below do not read it: flow style, quoted keys, anchors, aliases, merge keys and block scalars. A key
    // may also open a list item ("- source: ...").
    const key = '^\\s*(?:-\\s+)?';
    if (new RegExp(`${key}(?:env_file|include|extends|volumes_from)\\s*:`, 'm').test(text) || new RegExp(`${key}external\\s*:\\s*(?!false\\b)\\S`, 'm').test(text) || /^\s+(?:-\s+)?name\s*:/m.test(text)
      || /^\s*volumes\s*:\s*\[/m.test(text) || /(?<!\$)\{(?!\})/.test(text) || new RegExp(`${key}["'][^"']+["']\\s*:`, 'm').test(text)
      || /(?:^|[\s[,:])[&*][\w-]/m.test(text) || /^\s*<<\s*:/m.test(text) || /:\s*[|>][+-]?\d?\s*(?:#.*)?$/m.test(text)) return false;
    let unknown = false;
    const expanded = text.replace(/\$\{([A-Za-z_]\w*)(?::?-([^}]*))?\}|\$([A-Za-z_]\w*)/g, (all, braced, dflt, bare) => {
      if (set(braced ?? bare)) unknown = true;
      return dflt ?? '';
    });
    if (unknown || /\$\{/.test(expanded)) return false;
    const resolve = (w) => (/^[/~.]/.test(w) ? norm(w.replace(/^~(?=\/|$)/, env.home).replace(/^(?!\/)/, `${src.dir}/`)) : null);
    const sources = [
      ...[...expanded.matchAll(/^\s*-\s+["']?([^\s"':]+):(?!\/\/)/gm)].map((m) => m[1]),
      ...[...expanded.matchAll(/^\s*(?:-\s+)?(?:source|file|device)\s*:\s*["']?([^\s"'#]+)/gm)].map((m) => m[1]),
    ];
    for (const w of sources) {
      const p = resolve(w);
      if (p && !insideAny(p, env.own)) return false;
    }
  }
  return composeConfigIsOwn(src, project, projectDir, env, cwd, ctx, assignments);
}


// The host paths a docker run or create hands the container: -v and --volume sources, --mount sources,
// env files and devices. Everything else after `run` (-e NAME=/path, -w, the image's command) is text
// the container reads, never a host path.
function runHostPaths(args, env, cwd) {
  const out = [];
  const add = (text) => { const p = toPath({ text, dynamic: false }, env, cwd); if (p && p.startsWith('/')) out.push(p); };
  for (let k = 0; k < args.length; k++) {
    const t = args[k].text; let value = null;
    const attached = /^(--volume|--mount|--env-file|--device)=(.*)$/.exec(t) ?? /^(-v)(.+)$/.exec(t);
    if (attached) { value = [attached[1], attached[2]]; } else if (['-v', '--volume', '--mount', '--env-file', '--device'].includes(t) && args[k + 1]) { value = [t, args[k + 1].text]; k++; }
    if (!value) continue;
    const [opt, v] = value;
    if (opt === '--mount') { for (const part of v.split(',')) { const m = /^(?:source|src)=(.*)$/.exec(part); if (m) add(m[1]); } } else add(v.split(':')[0]);
  }
  return out;
}


export function judgeDocker(cmd, args, env, cwd, v, { daemon, hostRules, ctx, seg, viaXargs, assignments }) {
  const texts = args.map((a) => a.text);
  const scratch = (n) => POLICY.scratchContainers.some((g) => fnmatch(g, n));
  // Global options before the subcommand.
  let k = 0; let project = null; let flagDaemon = null; let projectDir = null; let otherFiles = false; const files = [];
  const sub = []; const subAt = [];
  while (k < texts.length) {
    const t = texts[k];
    if (t.startsWith('-')) {
      if (t === '-H' || t === '--host') flagDaemon = daemonOf(texts[k + 1]); else if (t.startsWith('--host=')) flagDaemon = daemonOf(t.slice(7));
      else if (t === '-c' || t === '--context' || t.startsWith('--context=')) flagDaemon = 'remote';
      if (t === '-p' || t === '--project-name') project = texts[k + 1]; else if (t.startsWith('--project-name=')) project = t.split('=')[1];
      if ((t === '-f' || t === '--file') && texts[k + 1]) files.push(texts[k + 1]); else if (t.startsWith('--file=')) files.push(t.slice(7));
      if (t === '--env-file' || t.startsWith('--env-file=')) otherFiles = true;
      if (t === '--project-directory') projectDir = texts[k + 1]; else if (t.startsWith('--project-directory=')) projectDir = t.slice(20);
      k += DOCKER_GLOBAL_WITH_ARG.has(t) ? 2 : 1; continue;
    }
    sub.push(t); subAt.push(k); k++;
  }
  const isCompose = cmd === 'docker-compose' || sub[0] === 'compose';
  const verbs = cmd === 'docker-compose' ? sub : (sub[0] === 'compose' ? sub.slice(1) : sub);

  const where = flagDaemon ?? daemon;
  if (where === 'isolated') return;
  const prod = where === 'remote' || hostRules;
  // The daemon is asked only when the command reaches the local one; any other (a remote host, a
  // context, podman) keeps the plain rule, since the local daemon knows nothing of its containers.
  const local = where === 'local' && cmd !== 'podman';
  const vi = cmd !== 'docker-compose' && (sub[0] === 'compose' || sub[0] === 'container') ? 1 : 0;
  const verb0 = sub[vi];
  if (verb0 === 'exec' && dumpsEnv(execCommand(args.slice(subAt[vi] + 1)))) v.add('docker exec prints the container\'s environment, which holds its secrets');
  if (['run', 'create'].includes(verb0)) {
    // Handing a secret path (or a directory holding one) to a container is a read of it.
    for (const p of runHostPaths(args.slice(subAt[vi] + 1), env, cwd)) { const hit = secretHit(p, env, { recursive: true }); if (hit) v.add(`mounts ${p}, which holds secret path ${hit}, into a container`); }
  }
  if (!prod) return;
  if (isCompose) {
    const verb = verbs[0];
    if (texts.includes('--help')) return;
    const mine = project && scratch(project);
    const own = () => mine || (local && composeIsOwn(files, project, projectDir, env, cwd, ctx, assignments, otherFiles));
    if (['up', 'create', 'run'].includes(verb) && own() && !composeMountsOwn(files, project, projectDir, env, cwd, ctx, assignments)) {
      v.add(`docker compose ${verb} mounts a path outside the task's folders or one the hook cannot read`);
    }
    if (STOPPING_VERBS.concat(['up', 'down']).includes(verb) && !own()) {
      v.add(`docker compose ${verb} changes the containers of a compose project${project ? ` (${project})` : ''}`);
    }
    if (verb === 'down' && texts.some((t) => t === '-v' || t === '--volumes') && !own()) v.add('docker compose down -v deletes the project\'s volumes');
    return;
  }
  if (verbs[0] === 'volume' && ['rm', 'remove', 'prune'].includes(verbs[1])) {
    if (texts.includes('--help')) return;
    const names = args.filter((a) => !a.text.startsWith('-')).map((a) => a.text).slice(2);
    const dynamic = args.some((a) => a.dynamic);
    if (verbs[1] === 'prune' || dynamic || !names.length || names.some((n) => !POLICY.cacheVolumes.some((g) => fnmatch(g, n)))) {
      v.add(`docker volume ${verbs[1]} ${names.join(' ')}`.trim() + ' deletes a volume outside the cache volumes');
    }
    return;
  }
  if (verbs[0] === 'system' && verbs[1] === 'prune' && texts.some((t) => t === '--volumes')) { v.add('docker system prune --volumes deletes unused volumes'); return; }
  const cverb = verbs[0] === 'container' ? verbs[1] : verbs[0];
  if (STOPPING_VERBS.includes(cverb)) {
    if (texts.includes('--help')) return;
    const skip = verbs[0] === 'container' ? 2 : 1;
    // Under xargs a word like {} stands for what the pipeline hands on, which is judged below.
    const targets = containerTargets(args, subAt[skip - 1] + 1).filter((w) => !(viaXargs && /\{[^}]*\}/.test(w.text)));
    const info = local ? ctx.docker.inspect(targets.filter((w) => !w.dynamic && !scratch(w.text)).map((w) => w.text)) : null;
    const own = (w) => {
      if (w.dynamic) { const m = /^\$\{?([A-Za-z_]\w*)\}?$/.exec(w.text); return local && Boolean(m) && ctx.created.vars.has(m[1]); }
      return scratch(w.text) || (local && containerIsOwn(info?.[w.text], env));
    };
    const bad = !targets.every(own) || (viaXargs ? !(local && xargsListIsOwn(ctx, seg, env)) : !targets.length);
    if (bad) v.add(`docker ${cverb} ${targets.map((t) => t.text).join(' ')}`.trim() + ' stops or removes a container');
  }
}


// The production data root a path is under or above, unless it is a cache volume.
export function underData(p, env) {
  const depth = env.volRoot.split('/').filter(Boolean).length; const segs = p.split('/').filter(Boolean);
  if (relate(p, env.volRoot) === 'inside' && segs.length > depth && POLICY.cacheVolumes.some((g) => fnmatch(g, segs[depth]))) return null;
  for (const r of [...env.dataRoots, env.volRoot]) if (relate(p, r)) return r;
  return null;
}


const recursiveFlag = (args) => hasShort(args, 'rRa') || hasLong(args, '--recursive', '--archive', '--dereference-recursive');


// Production data: rm -r, mv, truncation.
export function judgeData(cmd, args, texts, env, cwd, v) {
  const dataTargets = () => args.filter((a) => !a.text.startsWith('-')).map((a) => toPath(a, env, cwd)).filter(Boolean);
  if (cmd === 'rm' && recursiveFlag(args)) {
    for (const p of dataTargets()) { const r = underData(p, env); if (r) v.add(`rm -r ${p} deletes production data under ${r}`); }
  } else if (cmd === 'mv') {
    const targetDir = texts.findIndex((t) => t === '-t' || t === '--target-directory');
    const srcs = dataTargets().slice(0, targetDir >= 0 ? undefined : -1);
    for (const p of srcs) { const r = underData(p, env); if (r) v.add(`mv moves production data ${p} out of ${r}`); }
  } else if (cmd === 'truncate' || cmd === 'shred' || cmd === 'unlink') {
    for (const p of dataTargets()) { const r = underData(p, env); if (r) v.add(`${cmd} destroys production data ${p} under ${r}`); }
  } else if (cmd === 'dd') {
    for (const a of args) { const m = /^of=(.+)$/.exec(a.text); const p = m && toPath({ text: m[1], dynamic: a.dynamic }, env, cwd); const r = p && underData(p, env); if (r) v.add(`dd overwrites ${p} under ${r}`); }
  } else if (cmd === 'tee' && !hasShort(args, 'a')) {
    for (const p of dataTargets()) { const r = underData(p, env); if (r && relate(p, r) === 'inside') v.add(`tee overwrites ${p} under ${r}`); }
  } else if (cmd === 'find' && (texts.includes('-delete') || texts.includes('-exec') || texts.includes('-execdir'))) {
    const execRm = texts.some((t, k) => (t === '-exec' || t === '-execdir') && ['rm', 'shred', 'unlink'].includes(base(texts[k + 1] ?? '')));
    if (texts.includes('-delete') || execRm) for (const p of dataTargets()) { const r = underData(p, env); if (r) v.add(`find -delete or -exec rm under ${p} deletes production data under ${r}`); }
  }
}


// Secrets: any argument that resolves into a secret path, unless the command only names it.
export function judgePaths(cmd, args, texts, env, cwd, v) {
  const findExec = cmd === 'find' && (texts.includes('-exec') || texts.includes('-execdir'));
  if (POLICY.nameOnly.includes(cmd) && !findExec) return;
  if (cmd === 'ssh-keygen' && (hasShort(args, 'ly'))) return;
  if (['grep', 'egrep', 'fgrep', 'rg'].includes(cmd) && (hasShort(args, 'lLcq') || hasLong(args, '--files-with-matches', '--files-without-match', '--count', '--quiet'))) return;
  const recursive = POLICY.recursiveTools.includes(cmd)
    || (['cp', 'grep', 'egrep', 'fgrep', 'scp'].includes(cmd) && recursiveFlag(args))
    || (cmd === 'find' && (texts.includes('-exec') || texts.includes('-execdir')))
    || (cmd === 'grep' && hasLong(args, '--directories=recurse'));
  const sshLike = ['ssh', 'scp', 'sftp'].includes(cmd);
  // What grep looks for is text, not a file: grep -rn '\*/\*\.jsonl' names no path.
  const patterns = ['grep', 'egrep', 'fgrep', 'rg'].includes(cmd) ? grepOperands(args).patterns : [];
  for (let i = 0; i < args.length; i++) {
    if (sshLike && texts[i - 1] === '-i') continue;
    if (patterns.includes(args[i])) continue;
    for (const p of argPaths(args[i], env, cwd)) {
      const hit = secretHit(p, env, { recursive });
      if (hit) { v.add(`${cmd} reads secret path ${p} (${hit})`); }
    }
  }
}


// The name that ends just before code[j]: `word` as a launcher is read (letters, digits, _ and $),
// `name` with Ruby's ? or ! suffix as well (include?), and whether a dot puts it on a receiver.
function nameBefore(code, j) {
  const e = /[?!]/.test(code[j - 1] ?? '') ? j - 1 : j;
  let k = e; while (k > 0 && /[\w$]/.test(code[k - 1])) k--;
  return { word: e === j ? code.slice(k, j) : '', name: code.slice(k, j), dot: code[k - 1] === '.' };
}


const testCall = (calls, { name, dot }) => Boolean(name) && (dot ? calls.methods : calls.functions).includes(name);


// Whether the `in` at code[at] ends a for loop's header (for c in [...], for (const k in o)),
// whose items the loop may run, rather than a membership test. A loop target holds only names,
// commas and parentheses. The scan back stops after 120 characters, and one that found no `for`
// there with more text before it reads a loop, the side that asks. It also stops at the start of
// `code`, where a literal ends, which no target holds.
function loopHeader(code, at) {
  const stop = Math.max(0, at - 120);
  let p = at; while (p > stop && /[\w$\s,()*]/.test(code[p - 1])) p--;
  const region = code.slice(p, at);
  const fors = [...region.matchAll(/(?<![\w$])for(?![\w$])/g)];
  if (!fors.length) return p === stop && stop > 0;
  return (region.slice(fors.at(-1).index + 3).match(/[\w$]+/g) ?? []).every((w) => !NOT_LOOP_TARGET.has(w));
}


// What the `in` that ends the code before code[j] (with no space before j) starts: a membership
// test's container ('test'), a for loop's source ('loop'), or null when no `in` ends it.
function afterIn(code, j) {
  if (!(j >= 2 && code[j - 1] === 'n' && code[j - 2] === 'i' && !/[\w$]/.test(code[j - 3] ?? ''))) return null;
  return loopHeader(code, j - 2) ? 'loop' : 'test';
}


// What the items of the bracket at code[i] are: an argument list ('argv'), text the script only
// compares against ('test': a string-test call, a container after a membership `in`, a tuple or list
// directly inside either), or other code. A loop's source is never a test, even inside one. A
// parenthesis after a name is a call (or if, in, return); a bare one is a tuple. The name is read
// backwards from the bracket, so a long script costs one pass.
function bracketKind(code, i, top, calls) {
  let j = i; while (j > 0 && /\s/.test(code[j - 1])) j--;
  const after = afterIn(code, j);
  if (after === 'test') return 'test';
  if (code[i] === '{') return 'code';
  if (code[i] === '[') return top === 'test' && !after ? 'test' : 'argv';
  const before = nameBefore(code, j);
  if (testCall(calls, before)) return 'test';
  if (!before.word) return top === 'test' ? 'test' : 'argv';
  return LAUNCHERS.has(before.word) ? 'argv' : 'code';
}


// Whether the script only compares text against a literal: one directly inside a test bracket, one
// after ==, !=, ===, !==, Perl's eq and ne, a membership `in` or a string-test name without parentheses
// (Ruby's l.include? "x"), or one before any of those. None assigns (x = "a", => "a") or leaves a match
// behind, as =~ does in $& and $~. TEST_AFTER is sticky: it reads only at lastIndex, the literal's end.
const TEST_AFTER = /\s*(?:[=!]==?|(?:eq|ne|(?:not\s+)?in)(?![\w$]))/y;

function testOperand(script, m, code, top, calls) {
  let j = code.length; while (j > 0 && /\s/.test(code[j - 1])) j--;
  const after = afterIn(code, j);
  if (after) return after === 'test';
  if (top === 'test' || testCall(calls, nameBefore(code, j))) return true;
  if (/(?:[=!]==?|(?<![\w$])(?:eq|ne))$/.test(code.slice(Math.max(0, j - 4), j))) return true;
  TEST_AFTER.lastIndex = m.index + m[0].length;
  return TEST_AFTER.test(script);
}


// How a script uses its string literals, read from the text around each:
// - `lists`: the argument lists it hands a process, each as the words of one command line: string
//   literals in a row, with only commas and spaces between them, inside a list or tuple literal, a
//   launcher's parentheses, or after a launcher's name (Perl's and Ruby's system "sudo", "reboot").
//   A row that opens a list goes on into it, as in spawnSync("sudo", ["systemctl", "stop", "docker"]).
//   Any other code between two literals ends the row, so print("tailscale", "serve") and
//   `'tailscale' in l and 'serve' in l` are never one command line. A list or tuple counts wherever
//   it stands, because a script can keep one in a variable and run it later.
// - `tests`: the indexes in `matches` of literals the script only compares text against, such as
//   "tailscale serve" in l or x.includes("reboot"), whose value never reaches a process.
// Brackets are counted in the text between literals, comments and regular expressions included:
// the hook reads text, not code.
export function readLiterals(script, matches, lang) {
  const calls = TEST_CALLS[lang] ?? { methods: [], functions: [] };
  const lists = []; const tests = new Set();
  const frames = ['code']; // per open bracket: what its items are, from bracketKind
  let row = null;
  const end = () => { if (row?.length > 1) lists.push(row); row = null; };
  let from = 0;
  for (let n = 0; n <= matches.length; n++) {
    const m = matches[n];
    // A string prefix (Python's f"", r"", b"") belongs to the literal after it.
    const code = script.slice(from, m ? m.index : script.length).replace(/(?<![\w$])[rRbBuUfF]{1,2}$/, '');
    for (let i = 0; i < code.length; i++) {
      const c = code[i];
      if (c === ',' || /\s/.test(c)) continue;
      if (c === '[' || c === '(' || c === '{') {
        const kind = bracketKind(code, i, frames.at(-1), calls);
        if (!(row && kind === 'argv')) end();
        frames.push(kind);
      } else {
        end();
        if ((c === ')' || c === ']' || c === '}') && frames.length > 1) frames.pop();
      }
    }
    if (!m) break;
    if (testOperand(script, m, code, frames.at(-1), calls)) tests.add(n);
    const lit = m[1] ?? m[2];
    if (row) row.push(lit);
    else if (frames.at(-1) === 'argv' || LAUNCHERS.has(/(?:^|[^\w$])([A-Za-z_]\w*)\s+$/.exec(code)?.[1])) row = [lit];
    from = m.index + m[0].length;
  }
  end();
  return { lists, tests };
}


// Reads, writes to another descriptor (2>&1), closing one (>&-) or a device that keeps nothing; `> -` is a file.
const safeRedirects = (seg) => seg.redirs.every((r) => r.op === '<' || r.op === '<<<'
  || (r.op === '>&' && /^(?:\d+|-)$/.test(r.target.text)) || QUIET_TARGETS.has(r.target.text));


// Whether a segment beside a read-only call leaves its output as output: a PRINT_ONLY command with
// no command substitution and no write to a file.
function printOnly(seg) {
  const [first, ...rest] = seg.words.map((w) => w.text);
  if (seg.nested.length || !safeRedirects(seg) || (first != null && !PRINT_ONLY.has(first))) return false;
  if (first === 'sort') return !rest.some((t) => /^-[^-]*o|^--(?:o|c)/.test(t));
  return first !== 'uniq' || rest.filter((t) => t === '-' || !t.startsWith('-')).length <= 1;
}


// Whether an interpreter call can do nothing with its scripts but print: typed first on a command
// line of its own (not inside $(...), bash -c, eval or a heredoc fed to a shell, not after a wrapper
// or a NAME=value word such as PYTHONPATH=.), beside print-only commands, with read-only options and
// scripts. A heredoc or here-string is the script only when no script file comes first: `python3 run.py <<EOF`.
function scriptOperands(words, key) {
  const ro = READ_ONLY[key];
  const args = words.slice(1); const texts = args.map((a) => a.text); const operands = [];
  for (let k = 0; k < texts.length; k++) {
    const t = texts[k];
    if (!t.startsWith('-') || t === '-') { operands.push(args[k]); continue; }
    if (t.startsWith('--') && !(ro.long ?? []).includes(t.slice(2).split('=')[0])) return null;
    const { letters, arg, used } = readOption(texts, k, INTERPRETERS[key]);
    if (!t.startsWith('--') && letters.some((l) => !ro.options.includes(l))) return null;
    if (ro.moduleOption?.includes(letters.at(-1)) && !ro.modules.has(String(arg).replace(/^-/, '').split('=')[0])) return null;
    k += used - 1;
  }
  return operands;
}


export function readOnlyCall(seg, words, ctx, key, scripts, fromStdin) {
  const ro = READ_ONLY[key];
  if (ctx.depth !== 1 || words[0] !== seg.words[0] || seg.nested.length || !safeRedirects(seg)) return false;
  if (!(ctx.segments ?? []).every((s) => s === seg || printOnly(s))) return false;
  const operands = scriptOperands(words, key);
  if (!operands) return false;
  if (fromStdin && operands.length && operands[0].text !== '-') return false;
  if (ro.files && !operands.every((w) => w.text === '-' || (!w.dynamic && !w.glob && /^[\w./@%+=,:~-]+$/.test(w.text)))) return false;
  return scripts.every((script) => {
    const text = ro.quiet ? script.replace(ro.quiet, ' ') : script;
    return !ro.runs.test(text) && (!ro.opens || ro.opens(text)) && (ro.imports?.(text) ?? []).every((m) => ro.modules.has(m));
  });
}


// The absolute paths a script's text names, read over the whole text, comments too, and split where
// Python, a shell or a format string could end one: an apostrophe in a comment pairs the wrong quotes,
// so its literals alone miss some.
export const scriptPaths = (script, env) => script.split(/[\s:,;=()[\]<>|&"'`]+/).filter((p) => /^[/~]/.test(p)).map((p) => makeEnvPath(p, env));

// Whether an interpreter call can start no process, so no literal of its scripts reaches one: a Python
// script whose `code` names none of `launches` and loads only `freeModules`, typed first on its command
// line with read-only options, on a line where no pipe hands output to a command that is not print-only
// and no >(...) takes it. It may write files: one it writes for a later command to run is the
// limit `cat > run.sh <<EOF` followed by `bash run.sh` already has.
export function launchFreeCall(seg, words, ctx, key, scripts, fromStdin) {
  const ro = READ_ONLY[key]; const line = ctx.segments ?? [];
  if (!ro.code || ctx.depth !== 1 || words[0] !== seg.words[0]) return false;
  if (line.some((s, k) => s.outSub || (s.pipeOut && line[k + 1] !== seg && !(line[k + 1] && printOnly(line[k + 1]))))) return false;
  const operands = scriptOperands(words, key);
  if (!operands || (fromStdin && operands.length && operands[0].text !== '-')) return false;
  // Since it may write, one that runs in a production data root, is handed a path under one or names one
  // in a one-word literal (open("/srv/openclaw/x", "w")) is read as before: `> /srv/memory/x` asks, and so
  // does a held command written into production data. Prose that mentions such a path opens nothing.
  // scanScript finds no literals only in a string that never ends, where Python runs none of the script.
  const literals = scripts.flatMap((script) => scanScript(script, key)?.literals ?? []);
  const paths = [ctx.cwd, ...operands.filter((o) => o.text !== '-').map((o) => !o.dynamic && toPath(o, ctx.env, ctx.cwd)), ...literals.map((l) => literalPath(l, ctx))];
  if (ctx.hostRules && paths.some((p) => p === false || (p && underData(p, ctx.env)))) return false;
  return scripts.every((script) => {
    const code = ro.code(script);
    return code != null && !ro.launches.test(code) && ro.imports(code).every((m) => ro.freeModules.has(m));
  });
}

// The code of a Python or JavaScript script with comments dropped and every string literal that holds
// whitespace (prose, a file's new text, a command line) replaced by "", and the text of each literal.
// A one-word literal stays, since getattr(os, "system") names a launcher in one. An f-string or
// template literal with a `{` stays too: it can hold code. Null when a literal does not end.
function scanScript(script, lang) {
  const py = lang === 'python';
  let code = ''; const literals = []; let i = 0;
  while (i < script.length) {
    const c = script[i];
    if (py ? c === '#' : c === '/' && script[i + 1] === '/') { const nl = script.indexOf('\n', i); i = nl < 0 ? script.length : nl; code += ' '; continue; }
    if (!py && c === '/' && script[i + 1] === '*') { const end = script.indexOf('*/', i + 2); if (end < 0) return null; i = end + 2; code += ' '; continue; }
    if (c !== '"' && c !== "'" && !(!py && c === '`')) { code += c; i++; continue; }
    const prefix = py ? /(?<![\w$])[A-Za-z]{1,2}$/.exec(code)?.[0] ?? '' : '';
    const q = py && script.startsWith(c.repeat(3), i) ? c.repeat(3) : c;
    let j = i + q.length; let body = '';
    for (;;) {
      if (j >= script.length) return null;
      if (script[j] === '\\') { body += script.slice(j, j + 2); j += 2; continue; }
      if (script.startsWith(q, j)) break;
      if (q.length === 1 && c !== '`' && script[j] === '\n') return null;
      body += script[j++];
    }
    literals.push(body);
    const formatted = (c === '`' || /f/i.test(prefix)) && body.includes('{');
    code += /\s/.test(body) && !formatted ? `${c}${c}` : script.slice(i, j + q.length);
    i = j + q.length;
  }
  return { code, literals };
}


// The path a literal that is one word reads as, or null. Relative names resolve against the working directory.
function literalPath(text, ctx) {
  if (/^[a-z][a-z0-9+.-]*:\/\//i.test(text) || !/[/~]/.test(text) || /\s/.test(text)) return null;
  return text.startsWith('~') || text.startsWith('/') ? makeEnvPath(text, ctx.env) : norm(`${ctx.cwd}/${text}`);
}

// Whether a literal that is one word reads as a path outside the places an edit may reach: the task's
// own folders, /tmp and /dev/null.
function leavesOwnFolders(text, ctx) {
  const p = literalPath(text, ctx);
  return p != null && !(insideAny(p, ctx.env.own) || relate(p, '/tmp') === 'inside' || p === '/dev/null');
}


const EDITABLE = {
  python: { runs: pythonRuns(false), modules: READ_ONLY.python.modules, imports: READ_ONLY.python.imports },
  node: { runs: nodeRuns(false), modules: READ_ONLY.node.modules, imports: READ_ONLY.node.imports },
};


// Whether an interpreter call only edits files in the task's own folders: Python or Node with scripts
// that start no process, evaluate no code, reach no module chosen at run time and name no path outside
// those folders, run in them, and print only to the terminal or print-only commands. What such a script's text says (the
// new content of a README, a test's expected command line) is text it writes, never a command it
// runs, so it is not read as one. A script file's own contents are not visible and never count.
export function editCall(seg, words, ctx, key, scripts) {
  const ed = EDITABLE[key];
  if (!ed || !ctx.env.own.length || ctx.depth !== 1 || words[0] !== seg.words[0] || seg.nested.length || !safeRedirects(seg)) return false;
  if (!insideAny(ctx.cwd, ctx.env.own)) return false;
  const line = ctx.segments ?? [];
  for (let k = line.indexOf(seg); line[k]?.pipeOut; k++) if (!line[k + 1] || !printOnly(line[k + 1])) return false;
  const operands = scriptOperands(words, key);
  if (!operands) return false;
  for (const o of operands) {
    if (o.text === '-') continue;
    const p = !o.dynamic && toPath(o, ctx.env, ctx.cwd);
    if (!p || !insideAny(p, ctx.env.own)) return false;
  }
  return scripts.every((script) => {
    const scanned = scanScript(script, key);
    if (!scanned) return false;
    let { code } = scanned;
    if (key === 'node') {
      // A static import of a built-in module or of a file in the task's own folders runs only what the task wrote.
      code = code.replace(/(?<![\w$])import\s*(?:[\w$*{}\s,]+?\s+from\s*)?(["'])([^"']+)\1/g, (all, q, spec) => {
        const mod = spec.replace(/^node:/, '');
        return ed.modules.has(mod) || (spec.startsWith('/') && insideAny(norm(spec), ctx.env.own)) ? ' ' : all;
      });
    }
    return !ed.runs.test(code) && (ed.imports?.(code) ?? []).every((m) => ed.modules.has(m))
      && !scanned.literals.some((l) => leavesOwnFolders(l, ctx));
  });
}


export function makeEnvPath(piece, env) { return norm(piece.replace(/^~(?=\/|$)/, env.home).replace(/\$HOME|\$\{HOME\}/g, env.home)); }


// The daemon's answers cost a process each, so `all` is asked once per call of the hook.
export function memoDocker(docker) {
  let all;
  return { inspect: (names) => docker.inspect(names), ps: (args) => docker.ps(args), config: (...a) => docker.config(...a), all: () => (all === undefined ? (all = docker.all()) : all) };
}

export const readText = (f) => { try { return readFileSync(f, 'utf8'); } catch { return null; } };
