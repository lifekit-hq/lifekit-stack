#!/usr/bin/env node
// lifekit-guard: one file, no dependency beyond node, frozen (docs/runbook.md, "Guard hook"). A Claude Code
// PreToolUse hook that answers "ask", never deny, before a plainly typed command or tool call
//   - deletes production data (files under the data roots, docker volumes, prune, mkfs, dd to a device),
//   - powers the host down or stops a daemon the whole stack stands on,
//   - changes what Tailscale serves or publishes,
//   - enters WSL from Windows other than through crew-wsl, or
//   - reads or writes a secret file.
// It reads the words a command types. It does not read scripts, interpreter text or docker's state, and it
// does not look at single containers. It stops mistakes, not a determined agent. A change needs a real
// command that did harm or was wrongly held.
import os from 'node:os';
import path from 'node:path';

// A Windows path arrives as C:\Users\x\..., so every path is folded to forward slashes without a drive.
const fold = (p) => p.replace(/\\/g, '/').replace(/^[A-Za-z]:(?=\/)/, '');
const HOME = fold(os.homedir());
const DATA = ['/var/lib/lifekit', '/srv/openclaw', '/srv/memory', '/srv/google-workspace-mcp', '/srv/google-workspace-mcp-fleet',
  '/srv/finance-sentry/backups', '/var/lib/docker/volumes'];
const USER = `/home/[^/]+|/Users/[^/]+|/root|${HOME.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')}`;
const SECRET = [/^\/srv\/lifekit-secrets(\/|$)/, /^\/etc\/g?shadow$/, /^\/proc\/[^/]+\/environ$/, /^\/srv\/openclaw\/secret-key/,
  /^\/srv\/(dashboard|devclaw)\/(\.env|secrets\.env)/, /^\/srv\/google-workspace-mcp[^/]*\/credentials(\/|$)/,
  new RegExp(`^(${USER})/\\.(ssh|git-credentials|npmrc)(/|$)`), new RegExp(`^(${USER})/\\.config/(sops|lifekit|gh|gcloud|hcloud)(/|$)`),
  new RegExp(`^(${USER})/\\.claude[^/]*/\\.credentials\\.json$`)];
const SECRET_DIRS = [`${HOME}/.ssh`, `${HOME}/.config/sops`, `${HOME}/.config/gh`, `${HOME}/.config/gcloud`, `${HOME}/.config/hcloud`, '/srv/lifekit-secrets'];
// Inside WSL the captain's own cloud logins are one command away; Node reads the kernel's name for it.
// A `--wsl=yes|no` word in the hook's command line stands in for the kernel's name, for the tests; it switches no other rule.
const WSL_ARG = process.argv.find((a) => /^--wsl=(yes|no)$/.test(a));
const WSL = WSL_ARG ? WSL_ARG === '--wsl=yes' : /microsoft/i.test(os.release());
const CLOUD = new Set(['gh', 'gcloud', 'hcloud']);
const PUBLIC = /(\.pub|\/known_hosts(\.old)?)$/;
// These name a path without opening it.
const NAME_ONLY = new Set(['ls', 'stat', 'test', '[', '[[', 'du', 'find', 'echo', 'printf', 'cd', 'mkdir', 'realpath', 'readlink', 'dirname', 'basename', 'export', 'for']);
const RECURSIVE = new Set(['tar', 'rsync', 'zip', 'rg', 'scp']);
const DELETERS = new Set(['rm', 'rmdir', 'shred', 'unlink', 'truncate']);
const SHELLS = new Set(['sh', 'bash', 'dash', 'zsh', 'ksh']);
const KEYWORDS = new Set(['{', '}', '!', 'if', 'then', 'else', 'elif', 'do', 'while', 'until', 'time']);
// A wrapper runs the words after it. Its value is the options that take a word of their own.
const WRAPPERS = { sudo: ['-u', '-g', '-h', '-p', '-C', '-D', '-R', '-T'], env: ['-u', '-C', '-S'], timeout: ['-s', '-k'], nice: ['-n'], nohup: [], command: [],
  exec: ['-a'], stdbuf: ['-i', '-o', '-e'], xargs: ['-n', '-I', '-P', '-d', '-L', '-s', '-a', '-E'], doas: ['-u'], ionice: ['-c', '-n'], setsid: [] };
