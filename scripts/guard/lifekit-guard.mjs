#!/usr/bin/env node
// lifekit-guard: a Claude Code PreToolUse hook that answers "ask" before a crewmate
//   - deletes production data (docker volumes, files under the data roots),
//   - changes the production host outside a deploy (stop/restart of production
//     containers and units, reboot, mkfs, dd to a device, tailscale serve, funnel, down, logout,
//     up and set, docker compose up), or
//   - reads, copies or decodes a secret file.
// Read-only commands answer nothing, so the call runs. It never answers deny or exits 2:
// the captain's yes on Infinitary's consent card lets the exact call through, once.
// Design and limits: docs/runbook.md, "Guard hook (production and secret files)".
//
// One file with no dependency: Infinitary keeps a copy of only the files its command line
// names, and runs it with `node` under cmd.exe on Windows as under sh on Linux.
import os from 'node:os';
import path from 'node:path';

// Edit here, not in the engine below. `~` is the hook user's home.
export const POLICY = {
  // Volumes whose removal is routine cache upkeep.
  cacheVolumes: ['devclaw-toolchains-*', '*nuget*', '*pnpm-store*'],
  dockerVolumeRoot: '/var/lib/docker/volumes',
  dataRoots: ['/var/lib/lifekit', '/srv/openclaw', '/srv/memory', '/srv/google-workspace-mcp', '/srv/google-workspace-mcp-fleet',
    '/srv/finance-sentry/backups'],
  // A container or compose project named like this is a throwaway, never production.
  scratchContainers: ['devclaw-*', 'nm-*', 'tmp-*', '*-scratch*', '*-rehearsal*', '*-test-*'],
  secretPaths: [
    '/srv/lifekit-secrets', '~/.config/sops', '~/.ssh', '~/.config/lifekit', '~/.claude/.credentials.json',
    '/etc/shadow', '/etc/gshadow', '/root/.ssh', '/proc/*/environ',
    // Secret files on the box that the fleet-policy list never named, and other accounts' homes reached through sudo.
    '/srv/openclaw/secret-key', '/srv/dashboard/.env*', '/srv/devclaw/.env*', '/srv/devclaw/secrets.env',
    '/srv/google-workspace-mcp*/credentials', '~/.claude-infinitary-*/.credentials.json',
    '/home/*/.claude/.credentials.json', '/home/*/.ssh',
  ],
  // Basenames under a secret path that hold nothing secret.
  secretPublic: ['*.pub', 'known_hosts', 'known_hosts.old'],
  // Commands that only name a path and never print its content.
  nameOnly: ['ls', 'stat', 'test', '[', '[[', 'du', 'realpath', 'readlink', 'dirname', 'basename', 'namei',
    'getfacl', 'find', 'echo', 'printf', 'cd', 'pushd', 'fuser', 'ssh-add', 'ssh-keyscan', 'true', 'false', 'for', 'select', 'case'],
  // Commands that walk a whole directory, so a directory holding a secret counts.
  recursiveTools: ['tar', 'rsync', 'rg', 'zip', '7z', '7za'],
  restartVerbs: ['stop', 'restart', 'disable', 'mask', 'try-restart', 'reload-or-restart', 'try-reload-or-restart', 'kill', 'isolate', 'rescue', 'emergency'],
  powerVerbs: ['reboot', 'poweroff', 'halt', 'kexec', 'soft-reboot', 'suspend', 'hibernate', 'hybrid-sleep'],
  // The local daemon's sockets; any other unix socket is a separate (throwaway) daemon.
  dockerSockets: ['/var/run/docker.sock', '/run/docker.sock'],
};

const WRAPPERS_WITH_OPT_ARG = {
  sudo: new Set(['-u', '-g', '-h', '-p', '-C', '-D', '-r', '-t', '-U', '-T', '-R', '--user', '--group', '--host', '--prompt', '--chdir']),
  timeout: new Set(['-s', '-k', '--signal', '--kill-after']),
  xargs: new Set(['-n', '-I', '-L', '-P', '-s', '-d', '-E', '-a']),
  nice: new Set(['-n']),
  ionice: new Set(['-c', '-n', '-p']),
  env: new Set(['-u', '-C', '-S', '-P']),
  stdbuf: new Set(['-i', '-o', '-e']),
};
const TRANSPARENT = new Set(['sudo', 'env', 'timeout', 'nice', 'ionice', 'nohup', 'time', 'command', 'exec', 'builtin',
  'stdbuf', 'setsid', 'xargs', 'doas', 'chronic', 'then', 'do', 'else', 'elif', 'if', 'while', 'until', '{', '!']);
const SHELLS = new Set(['bash', 'sh', 'zsh', 'dash', 'ksh', 'ash']);
const INTERPRETERS = { python: ['-c'], python3: ['-c'], node: ['-e', '--eval', '-p'], perl: ['-e', '-E'], ruby: ['-e'], php: ['-r'] };

// ---------- shell tokenizer ----------

// Splits a command line the way the shell does for the facts we judge: simple commands, their
// words, redirections, heredoc bodies and the text inside $(...) or backticks. Not a full parser.
export function parseShell(src) {
  const text = src.replace(/\r\n?/g, '\n');
  const segments = [];
  let seg = newSeg();
  let cur = '';
  let started = false;
  let glob = false;
  let dynamic = false;
  let pendingRedir = null;
  const pendingHeredocs = [];
  let i = 0;

  function newSeg() { return { words: [], redirs: [], heredoc: null, herestring: null, nested: [] }; }
  function endWord() {
    if (!started) return;
    const w = { text: cur, glob, dynamic };
    if (pendingRedir) { seg.redirs.push({ op: pendingRedir, target: w }); pendingRedir = null; } else seg.words.push(w);
    cur = ''; started = false; glob = false; dynamic = false;
  }
  function endSeg() {
    endWord();
    pendingRedir = null;
    if (seg.words.length || seg.redirs.length || seg.nested.length) segments.push(seg);
    const done = seg;
    seg = newSeg();
    return done;
  }
  function readBalanced(from, open, close) {
    let depth = 1; let j = from; let quote = '';
    while (j < text.length) {
      const c = text[j];
      if (quote) { if (c === '\\' && quote === '"') j++; else if (c === quote) quote = ''; } else if (c === "'" || c === '"') quote = c;
      else if (c === '\\') j++;
      else if (c === open) depth++;
      else if (c === close && --depth === 0) return j;
      j++;
    }
    return text.length;
  }
  function readBacktick(from) {
    let j = from;
    while (j < text.length && text[j] !== '`') { if (text[j] === '\\') j++; j++; }
    return j;
  }
  function dollar(inDouble) {
    // text[i] === '$'
    if (text[i + 1] === '(') {
      const end = readBalanced(i + 2, '(', ')');
      seg.nested.push(text.slice(i + 2, end));
      cur += '$(...)'; started = true; dynamic = true; i = end + 1; return;
    }
    const m = /^\$(\{HOME\}|HOME)(?![A-Za-z0-9_])/.exec(text.slice(i));
    if (m) { cur += '~HOME~'; started = true; i += m[0].length; return; }
    const v = /^\$(\{[^}]*\}|[A-Za-z_][A-Za-z0-9_]*|[0-9@*#?!$-])/.exec(text.slice(i));
    if (v) { cur += v[0]; started = true; dynamic = true; i += v[0].length; return; }
    cur += '$'; started = true; i++;
    void inDouble;
  }

  while (i < text.length) {
    const c = text[i];
    if (c === '\\') {
      if (text[i + 1] === '\n') { i += 2; continue; }
      cur += text[i + 1] ?? ''; started = true; i += 2; continue;
    }
    if (c === "'") {
      const end = text.indexOf("'", i + 1);
      const stop = end < 0 ? text.length : end;
      cur += text.slice(i + 1, stop); started = true; i = stop + 1; continue;
    }
    if (c === '"') {
      i++; started = true;
      while (i < text.length && text[i] !== '"') {
        if (text[i] === '\\' && i + 1 < text.length) { cur += text[i + 1]; i += 2; continue; }
        if (text[i] === '$') { dollar(true); continue; }
        if (text[i] === '`') { const end = readBacktick(i + 1); seg.nested.push(text.slice(i + 1, end)); cur += '`..`'; dynamic = true; i = end + 1; continue; }
        cur += text[i]; i++;
      }
      i++; continue;
    }
    if (c === '$') { dollar(false); continue; }
    if (c === '`') {
      const end = readBacktick(i + 1); seg.nested.push(text.slice(i + 1, end));
      cur += '`..`'; started = true; dynamic = true; i = end + 1; continue;
    }
    if (c === '#' && !started) { while (i < text.length && text[i] !== '\n') i++; continue; }
    if (c === '\n') {
      const done = endSeg(); i++;
      while (pendingHeredocs.length) {
        const h = pendingHeredocs.shift();
        const lines = [];
        while (i < text.length) {
          let end = text.indexOf('\n', i); if (end < 0) end = text.length;
          const line = text.slice(i, end); i = end + 1;
          if ((h.strip ? line.replace(/^\t+/, '') : line) === h.word) break;
          lines.push(line);
        }
        h.owner.heredoc = lines.join('\n');
        void done;
      }
      continue;
    }
    if (c === ' ' || c === '\t') { endWord(); i++; continue; }
    if (c === ';' || c === '|' || c === '&' || c === '(' || c === ')') {
      if (c === '&' && (text[i + 1] === '>' || text[i - 1] === '>')) { if (text[i + 1] === '>') { endWord(); pendingRedir = '>'; i += 2; if (text[i] === '>') i++; continue; } cur += c; started = true; i++; continue; }
      endSeg(); i++;
      while (text[i] === c || (c === '|' && text[i] === '&')) i++;
      continue;
    }
    if (c === '<' || c === '>') {
      if (started && /^[0-9]+$/.test(cur) && !pendingRedir) { cur = ''; started = false; } else endWord();
      if (text.startsWith('<<<', i)) { i += 3; pendingRedir = '<<<'; continue; }
      if (text.startsWith('<<', i)) {
        i += 2; let strip = false; if (text[i] === '-') { strip = true; i++; }
        while (text[i] === ' ' || text[i] === '\t') i++;
        let word = ''; let q = '';
        while (i < text.length && !/[\s;|&()<>]/.test(text[i])) { if (text[i] === "'" || text[i] === '"') { q = q || text[i]; } else word += text[i]; i++; }
        pendingHeredocs.push({ word, strip, owner: seg });
        continue;
      }
      if (c === '<' && text[i + 1] === '(') { const end = readBalanced(i + 2, '(', ')'); seg.nested.push(text.slice(i + 2, end)); i = end + 1; continue; }
      if (c === '>' && text[i + 1] === '(') { const end = readBalanced(i + 2, '(', ')'); seg.nested.push(text.slice(i + 2, end)); i = end + 1; continue; }
      let op = c; i++;
      if (c === '>' && (text[i] === '>' || text[i] === '|')) { op = text[i] === '>' ? '>>' : '>'; i++; }
      if (c === '>' && text[i] === '&') { i++; op = '>&'; }
      pendingRedir = op; continue;
    }
    if (c === '*' || c === '?' || c === '[') glob = true;
    cur += c; started = true; i++;
  }
  endSeg();
  // A heredoc whose terminator never came still belongs to its owner.
  for (const h of pendingHeredocs) h.owner.heredoc = h.owner.heredoc ?? '';
  // Heredoc owners that were already pushed keep their reference; ones still unpushed are in segments.
  return segments;
}

// ---------- path facts ----------

const norm = (p) => path.posix.normalize(p.replace(/\\/g, '/').replace(/^[A-Za-z]:(?=\/)/, '')).replace(/(.)\/$/, '$1');

function globToRegExp(g) {
  let r = '';
  for (const ch of g) r += ch === '*' ? '[^/]*' : ch === '?' ? '[^/]' : ch.replace(/[.+^${}()|\\[\]]/g, '\\$&');
  return new RegExp(`^${r}$`, 'i');
}
const fnmatch = (pattern, name) => globToRegExp(pattern).test(name);

// Two segments can name the same entry when either holds a glob that matches the other.
function segMatch(a, b) {
  const ga = /[*?[]/.test(a); const gb = /[*?[]/.test(b);
  if (!ga && !gb) return a.toLowerCase() === b.toLowerCase() || a === b;
  if (ga && !gb) return fnmatch(a, b);
  if (gb && !ga) return fnmatch(b, a);
  return true;
}

// How a path (possibly holding globs) relates to a root: "inside" (the root or below it),
// "above" (a directory that contains the root) or null.
export function relate(p, root) {
  const a = p.split('/').filter(Boolean); const b = root.split('/').filter(Boolean);
  const n = Math.min(a.length, b.length);
  for (let k = 0; k < n; k++) if (!segMatch(a[k], b[k])) return null;
  return a.length >= b.length ? 'inside' : 'above';
}

export function makeEnv(home = os.homedir(), cwd = process.cwd()) {
  const h = norm(home);
  const expand = (p) => norm(p.replace(/^~(?=\/|$)/, h));
  return {
    home: h,
    cwd: norm(cwd),
    secrets: POLICY.secretPaths.map(expand),
    dataRoots: POLICY.dataRoots.map(expand),
    volRoot: expand(POLICY.dockerVolumeRoot),
    expand,
  };
}

// A word to an absolute path, or null when it cannot be one.
function toPath(word, env, cwd) {
  let t = word.text.replace(/~HOME~/g, env.home);
  if (word.dynamic && /\$|\(\.\.\)|`/.test(t)) return null;
  if (t === '~' || t.startsWith('~/')) t = env.home + t.slice(1);
  if (!t || t.startsWith('-') || /^[a-z][a-z0-9+.-]*:\/\//i.test(t)) return null;
  const n = norm(t.replace(/\\/g, '/'));
  return n.startsWith('/') ? n : norm(`${cwd}/${n}`);
}

function secretHit(p, env, { recursive = false } = {}) {
  const base = p.split('/').pop();
  for (const root of env.secrets) {
    const rel = relate(p, root);
    if (rel === 'inside') {
      if (POLICY.secretPublic.some((g) => fnmatch(g, base)) && relate(p, root) === 'inside' && p.split('/').length > root.split('/').length) continue;
      return root;
    }
    if (rel === 'above' && recursive) return root;
  }
  return null;
}

// Candidate paths inside one argument: `-v SRC:DST`, `--mount source=SRC`, `--opt=PATH`.
function argPaths(word, env, cwd) {
  const out = [];
  const whole = toPath(word, env, cwd); if (whole) out.push(whole);
  const t = word.text.replace(/~HOME~/g, env.home);
  for (const part of t.split(/[=:,]/)) {
    if (part === t || !part) continue;
    const p = toPath({ text: part, dynamic: false }, env, cwd); if (p && p.startsWith('/')) out.push(p);
  }
  return [...new Set(out)];
}

// ---------- the judge ----------

class Verdict {
  constructor() { this.items = []; }
  add(category, reason) { if (!this.items.some((x) => x.reason === reason)) this.items.push({ category, reason }); }
}

const base = (s) => s.replace(/^.*[\\/]/, '').replace(/\.exe$/i, '');
const flagsOf = (args) => args.filter((a) => a.text.startsWith('-')).map((a) => a.text);
const hasShort = (args, letters) => flagsOf(args).some((f) => !f.startsWith('--') && [...letters].some((l) => f.includes(l)));
const hasLong = (args, ...names) => flagsOf(args).some((f) => names.some((n) => f === n || f.startsWith(`${n}=`)));

// Which Docker daemon a DOCKER_HOST or -H value names: the local one, another unix socket
// (a throwaway daemon), or a remote ssh:// or tcp:// one, which is production-like.
function daemonOf(value) {
  if (!value) return 'local';
  const m = /^unix:\/\/(\/.*)$/.exec(value);
  if (!m) return 'remote';
  return POLICY.dockerSockets.includes(path.posix.normalize(m[1])) ? 'local' : 'isolated';
}

// Words an option consumes, read like getopt: in a cluster such as -nu or -Eu the first letter that
// takes an argument ends the cluster; the rest of the word is that argument (-uroot), and only a
// letter at the end of the word takes the next word.
function optionWords(opt, withArg) {
  if (withArg.has(opt)) return 2;
  if (!/^-[A-Za-z]{2,}$/.test(opt)) return 1;
  const letters = [...opt.slice(1)];
  const at = letters.findIndex((l) => withArg.has(`-${l}`));
  return at === letters.length - 1 ? 2 : 1;
}

function stripWrappers(words, assignments) {
  let w = words.slice();
  for (;;) {
    while (w.length && /^[A-Za-z_][A-Za-z0-9_]*=/.test(w[0].text)) {
      const [k, ...v] = w[0].text.split('=');
      assignments[k] = v.join('='); w = w.slice(1);
    }
    if (!w.length) break;
    const name = base(w[0].text);
    if (w[0].text.startsWith('$')) { w = w.slice(1); continue; }
    if (!TRANSPARENT.has(name)) break;
    if (name === 'time' || name === 'command' || name === 'exec' || name === 'builtin' || ['then', 'do', 'else', 'elif', 'if', 'while', 'until', '{', '!'].includes(name)) { w = w.slice(1); continue; }
    let k = 1;
    const withArg = WRAPPERS_WITH_OPT_ARG[name] ?? new Set();
    if (name === 'timeout') {
      while (k < w.length && w[k].text.startsWith('-')) k += withArg.has(w[k].text) ? 2 : 1;
      k += 1; // the duration
    } else {
      while (k < w.length && (w[k].text.startsWith('-') || (name === 'env' && /^[A-Za-z_][A-Za-z0-9_]*=/.test(w[k].text)))) {
        if (name === 'sudo' && /^-[A-Za-z]+$/.test(w[k].text)) {
          // Letters up to the first one that takes an argument are flags; the rest is its argument.
          const letters = [...w[k].text.slice(1)];
          const flags = letters.slice(0, letters.findIndex((l) => withArg.has(`-${l}`)) + 1 || undefined);
          if (flags.some((l) => l === 'i' || l === 's')) return { words: [{ text: 'sudo-shell' }], assignments };
          if (flags.some((l) => 'lvV'.includes(l))) return { words: [], assignments };
        }
        if (name === 'env' && /^[A-Za-z_]/.test(w[k].text)) { const [ek, ...ev] = w[k].text.split('='); assignments[ek] = ev.join('='); }
        const opt = w[k].text;
        k += optionWords(opt, withArg);
      }
    }
    w = w.slice(k);
  }
  return { words: w, assignments };
}

function judgeSegment(seg, ctx, v) {
  const { env } = ctx;
  const { words, assignments } = stripWrappers(seg.words, { ...ctx.assignments });
  const daemon = assignments.DOCKER_HOST != null ? daemonOf(assignments.DOCKER_HOST) : ctx.daemon;
  const cwd = ctx.cwd;

  // Redirections: a read from a secret path, or any `>` overwrite of data under a production root.
  for (const r of seg.redirs) {
    const p = r.op === '<<<' ? null : toPath(r.target, env, cwd);
    if (r.op === '<<<') seg.herestring = r.target.text;
    else if (r.op === '<') {
      const hit = p && secretHit(p, env); if (hit) v.add('secret', `reads secret path ${p} (${hit}) through a redirect`);
    } else if (p && ctx.hostRules && (r.op === '>' || r.op === '>|')) {
      const root = underData(p, env);
      if (root && relate(p, root) === 'inside') v.add('data', `overwrites ${p} under production data root ${root}`);
    }
  }
  if (!words.length) return;

  const cmd = words[0].text === 'sudo-shell' ? 'sudo-shell' : base(words[0].text);
  const args = words.slice(1);
  const texts = args.map((a) => a.text);

  if (cmd === 'sudo-shell') { v.add('host', 'opens a root shell through sudo, whose commands the hook cannot read'); return; }

  if (SHELLS.has(cmd)) {
    const ci = texts.findIndex((t) => /^-[a-z]*c[a-z]*$/.test(t));
    if (ci >= 0 && args[ci + 1]) judgeText(args[ci + 1].text, ctx, v);
    else if (seg.heredoc != null) judgeText(seg.heredoc, ctx, v);
    else if (seg.herestring != null) judgeText(seg.herestring, ctx, v);
    return;
  }
  if (cmd === 'eval') { judgeText(texts.join(' '), ctx, v); return; }
  if (cmd === 'cd' || cmd === 'pushd') {
    const target = args.find((a) => !a.text.startsWith('-')); const p = target && toPath(target, env, cwd);
    if (p) ctx.cwd = p;
    return;
  }
  const flags = INTERPRETERS[cmd] ?? INTERPRETERS[cmd.replace(/[0-9.]+$/, '')];
  if (flags) {
    const fi = texts.findIndex((t) => flags.includes(t) || (/^-[a-zA-Z]{2,}$/.test(t) && flags.includes(`-${t.slice(-1)}`)));
    const script = fi >= 0 ? args[fi + 1]?.text : (seg.heredoc ?? null);
    if (script) judgeScript(script, ctx, v);
    return;
  }
  if (cmd === 'docker' || cmd === 'podman' || cmd === 'docker-compose') judgeDocker(cmd, args, env, cwd, v, { daemon, hostRules: ctx.hostRules });

  judgeHost(cmd, args, texts, v, ctx.hostRules);
  judgePaths(cmd, args, texts, seg, env, cwd, v, ctx.hostRules);
}

function judgeHost(cmd, args, texts, v, hostRules) {
  const plain = texts.filter((t) => !t.startsWith('-'));
  if (cmd === 'sops') {
    const decode = texts.some((t) => ['-d', '--decrypt', 'decrypt', 'exec-env', 'exec-file', '--extract'].includes(t) || /^-[a-z]*d[a-z]*$/.test(t));
    const files = plain.filter((t) => /(^|\/)secrets\/|\.sops(\.|$)|lifekit(-gateway)?\.env/.test(t));
    if (decode && files.length) v.add('secret', `sops decodes ${files[0]}`);
    return;
  }
  if (!hostRules) return;
  if (cmd === 'systemctl') {
    if (texts.includes('--user')) return;
    const verb = plain[0];
    if (POLICY.restartVerbs.includes(verb)) v.add('host', `systemctl ${verb} ${plain.slice(1).join(' ')}`.trim() + ' changes a host unit');
    else if (POLICY.powerVerbs.includes(verb)) v.add('host', `systemctl ${verb} takes the host down`);
  } else if (cmd === 'service' && plain.length >= 2 && POLICY.restartVerbs.includes(plain[1])) {
    v.add('host', `service ${plain[0]} ${plain[1]} changes a host service`);
  } else if (['reboot', 'shutdown', 'poweroff', 'halt'].includes(cmd) && !texts.includes('-c') && !texts.includes('--help')) {
    v.add('host', `${cmd} takes the host down`);
  } else if (/^mkfs(\.|$)/.test(cmd)) {
    v.add('host', `${cmd} formats a device`);
  } else if (cmd === 'dd' && texts.some((t) => /^of=\/dev\//.test(t))) {
    v.add('host', 'dd writes to a device');
  } else if (cmd === 'tailscale' && ['serve', 'funnel', 'down', 'logout', 'up', 'set'].includes(plain[0]) && !plain.includes('status')) {
    v.add('host', `tailscale ${plain[0]} changes the host's tailnet access`);
  }
}

// `docker exec C env`, `printenv`, or `sh -c 'env | ...'`: prints every secret the container holds.
function execDumpsEnv(args, flavor) {
  const withArg = new Set(['-e', '--env', '-u', '--user', '-w', '--workdir', '--env-file', '--index']);
  const texts = args.map((a) => a.text);
  const at = texts.findIndex((t) => t === 'exec');
  const pos = [];
  for (let i = at + 1; i < texts.length; i++) {
    if (texts[i].startsWith('-')) { if (withArg.has(texts[i])) i++; } else pos.push(texts[i]);
  }
  void flavor;
  const [, first, ...tail] = pos;
  if (!first) return false;
  const name = base(first);
  if (name === 'printenv') return true;
  if (name === 'env') return !tail.some((t) => !t.startsWith('-'));
  if (SHELLS.has(name)) {
    const ci = texts.findIndex((t) => /^-[a-z]*c$/.test(t));
    return ci >= 0 && /(^|[;&|\s(`])(env|printenv)\s*($|[;&|>)`])/.test(texts[ci + 1] ?? '');
  }
  return false;
}

function judgeDocker(cmd, args, env, cwd, v, { daemon, hostRules }) {
  const texts = args.map((a) => a.text);
  const scratch = (n) => POLICY.scratchContainers.some((g) => fnmatch(g, n));
  // Global options before the subcommand.
  let k = 0; let project = null; let flagDaemon = null;
  const globalWithArg = new Set(['-H', '--host', '-c', '--context', '--config', '-l', '--log-level', '-p', '--project-name', '-f', '--file', '--profile', '--env-file', '--project-directory']);
  const sub = [];
  while (k < texts.length) {
    const t = texts[k];
    if (t.startsWith('-')) {
      if (t === '-H' || t === '--host') flagDaemon = daemonOf(texts[k + 1]); else if (t.startsWith('--host=')) flagDaemon = daemonOf(t.slice(7));
      else if (t === '-c' || t === '--context' || t.startsWith('--context=')) flagDaemon = 'remote';
      if (t === '-p' || t === '--project-name') project = texts[k + 1]; else if (t.startsWith('--project-name=')) project = t.split('=')[1];
      k += globalWithArg.has(t) ? 2 : 1; continue;
    }
    sub.push(t); k++;
  }
  const isCompose = cmd === 'docker-compose' || sub[0] === 'compose';
  const verbs = cmd === 'docker-compose' ? sub : (sub[0] === 'compose' ? sub.slice(1) : sub);
  const rest = (from) => args.filter((a) => !a.text.startsWith('-')).map((a) => a.text).slice(from);

  const where = flagDaemon ?? daemon;
  if (where === 'isolated') return;
  const prod = where === 'remote' || hostRules;
  const verb0 = isCompose ? verbs[0] : (verbs[0] === 'container' ? verbs[1] : verbs[0]);
  if (verb0 === 'exec' && execDumpsEnv(args, isCompose ? 'compose' : 'docker')) v.add('secret', 'docker exec prints the container\'s environment, which holds its secrets');
  if (['run', 'create'].includes(verb0)) {
    // Handing a secret path (or a directory holding one) to a container is a read of it.
    for (const a of args) for (const p of argPaths(a, env, cwd)) { const hit = secretHit(p, env, { recursive: true }); if (hit) v.add('secret', `mounts ${p}, which holds secret path ${hit}, into a container`); }
  }
  if (!prod) return;
  if (isCompose) {
    if (['up', 'down', 'stop', 'restart', 'rm', 'kill'].includes(verbs[0]) && !(project && scratch(project))) {
      v.add('host', `docker compose ${verbs[0]} changes the containers of a compose project${project ? ` (${project})` : ''}`);
    }
    if (verbs[0] === 'down' && texts.some((t) => t === '-v' || t === '--volumes') && !(project && scratch(project))) v.add('data', 'docker compose down -v deletes the project\'s volumes');
    return;
  }
  if (verbs[0] === 'volume' && ['rm', 'remove', 'prune'].includes(verbs[1])) {
    const names = rest(2);
    const dynamic = args.some((a) => a.dynamic);
    if (verbs[1] === 'prune' || dynamic || !names.length || names.some((n) => !POLICY.cacheVolumes.some((g) => fnmatch(g, n)))) {
      v.add('data', `docker volume ${verbs[1]} ${names.join(' ')}`.trim() + ' deletes a volume outside the cache volumes');
    }
    return;
  }
  if (verbs[0] === 'system' && verbs[1] === 'prune' && texts.some((t) => t === '--volumes')) { v.add('data', 'docker system prune --volumes deletes unused volumes'); return; }
  const cverb = verbs[0] === 'container' ? verbs[1] : verbs[0];
  if (['stop', 'restart', 'rm', 'kill'].includes(cverb)) {
    const skip = verbs[0] === 'container' ? 2 : 1;
    const names = rest(skip);
    const dynamic = args.some((a) => a.dynamic);
    if (dynamic || !names.length || names.some((n) => !scratch(n))) v.add('host', `docker ${cverb} ${names.join(' ')}`.trim() + ' stops or removes a container');
  }
}

// The production data root a path is under or above, unless it is a cache volume.
function underData(p, env) {
  const depth = env.volRoot.split('/').filter(Boolean).length;
  const segs = p.split('/').filter(Boolean);
  if (relate(p, env.volRoot) === 'inside' && segs.length > depth && POLICY.cacheVolumes.some((g) => fnmatch(g, segs[depth]))) return null;
  for (const r of [...env.dataRoots, env.volRoot]) if (relate(p, r)) return r;
  return null;
}

function judgePaths(cmd, args, texts, seg, env, cwd, v, hostRules) {
  const recursiveFlag = hasShort(args, 'rRa') || hasLong(args, '--recursive', '--archive', '--dereference-recursive');

  // Production data: rm -r, mv, truncation.
  const dataTargets = () => args.filter((a) => !a.text.startsWith('-')).map((a) => toPath(a, env, cwd)).filter(Boolean);
  if (!hostRules) { /* production data lives on the VPS, not on a PC */ } else if (cmd === 'rm' && recursiveFlag) {
    for (const p of dataTargets()) { const r = underData(p, env); if (r) v.add('data', `rm -r ${p} deletes production data under ${r}`); }
  } else if (cmd === 'mv') {
    const targetDir = texts.findIndex((t) => t === '-t' || t === '--target-directory');
    const srcs = dataTargets().slice(0, targetDir >= 0 ? undefined : -1);
    for (const p of srcs) { const r = underData(p, env); if (r) v.add('data', `mv moves production data ${p} out of ${r}`); }
  } else if (cmd === 'truncate' || cmd === 'shred' || cmd === 'unlink') {
    for (const p of dataTargets()) { const r = underData(p, env); if (r) v.add('data', `${cmd} destroys production data ${p} under ${r}`); }
  } else if (cmd === 'dd') {
    for (const a of args) { const m = /^of=(.+)$/.exec(a.text); const p = m && toPath({ text: m[1], dynamic: a.dynamic }, env, cwd); const r = p && underData(p, env); if (r) v.add('data', `dd overwrites ${p} under ${r}`); }
  } else if (cmd === 'tee' && !hasShort(args, 'a')) {
    for (const p of dataTargets()) { const r = underData(p, env); if (r && relate(p, r) === 'inside') v.add('data', `tee overwrites ${p} under ${r}`); }
  } else if (cmd === 'find' && (texts.includes('-delete') || texts.includes('-exec') || texts.includes('-execdir'))) {
    const execRm = texts.some((t, k) => (t === '-exec' || t === '-execdir') && ['rm', 'shred', 'unlink'].includes(base(texts[k + 1] ?? '')));
    if (texts.includes('-delete') || execRm) for (const p of dataTargets()) { const r = underData(p, env); if (r) v.add('data', `find -delete or -exec rm under ${p} deletes production data under ${r}`); }
  }

  // Secrets: any argument that resolves into a secret path, unless the command only names it.
  const findExec = cmd === 'find' && (texts.includes('-exec') || texts.includes('-execdir'));
  if (POLICY.nameOnly.includes(cmd) && !findExec) return;
  if (cmd === 'ssh-keygen' && (hasShort(args, 'ly'))) return;
  if (cmd === 'grep' || cmd === 'egrep' || cmd === 'fgrep' || cmd === 'rg') {
    if (hasShort(args, 'lLcq') || hasLong(args, '--files-with-matches', '--files-without-match', '--count', '--quiet')) return;
  }
  const recursive = POLICY.recursiveTools.includes(cmd)
    || (['cp', 'grep', 'egrep', 'fgrep', 'scp', 'chmod', 'chown'].includes(cmd) && recursiveFlag && cmd !== 'chmod' && cmd !== 'chown')
    || (cmd === 'find' && (texts.includes('-exec') || texts.includes('-execdir')))
    || (cmd === 'grep' && hasLong(args, '--directories=recurse'));
  const sshLike = ['ssh', 'scp', 'sftp'].includes(cmd);
  for (let i = 0; i < args.length; i++) {
    if (sshLike && texts[i - 1] === '-i') continue;
    if (cmd === 'find' && args[i].text.startsWith('-') && !['-exec', '-execdir'].includes(args[i].text)) { /* option */ }
    for (const p of argPaths(args[i], env, cwd)) {
      const hit = secretHit(p, env, { recursive });
      if (hit) { v.add('secret', `${cmd} reads secret path ${p} (${hit})`); }
    }
  }
  void seg;
}

// Judges the commands a script visibly runs and the paths it names.
function judgeScript(script, ctx, v) {
  const literals = [];
  for (const m of script.matchAll(/"((?:[^"\\]|\\.)*)"|'((?:[^'\\]|\\.)*)'/g)) literals.push(m[1] ?? m[2]);
  for (const m of script.matchAll(/qx\s*[{(\[<]([^})\]>]*)[})\]>]|`([^`]*)`/g)) literals.push(m[1] ?? m[2]);
  if (!literals.length) return;
  for (const lit of literals) {
    for (const piece of lit.split(/[\s:,]+/)) {
      if (!piece.startsWith('/') && !piece.startsWith('~')) continue;
      const p = makeEnvPath(piece, ctx.env);
      const hit = secretHit(p, ctx.env, { recursive: false });
      if (hit) v.add('secret', `a script names secret path ${p} (${hit})`);
    }
    judgeText(lit, ctx, v);
  }
  // Argument lists such as ["sudo", "systemctl", "restart", "docker"] run as one command.
  for (let k = 0; k < Math.min(literals.length, 40); k++) judgeText(literals.slice(k).join(' '), ctx, v);
}
function makeEnvPath(piece, env) { return norm(piece.replace(/^~(?=\/|$)/, env.home).replace(/\$HOME|\$\{HOME\}/g, env.home)); }

export function judgeText(text, ctx, v) {
  if ((ctx.depth = (ctx.depth ?? 0) + 1) > 8) return;
  const sub = { ...ctx, cwd: ctx.cwd, assignments: { ...ctx.assignments } };
  const owned = [];
  for (const seg of parseShell(text)) {
    owned.push(seg);
    for (const n of seg.nested) judgeText(n, sub, v);
    judgeSegment(seg, sub, v);
  }
  ctx.depth -= 1;
  return owned;
}

// ---------- hook entry ----------

export function evaluate(input, { home = os.homedir(), platform = process.platform } = {}) {
  const tool = input.tool_name;
  const ti = input.tool_input ?? {};
  const cwd = input.cwd || process.cwd();
  const env = makeEnv(home, cwd);
  const v = new Verdict();
  const ctx = { env, cwd: env.cwd, assignments: {}, daemon: daemonOf(process.env.DOCKER_HOST), hostRules: platform !== 'win32', depth: 0 };
  if (tool === 'Bash' && typeof ti.command === 'string') judgeText(ti.command, ctx, v);
  else if (tool === 'Read' || tool === 'NotebookRead') {
    const p = ti.file_path ?? ti.notebook_path;
    if (typeof p === 'string') { const abs = toPath({ text: p, dynamic: false }, env, env.cwd); const hit = abs && secretHit(abs, env); if (hit) v.add('secret', `the Read tool reads secret path ${abs} (${hit})`); }
  } else if (tool === 'Grep') {
    if (typeof ti.path === 'string') { const abs = toPath({ text: ti.path, dynamic: false }, env, env.cwd); const hit = abs && secretHit(abs, env, { recursive: true }); if (hit) v.add('secret', `the Grep tool searches ${abs}, which holds secret path ${hit}`); }
  }
  return v.items;
}

export function answer(items) {
  if (!items.length) return null;
  const why = items.map((x) => x.reason).join('; ');
  return {
    hookSpecificOutput: {
      hookEventName: 'PreToolUse',
      permissionDecision: 'ask',
      permissionDecisionReason: `lifekit-guard: ${why}. Needs the captain's yes for this exact call.`,
    },
  };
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
  try { out = answer(evaluate(input)); } catch (e) { return failOpen(e?.message ?? String(e)); }
  if (out) process.stdout.write(`${JSON.stringify(out)}\n`);
}

if (path.basename(process.argv[1] ?? '') === 'lifekit-guard.mjs') await main();