const DAEMONS = /^(docker|containerd|tailscaled|ssh|sshd)(\.service|\.socket)?$/;
const POWER = new Set(['reboot', 'poweroff', 'halt', 'shutdown', 'kexec', 'soft-reboot', 'suspend', 'hibernate']);

const base = (w) => path.posix.basename(fold(w ?? ''));
const under = (p, root) => p === root || p.startsWith(`${root}/`);
const touches = (p, roots) => roots.some((r) => under(p, r) || under(r, p));
const secret = (p) => SECRET.some((re) => re.test(p)) && !PUBLIC.test(p);

// The text of a here-document is data for the program it feeds, so it is dropped unless that program is a shell.
function dropHeredocs(src) {
  const lines = src.split('\n'); const out = [];
  for (let i = 0; i < lines.length; i++) {
    const tags = [...lines[i].matchAll(/(?<!<)<<(?!<)-?\s*(['"]?)([A-Za-z_]\w*)\1/g)];
    out.push(lines[i].replace(/(?<!<)<<(?!<)-?\s*(['"]?)([A-Za-z_]\w*)\1/g, ' '));
    for (const m of tags) {
      const feedsShell = /(?:^|[;&|(]\s*)(?:sudo\s+(?:-\S+\s+)*)?(?:ba|da|z|k)?sh\b[^;&|]*$/.test(lines[i].slice(0, m.index));
      for (i++; i < lines.length && lines[i].trim() !== m[2]; i++) if (feedsShell) out.push(lines[i]);
    }
  }
  return out.join('\n');
}

// Split a command line into simple commands, each a list of words with its quotes taken off. The files a
// command redirects to or from are kept apart on its `redirs`: they are not arguments of the command.
function split(src) {
  const cmds = []; let words = []; let cur = null; let q = null; let redir = false; let skip = false; const closers = [];
  const endWord = () => { if (cur !== null) { (redir ? words.redirs : words).push(cur); cur = null; redir = false; } };
  const endCmd = () => { endWord(); redir = false; if (words.length || words.redirs.length) cmds.push(words); words = []; words.redirs = []; };
  words.redirs = [];
  src = dropHeredocs(src);
  for (let i = 0; i < src.length; i++) {
    const c = src[i];
    if (q === "'") { if (c === "'") q = null; else cur += c; continue; }
    // A command inside a double-quoted $( ) or backticks is judged like an unquoted one; the quoted text around it is not a command.
    if (q === '"') {
      if (c === '"') { q = null; skip = false; }
      else if (c === '`' || (c === '$' && src[i + 1] === '(')) { endCmd(); closers.push(c === '`' ? '`' : ')'); if (c === '$') i++; q = null; }
      else if (skip) continue;
      else if (c === '\\' && i + 1 < src.length) cur += src[++i];
      else cur += c;
      continue;
    }
    if (q === null && c === closers.at(-1)) { endCmd(); closers.pop(); q = '"'; skip = true; continue; }
    if (c === "'" || c === '"') { q = c; cur ??= ''; continue; }
    if (c === '\\' && i + 1 < src.length) { i++; if (src[i] !== '\n') cur = (cur ?? '') + src[i]; continue; }
    if (c === '$' && src[i + 1] === '{') { const end = src.indexOf('}', i); if (end > 0) { cur = (cur ?? '') + src.slice(i, end + 1); i = end; continue; } }
    if (c === '$' && src[i + 1] === '(') { endCmd(); i++; continue; }
    if ((c === '>' || c === '<') && src[i + 1] === '(') { endCmd(); continue; }
    if ((c === '>' || c === '<') && src[i + 1] === '&') { if (/^\d*$/.test(cur ?? '')) cur = null; else endWord(); i++; while (/[\d-]/.test(src[i + 1] ?? '')) i++; continue; }
    if (c === '&' && src[i + 1] === '>') continue;
    if (c === '<' || c === '>') { if (/^\d+$/.test(cur ?? '')) cur = null; endWord(); redir = true; continue; }
    if (';&|\n()`'.includes(c)) { endCmd(); continue; }
    if (' \t'.includes(c)) { endWord(); continue; }
    cur = (cur ?? '') + c;
  }
  endCmd();
  return cmds;
}

// Variables set on the same line and a leading ~ are filled in before a word is read as a path.
const expand = (w, state) => w.replace(/\$\{?([A-Za-z_]\w*)\}?/g, (m, n) => state.vars[n] ?? m).replace(/^~(?=\/|$)/, HOME);

function judgeCommand(words, state) {
  let w = words.map((x) => expand(x, state));
  for (;;) {
    const name = base(w[0]);
    if (/^[A-Za-z_]\w*=/.test(w[0] ?? '')) { const [, n, v] = w[0].match(/^([A-Za-z_]\w*)=(.*)$/s); state.vars[n] = v; w = w.slice(1); }
    else if (KEYWORDS.has(w[0]) || ['export', 'local', 'declare', 'readonly'].includes(w[0])) w = w.slice(1);
    else if (name in WRAPPERS) {
      let k = 1;
      while (k < w.length && (w[k].startsWith('-') || /^[A-Za-z_]\w*=/.test(w[k]))) k += WRAPPERS[name].includes(w[k]) ? 2 : 1;
      if (name === 'timeout') k++;
      w = w.slice(k);
    } else break;
  }
  if (!w.length) return null;
  const cmd = base(w[0]).toLowerCase(); const args = w.slice(1); const plain = args.filter((a) => !a.startsWith('-'));
  const abs = (a) => path.posix.resolve(state.cwd, fold(a).replace(/^(--?[\w-]+|[io]f)=/, ''));
  if (cmd === 'cd' && plain[0]) { state.cwd = abs(plain[0]); return null; }
  if (SHELLS.has(cmd) || cmd === 'eval') {
    const k = cmd === 'eval' ? 0 : args.findIndex((a) => /^-[a-z]*c$/.test(a)) + 1;
    return cmd === 'eval' || k > 0 ? judgeScript(args.slice(k).join(' '), state) : null;
  }
  // Until the gh token npm hands to WSL is fixed at its source, every way into WSL asks except the scrubbed one:
  // the program that `-e` or `--exec` runs must be crew-wsl itself, not a word further along a shell script.
  const entry = args.findIndex((a) => a === '-e' || a === '--exec');
  if ((cmd === 'wsl' || cmd === 'wsl.exe') && !(entry >= 0 && base(args[entry + 1]) === 'crew-wsl')) return 'It enters WSL, where the captain\'s own logins are.';
  // gh auth token prints the login's token, so it asks on every computer; the rest of gh, gcloud and hcloud asks only in WSL.
  const tool = cmd.replace(/\.exe$/, '');
  if (tool === 'gh' && plain[0] === 'auth' && (plain[1] === 'token' || (plain[1] === 'status' && args.some((a) => a === '--show-token' || a === '-t')))) return 'It prints the gh login token.';
  if (state.wsl && CLOUD.has(tool) && !args.some((a) => /^(--version|--help|-h)$/.test(a)) && !/^(version|help)$/.test(plain[0] ?? '')) return `It runs ${tool} with the captain's own login inside WSL.`;
  if (DELETERS.has(cmd) && plain.some((a) => touches(abs(a), DATA))) return 'It deletes files under a production data folder.';
  if (cmd === 'find' && args.some((a, k) => a === '-delete' || (/^-(exec|execdir|ok)$/.test(a) && DELETERS.has(base(args[k + 1])))) && args.slice(0, Math.max(0, args.findIndex((a) => a.startsWith('-')))).some((a) => touches(abs(a), DATA))) return 'It deletes files under a production data folder.';
  if (cmd === 'docker' || cmd === 'docker-compose') {
    const line = ` ${args.join(' ')} `;
    if (/ volume (rm|remove|prune) /.test(line)) return 'It removes a docker volume.';
    if (/ (system|container|image|builder|network|buildx) prune /.test(line)) return 'It prunes docker.';
    if (/ down /.test(line) && / (-v|--volumes|-[a-z]*v[a-z]*) /.test(line)) return 'It takes a compose project down with its volumes.';
    if (/ (exec|run) /.test(line) && args.some((a, k) => /^(env|printenv)\s*($|[|;&>])/.test(a) && (k === args.length - 1 || /[|;&>]/.test(a)))) return 'It prints every variable of a container, secrets included.';
  }
  if (/^mkfs/.test(cmd) || cmd === 'wipefs' || cmd === 'blkdiscard' || (cmd === 'dd' && args.some((a) => /^of=\/dev\//.test(a)))) return 'It overwrites a disk.';
  if (POWER.has(cmd) || (cmd === 'systemctl' && plain.some((a) => POWER.has(a)))) return 'It powers the computer down.';
  if (cmd === 'systemctl' && /^(stop|restart|try-restart|disable|mask|kill)$/.test(plain[0] ?? '') && plain.slice(1).some((a) => DAEMONS.test(a))) return 'It stops or restarts a daemon the whole stack stands on.';
  if (cmd === 'service' && DAEMONS.test(plain[0] ?? '') && /^(stop|restart)$/.test(plain[1] ?? '')) return 'It stops or restarts a daemon the whole stack stands on.';
  if (cmd === 'tailscale' && /^(serve|funnel|up|down|logout|set)$/.test(plain[0] ?? '') && !args.some((a) => /^(status|--help|-h|help)$/.test(a))) return 'It changes what Tailscale serves, publishes or connects.';
  if (!NAME_ONLY.has(cmd)) {
    for (const a of args) {
      const p = abs(a);
      if (secret(p)) return 'It reads or writes a secret file.';
      if ((RECURSIVE.has(cmd) || (['grep', 'cp'].includes(cmd) && args.some((o) => /^-[a-zA-Z]*[rR]/.test(o) || o === '--recursive'))) && !a.startsWith('-') && SECRET_DIRS.some((d) => under(d, p) && d !== p)) return 'It walks a folder that holds secret files.';
    }
  }
  return null;
}

function judgeScript(src, state) {
  for (const words of split(src)) {
    const why = judgeCommand(words, state);
    if (why) return why;
    for (const r of words.redirs) if (secret(path.posix.resolve(state.cwd, fold(expand(r, state))))) return 'It reads or writes a secret file.';
  }
  return null;
}

function judge(input) {
  const t = input.tool_input ?? {}; const cwd = fold(input.cwd || process.cwd());
  if (input.tool_name === 'Bash') return judgeScript(String(t.command ?? ''), { cwd, wsl: WSL, vars: { HOME } });
  const file = t.file_path ?? t.path ?? t.notebook_path;
  if (!file || input.tool_name === 'Glob' || input.tool_name === 'LS') return null;
  const p = path.posix.resolve(cwd, fold(String(file)).replace(/^~(?=\/|$)/, HOME));
  if (secret(p)) return 'It reads or writes a secret file.';
  if (input.tool_name === 'Grep' && SECRET_DIRS.some((d) => under(d, p))) return 'It searches a folder that holds secret files.';
  return null;
}

const ask = (why) => process.stdout.write(JSON.stringify({ hookSpecificOutput: { hookEventName: 'PreToolUse', permissionDecision: 'ask', permissionDecisionReason: `lifekit-guard: ${why}` } }));
let raw = '';
process.stdin.on('data', (d) => { raw += d; }).on('end', () => {
  // A call the hook cannot read is held, never waved through.
  try { const why = judge(JSON.parse(raw)); if (why) ask(why); } catch (e) { ask(`the hook could not read this call (${e.message}).`); }
});
