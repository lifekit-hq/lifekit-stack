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

// Option tables, from each tool's own getopt table (sudo 1.9, GNU coreutils and findutils,
// util-linux, docker, the interpreters' usage). `withArg`: short options that take an argument,
// from the rest of the word or the next word. `attached`: ones that take only the rest of the word.
// `long`: long options and the short one each stands for, '' for none, or '=' for one that takes an
// argument and has no short form; an unlisted long option reads as a flag. A long option must be
// spelled out: getopt_long's abbreviations are not read.
const WRAPPERS = {
  sudo: { withArg: 'aCcDghpRrTtUu', long: {
    askpass: 'A', 'auth-type': 'a', background: 'b', bell: 'B', 'close-from': 'C', 'login-class': 'c', chdir: 'D',
    'preserve-env': 'E', edit: 'e', group: 'g', 'set-home': 'H', help: '', host: 'h', login: 'i', 'remove-timestamp': 'K',
    'reset-timestamp': 'k', list: 'l', 'no-update': 'N', 'non-interactive': 'n', 'preserve-groups': 'P', prompt: 'p',
    chroot: 'R', role: 'r', stdin: 'S', shell: 's', type: 't', 'other-user': 'U', 'command-timeout': 'T', user: 'u',
    version: 'V', validate: 'v',
  } },
  timeout: { withArg: 'ks', long: { 'kill-after': 'k', signal: 's' } },
  xargs: { withArg: 'adEILnPs', long: { 'arg-file': 'a', delimiter: 'd', 'max-args': 'n', 'max-procs': 'P', 'max-chars': 's', 'process-slot-var': '=' } },
  nice: { withArg: 'n', long: { adjustment: 'n' } },
  ionice: { withArg: 'cnpPu', long: { class: 'c', classdata: 'n', pid: 'p', pgid: 'P', uid: 'u' } },
  env: { withArg: 'CPSu', long: { chdir: 'C', 'split-string': 'S', unset: 'u' } },
  stdbuf: { withArg: 'eio', long: { error: 'e', input: 'i', output: 'o' } },
};
const NO_OPTIONS = { withArg: '', long: {} };
const DOCKER_EXEC = { withArg: 'euw', long: { env: 'e', 'env-file': '=', user: 'u', workdir: 'w', index: '=', 'detach-keys': '=' } };
const TRANSPARENT = new Set(['sudo', 'env', 'timeout', 'nice', 'ionice', 'nohup', 'time', 'command', 'exec', 'builtin',
  'stdbuf', 'setsid', 'xargs', 'doas', 'chronic', 'then', 'do', 'else', 'elif', 'if', 'while', 'until', '{', '!']);
const SHELLS = new Set(['bash', 'sh', 'zsh', 'dash', 'ksh', 'ash']);
// `script`: the options whose argument is program text. Perl's -l and -0 take at most digits, so
// they stay flags and `-le` still reads -e; -i takes only attached text, so `-pi -e` does too.
// `ends`: the first script ends the options, so every word after it is the script's argument.
const INTERPRETERS = {
  python: { script: 'c', withArg: 'cmQWX', long: {}, ends: true },
  node: {
    script: 'ep', withArg: 'eprC',
    long: { eval: 'e', print: 'p', require: 'r', conditions: 'C', import: '=', loader: '=', 'experimental-loader': '=', 'input-type': '=' },
  },
  perl: { script: 'eE', withArg: 'eEIMm', attached: 'CdDFiVx', long: {} },
  ruby: { script: 'e', withArg: 'eCEIr', attached: 'FiKTWx', long: {} },
  php: { script: 'r', withArg: 'rcdFfStz', long: {} },
};
// Calls whose arguments are a command a process runs: Python's subprocess, os.system, os.exec*,
// os.spawn*, pty.spawn and asyncio's create_subprocess_*; Node's child_process; Perl's and Ruby's
// system, exec, spawn and pipe open; Ruby's Open3; PHP's exec family.
const LAUNCHERS = new Set([
  'run', 'call', 'check_call', 'check_output', 'Popen', 'getoutput', 'getstatusoutput', 'system', 'popen',
  'execl', 'execle', 'execlp', 'execlpe', 'execv', 'execve', 'execvp', 'execvpe', 'spawnl', 'spawnle', 'spawnlp',
  'spawnlpe', 'spawnv', 'spawnve', 'spawnvp', 'spawnvpe', 'posix_spawn', 'posix_spawnp', 'create_subprocess_exec',
  'create_subprocess_shell', 'exec', 'execSync', 'execFile', 'execFileSync', 'spawn', 'spawnSync', 'fork', 'readpipe',
  'open', 'capture2', 'capture2e', 'capture3', 'popen2', 'popen2e', 'popen3', 'pipeline', 'pipeline_r', 'pipeline_w',
  'pipeline_rw', 'pipeline_start', 'passthru', 'shell_exec', 'proc_open', 'pcntl_exec',
]);
// Calls that only answer whether text holds their argument, per interpreter: a bool or a count. One
// that answers a match or a position (re.search, find, indexOf, match, strpos, preg_match, Perl's
// index and =~) is not, since a script can cut the command it found out of the line and run it.
// `methods` need a receiver (l.startswith), `functions` stand alone (str_contains); none takes a function.
const TEST_CALLS = {
  python: { methods: ['startswith', 'endswith', 'count'], functions: [] },
  node: { methods: ['includes', 'startsWith', 'endsWith', 'has'], functions: [] },
  ruby: { methods: ['include?', 'start_with?', 'end_with?', 'match?', 'member?', 'key?', 'count'], functions: [] },
  perl: { methods: [], functions: [] },
  php: { methods: [], functions: ['str_contains', 'str_starts_with', 'str_ends_with', 'in_array', 'substr_count'] },
};
// What makes an interpreter call read-only: it starts no process, evaluates no code, writes no file
// and loads only modules that do neither, so its text can go only to its output. Only there is a
// literal the script compares against left unread, since a script that can launch can run the line
// it narrowed down (c == "sudo reboot" and os.system(c)). Per interpreter: `options` and `long`, the
// options it may use (the others load code from elsewhere, as python -m and -W, node -r and perl -I
// do, edit files in place, as perl -i does, or read settings, as php -c does); `moduleOption`, the
// letters that load a module (perl -M, ruby -r), held to `modules`; `quiet`, writes to the standard
// streams, removed before `runs` is read; `runs`, text that starts a process, evaluates code, reaches
// a name or module chosen at run time, writes a file or reaches a database or the network, read over
// the whole script with its literals and comments, so a launcher's name kept in a string
// (getattr(os, "system")) counts; `opens`, whether each open() reads; `imports`, the modules the
// script loads, held to `modules`, null for one named at run time; `files`, whether the operands are
// files the interpreter opens (perl -n, ruby -n), which must be plain names (Perl runs one ending in |).
const READ_ONLY = {
  python: {
    options: 'cuBEIsSPqbOR', opens: pythonOpens, imports: pythonImports,
    modules: new Set(['sys', 're', 'json', 'collections', 'itertools', 'functools', 'math', 'statistics', 'datetime', 'time', 'string',
      'textwrap', 'csv', 'pathlib', 'os', 'glob', 'fnmatch', 'hashlib', 'base64', 'binascii', 'heapq', 'bisect', 'typing', 'dataclasses', 'enum',
      'decimal', 'fractions', 'random', 'unicodedata', 'difflib', 'pprint', 'argparse', 'zlib', 'html', 'copy', 'struct', 'calendar', 'zoneinfo',
      'shlex', 'tomllib']),
    quiet: /sys\s*\.\s*std(?:out|err)\s*\.\s*write(?![\w$])|file\s*=\s*sys\s*\.\s*std(?:out|err)(?![\w$])/g,
    runs: new RegExp([
      String.raw`(?<![\w$])(?:subprocess|system|popen\w*|spawn\w*|posix_spawn\w*|exec\w*|fork\w*|startfile|getoutput|getstatusoutput|check_call|check_output`,
      String.raw`call|run|Popen|create_subprocess_\w+|eval|compile|getattr|setattr|delattr|globals|locals|vars|breakpoint|help|methodcaller|attrgetter|Formatter`,
      String.raw`get_field|pty|ctypes|importlib|pickle|marshal|shelve|yaml|multiprocessing|pexpect|shutil|dump|fdopen|pwrite\w*|FileType|stream|chdir|write\w*)(?![\w$])`,
      String.raw`(?<![\w$])__\w+__|sys\s*\.\s*path|(?<![\w$])file\s*=(?!=)`,
    ].join('|')),
  },
  node: {
    options: 'ep', long: ['eval', 'print', 'input-type'],
    modules: new Set(['fs', 'path', 'readline', 'util', 'os', 'zlib', 'crypto', 'url', 'querystring', 'string_decoder', 'events', 'assert', 'buffer']),
    quiet: /process\s*\.\s*std(?:out|err)\s*\.\s*write(?![\w$])/g,
    runs: /child_process|exec|spawn|fork|eval|Function|constructor|prototype|__proto__|\bvm\b|[Ww]orker|binding|dlopen|mainModule|import|inspector|\brepl\b|append|[Ww]rite|Reflect|Proxy|global|module|process\s*\[|this\s*\[|cluster|wasi|chdir|fetch|WebSocket/,
    imports: (text) => [...text.matchAll(/(?<![\w$])require(?![\w$])(?:\s*\(\s*(["'])(?:node:)?([\w/]+)\1\s*\))?/g)].map((m) => m[2] ?? null),
  },
  perl: {
    options: 'eEnplaF0123456789wWtTCsMm', moduleOption: 'Mm', files: true,
    modules: new Set(['strict', 'warnings', 'utf8', 'feature', 'constant', 'JSON::PP', 'List::Util', 'Scalar::Util', 'Data::Dumper', 'Time::Local',
      'Time::Piece', 'File::Basename', 'Getopt::Long', 'Text::Wrap', 'Encode']),
    // s///e evaluates its replacement. Any bracketed s{...}{...} counts, flags unread: brackets nest,
    // and reading them with a pattern backtracks without bound on a long line.
    runs: new RegExp([
      String.raw`(?<![\w$@%&])(?:system|exec|qx|readpipe|open|sysopen|pipe|fork|eval|syscall|syswrite|truncate|dbmopen|tie|lib|socket|connect|send)(?![\w$])`,
      String.raw`ARGV|[@%$]INC(?![\w$])|(?<![\w$@%&])do(?![\w$])(?!\s*\{)|\x60|(?<!&)&(?!&)\s*[{$]|\*\{`,
      String.raw`(?<![\w$@%&])s\s*([^\w\s{(<\[])(?:\\.|(?!\1)[^\\\n])*\1(?:\\.|(?!\1)[^\\\n])*\1[a-z]*e|(?<![\w$@%&])s\s*[{(<\[]`,
    ].join('|')),
    imports: (text) => [...text.matchAll(/(?<![\w$@%&])(?:use|no|require)\s+([^\s;()]+)/g)].map((m) => (/^v?\d/.test(m[1]) ? 'strict' : m[1])),
  },
  ruby: {
    options: 'enplaF0123456789wWvEUsr', moduleOption: 'r', files: true,
    modules: new Set(['json', 'set', 'time', 'date', 'csv', 'pp', 'digest', 'base64', 'stringio', 'optparse', 'uri', 'strscan', 'English', 'zlib']),
    quiet: /(?:\$std(?:out|err)|STD(?:OUT|ERR))\s*\.\s*write(?![\w$])/g,
    runs: new RegExp([
      String.raw`(?<![\w$@])(?:system|exec|spawn|fork|open|sysopen|popen\w*|reopen|Open3|PTY|IO|Kernel|Process|ObjectSpace|Signal|eval|\w*_eval|\w*_exec|send`,
      String.raw`public_send|__send__|method|methods|define_method|instance_method|binding|require_relative|load|autoload|syscall|const_get|trap|at_exit`,
      String.raw`syswrite|binwrite|write\w*)(?![\w$?!])|File\s*(?:\.|::)\s*new|\x60|%x|\$LOAD_PATH|\$LOADED_FEATURES|\$:|\$"`,
      String.raw`(?:ARGV|\$\*)\s*(?:<<|=(?!=)|\[[^\]]*\]\s*=(?!=)|\.\s*(?:push|unshift|replace|concat|insert|prepend|append|clear|fill|map!|collect!))`,
    ].join('|')),
    imports: (text) => [...text.matchAll(/(?<![\w$@])require(?![\w$])(?:\s*(?:\(\s*)?(["'])([\w/]+)\1)?/g)].map((m) => m[2] ?? null),
  },
  php: {
    options: 'rnq', quiet: /f(?:write|puts|printf)\s*\(\s*STD(?:OUT|ERR)(?![\w$])/g,
    runs: new RegExp([
      String.raw`(?<![\w$])(?:exec|shell_exec|system|passthru|proc_\w+|popen|pcntl_\w+|posix_\w+|mail|mb_send_mail|eval|assert|create_function|call_user_func\w*`,
      String.raw`forward_static_call\w*|include\w*|require\w*|file_put_contents|fwrite|fputs|fputcsv|fprintf|fopen|tempnam|tmpfile|putenv|ini_set|ini_alter`,
      String.raw`set_include_path|dl|imap_open|error_log|Reflection\w*|Closure|FFI|SplFileObject|SplTempFileObject|ZipArchive|Phar\w*|copy|rename|symlink|link`,
      String.raw`touch|chmod|register_\w+|set_\w+_handler|ob_start|extract|parse_str|unserialize|chdir|expect|PDO|mysqli\w*|SQLite3|pg_\w+|curl_\w+|fsockopen`,
      String.raw`stream_socket_\w+|socket_\w+)(?![\w$])|\x60|\$\s*\{|\$\$|\$\w+\s*\(|[)\]]\s*\(|->\s*\$|::\s*\$|new\s+\$|(?<![\w$])\w+:\/\/(?!std(?:in|out|err)(?![\w$]))`,
    ].join('|')),
  },
};
// Commands that may share a command line with a read-only call: none runs what it reads or writes a
// file (sort -o and uniq's second operand are refused below). Read as typed, so never after a wrapper.
const PRINT_ONLY = new Set(['cd', 'pushd', 'popd', 'echo', 'printf', 'true', 'false', ':', 'head', 'tail', 'wc', 'cut', 'tr', 'nl', 'column', 'fold',
  'cat', 'grep', 'egrep', 'fgrep', 'sort', 'uniq', 'jq', 'date', 'pwd', 'ls']);
const QUIET_TARGETS = new Set(['/dev/null', '/dev/stdout', '/dev/stderr', '/dev/tty']);
// Words that never stand in a for loop's target, so an `in` after one is a membership test.
const NOT_LOOP_TARGET = new Set(['in', 'if', 'and', 'or', 'not', 'is', 'else', 'lambda', 'for', 'while', 'return', 'yield']);
const ASSIGNMENT = /^[A-Za-z_][A-Za-z0-9_]*=/;

// ---------- shell tokenizer ----------
// Splits a command line the way the shell does for the facts we judge: simple commands, their
// words, redirections, heredoc bodies and the text inside $(...) or backticks. Not a full parser.
export function parseShell(src) {
  const text = src.replace(/\r\n?/g, '\n');
  const segments = []; const pendingHeredocs = [];
  let seg = newSeg(); let cur = ''; let started = false; let glob = false; let dynamic = false; let pendingRedir = null; let i = 0;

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
    seg = newSeg();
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
  function dollar() {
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
        if (text[i] === '$') { dollar(); continue; }
        if (text[i] === '`') { const end = readBacktick(i + 1); seg.nested.push(text.slice(i + 1, end)); cur += '`..`'; dynamic = true; i = end + 1; continue; }
        cur += text[i]; i++;
      }
      i++; continue;
    }
    if (c === '$') { dollar(); continue; }
    if (c === '`') {
      const end = readBacktick(i + 1); seg.nested.push(text.slice(i + 1, end));
      cur += '`..`'; started = true; dynamic = true; i = end + 1; continue;
    }
    if (c === '#' && !started) { while (i < text.length && text[i] !== '\n') i++; continue; }
    if (c === '\n') {
      endSeg(); i++;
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
  return { home: h, cwd: norm(cwd), secrets: POLICY.secretPaths.map(expand), dataRoots: POLICY.dataRoots.map(expand), volRoot: expand(POLICY.dockerVolumeRoot), expand };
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
    if (rel === 'inside' && !(POLICY.secretPublic.some((g) => fnmatch(g, base)) && p.split('/').length > root.split('/').length)) return root;
    if (rel === 'above' && recursive) return root;
  }
  return null;
}

// Candidate paths inside one argument: `-v SRC:DST`, `--mount source=SRC`, `--opt=PATH`.
function argPaths(word, env, cwd) {
  const t = word.text.replace(/~HOME~/g, env.home);
  const parts = t.split(/[=:,]/).filter((part) => part !== t && part).map((part) => toPath({ text: part, dynamic: false }, env, cwd)).filter((p) => p?.startsWith('/'));
  return [...new Set([toPath(word, env, cwd), ...parts].filter(Boolean))];
}

// ---------- the judge ----------
const base = (s) => s.replace(/^.*[\\/]/, '').replace(/\.exe$/i, '');
const flagsOf = (args) => args.filter((a) => a.text.startsWith('-')).map((a) => a.text);
const hasShort = (args, letters) => flagsOf(args).some((f) => !f.startsWith('--') && [...letters].some((l) => f.includes(l)));
const hasLong = (args, ...names) => flagsOf(args).some((f) => names.some((n) => f === n || f.startsWith(`${n}=`)));

// Which Docker daemon a DOCKER_HOST or -H value names: the local one, another unix socket
// (a throwaway daemon), or a remote ssh:// or tcp:// one, which is production-like.
function daemonOf(value) {
  const m = value && /^unix:\/\/(\/.*)$/.exec(value);
  return !value ? 'local' : !m ? 'remote' : POLICY.dockerSockets.includes(path.posix.normalize(m[1])) ? 'local' : 'isolated';
}

// One option word read like getopt, against an option table above. A long option reads as the
// short one it stands for. In a cluster such as -nu or -Eu the first letter that takes an argument
// ends the cluster: the rest of the word is its argument (-uroot), and only a `withArg` letter at
// the end of the word takes the next word. Returns the letters read, the argument of the letter
// that ended the cluster, and how many words the option used.
function readOption(texts, k, spec) {
  const word = texts[k];
  if (word.startsWith('--')) {
    const [name, ...value] = word.slice(2).split('=');
    const short = Object.hasOwn(spec.long, name) ? spec.long[name] : '';
    const letters = short && short !== '=' ? [short] : [];
    if (short !== '=' && !(short && spec.withArg.includes(short))) return { letters, used: 1 };
    return value.length ? { letters, arg: value.join('='), used: 1 } : { letters, arg: texts[k + 1], used: 2 };
  }
  const letters = [...word.slice(1)];
  const at = letters.findIndex((l) => spec.withArg.includes(l) || spec.attached?.includes(l));
  if (at < 0) return { letters, used: 1 };
  const rest = word.slice(at + 2);
  if (rest || !spec.withArg.includes(letters[at])) return { letters: letters.slice(0, at + 1), arg: rest, used: 1 };
  return { letters: letters.slice(0, at + 1), arg: texts[k + 1], used: 2 };
}

const assign = (assignments, text) => { const [k, ...v] = text.split('='); assignments[k] = v.join('='); };

// Where the command a wrapper runs starts, after the wrapper's own options (and env's NAME=value
// words, and timeout's duration). sudo -i and -s run a shell in place of a command; -l, -v and -V
// run none; -e is sudoedit, so the words after its options are files it opens, not a command.
function wrapperEnd(name, w, assignments) {
  const spec = WRAPPERS[name] ?? NO_OPTIONS; const texts = w.map((x) => x.text);
  let k = 1; let edit = false;
  while (k < texts.length) {
    if (name === 'env' && ASSIGNMENT.test(texts[k])) { assign(assignments, texts[k]); k++; continue; }
    if (texts[k] === '--') { k++; break; }
    if (!texts[k].startsWith('-')) break;
    const { letters, used } = readOption(texts, k, spec);
    if (name === 'sudo' && letters.some((l) => l === 'i' || l === 's')) return { at: k, shell: true };
    if (name === 'sudo' && letters.some((l) => 'lvV'.includes(l))) return { at: texts.length };
    if (name === 'sudo' && letters.includes('e')) edit = true;
    k += used;
  }
  return { at: name === 'timeout' ? k + 1 : k, edit };
}

function stripWrappers(words, assignments) {
  let w = words.slice();
  for (;;) {
    while (w.length && ASSIGNMENT.test(w[0].text)) { assign(assignments, w[0].text); w = w.slice(1); }
    if (!w.length) break;
    const name = base(w[0].text);
    if (w[0].text.startsWith('$')) { w = w.slice(1); continue; }
    if (!TRANSPARENT.has(name)) break;
    if (name === 'time' || name === 'command' || name === 'exec' || name === 'builtin' || ['then', 'do', 'else', 'elif', 'if', 'while', 'until', '{', '!'].includes(name)) { w = w.slice(1); continue; }
    const { at, shell, edit } = wrapperEnd(name, w, assignments);
    if (shell) return { words: [{ text: 'sudo-shell' }], assignments };
    if (edit) return { words: [{ text: 'sudoedit' }, ...w.slice(at)], assignments };
    w = w.slice(at);
  }
  return { words: w, assignments };
}

// A shell's option letters and where its operands start, as bash, dash and busybox sh read them: words
// starting with - or + hold options up to a `-` or `--`, so -c's script is the first operand (bash -c -e
// 'x', bash +c 'x'). Each o in a cluster, and bash's O, takes the next word (bash -co pipefail 'x'); zsh and
// ksh read it as getopt does. Callers pass the words after the shell's name, so docker's -c is never read.
function shellOptions(name, texts) {
  let k = 0; let letters = '';
  while (/^[-+]/.test(texts[k]) && texts[k] !== '-' && texts[k] !== '--') {
    const t = texts[k++];
    if (t.startsWith('--')) { if (t === '--rcfile' || t === '--init-file') k++; continue; }
    for (let i = 1; i < t.length; i++) {
      letters += t[i];
      if (t[i] === 'o' || (t[i] === 'O' && name === 'bash')) { if ((name === 'zsh' || name === 'ksh') && i + 1 < t.length) break; k++; }
    }
  }
  return { letters, at: texts[k] === '-' || texts[k] === '--' ? k + 1 : k };
}
const shQuote = (t) => `'${t.replace(/'/g, "'\\''")}'`;

// A shell script with the words handed to it put in place of its positional parameters ($0 to $9,
// ${N}, $@, $*), so a command they make is read as if typed: escaped inside double quotes, and outside
// them split at blanks, as the shell splits an unquoted expansion, each field single-quoted. An operator
// such as ${1:-x} or ${@:2} reads as the whole value, the side that asks, and a script that shifts or
// slices them is read once per shift, up to ARG_STARTS. Quotes inside $(...) are not tracked. Empty
// when the script names no parameter.
function withParams(script, params) {
  const dq = (t) => t.replace(/[\\"$`]/g, '\\$&');
  const shifts = !params.length ? -1 : /(?<![\w$])shift(?![\w$])|\$\{[@*]:/.test(script) ? Math.min(params.length - 1, ARG_STARTS) : 0;
  const out = [];
  for (let s = 0; s <= shifts; s++) {
    const p = [params[0], ...params.slice(s + 1)].map((w) => w.text);
    let text = ''; let quoted = false; let hit = false;
    for (let i = 0; i < script.length; i++) {
      const c = script[i]; const m = c === '$' && /^\$(?:([0-9@*])|\{([0-9]+|[@*])[^}]*\})/.exec(script.slice(i, i + 200));
      if (c === "'" && !quoted) { const e = script.indexOf("'", i + 1); const end = e < 0 ? script.length : e; text += script.slice(i, end + 1); i = end; continue; }
      if (c === '\\') { text += script.slice(i, i + 2); i++; continue; }
      if (!m) { text += c; if (c === '"') quoted = !quoted; continue; }
      const name = m[1] ?? m[2]; const values = name === '@' || name === '*' ? p.slice(1) : [p[Number(name)] ?? ''];
      text += quoted ? (name === '@' ? values.map(dq).join('" "') : dq(values.join(' '))) : values.flatMap((x) => x.split(/[ \t\n]+/).filter(Boolean)).map(shQuote).join(' ');
      hit = true; i += m[0].length - 1;
    }
    if (hit) out.push(text);
  }
  return out;
}

// The words an inline script gets as its arguments, which it can run (os.system(sys.argv[1]),
// subprocess.run(sys.argv[2:]), system @ARGV, " ".join(sys.argv[1:])): each word as a command line,
// as is the value of an option word (--cmd=...), and the words from each of the first ARG_STARTS to
// the end as one command, quoted as typed and joined as they are. Reading from every word costs time
// by the square of their number: 1,000 words took 32 seconds.
const ARG_STARTS = 8;
function judgeArgs(words, ctx, v) {
  words.forEach(({ text }, k) => {
    const rest = words.slice(k); const lines = [text, /^-[^=]*=/.test(text) && text.replace(/^-[^=]*=/, '')];
    if (k < ARG_STARTS) lines.push(rest.map((w) => (w.dynamic ? w.text : shQuote(w.text))).join(' '), rest.map((w) => w.text).join(' '));
    for (const line of lines) if (line) judgeText(line, ctx, v);
  });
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
    // -c's script gets the operands after it as $0, $1, ...; -s reads its script from stdin and gets the
    // operands as $1, ...; with neither, the first operand is a script file, which the hook cannot read.
    const { letters, at } = shellOptions(cmd, texts); const c = letters.includes('c'); const stdin = !c && letters.includes('s');
    const script = c ? texts[at] : seg.heredoc ?? seg.herestring;
    const params = c ? args.slice(at + 1) : stdin ? [words[0], ...args.slice(at)] : [];
    if (script != null) for (const s of [script, ...withParams(script, params)]) judgeText(s, ctx, v);
    if (!c && !stdin) judgePaths(cmd, args, texts, env, cwd, v);
    return;
  }
  if (cmd === 'eval') { judgeText(texts.join(' '), ctx, v); return; }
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
    for (const script of scripts) judgeScript(script, ctx, v, key, readOnly);
    // An inline script's arguments follow its text, or the `-` that reads it from stdin. A read-only
    // call can only print them. Every word but the script's text is read for paths, as any command's.
    const dash = fromStdin ? texts.indexOf('-') : -1;
    if (!readOnly) judgeArgs(end ? args.slice(end) : dash >= 0 ? args.slice(dash + 1) : [], ctx, v);
    const rest = args.filter((_, k) => !at.has(k));
    judgePaths(cmd, rest, rest.map((a) => a.text), env, cwd, v);
    return;
  }
  if (cmd === 'docker' || cmd === 'podman' || cmd === 'docker-compose') judgeDocker(cmd, args, env, cwd, v, { daemon, hostRules: ctx.hostRules });

  judgeHost(cmd, args, texts, v, ctx.hostRules);
  // Production data lives on the VPS, not on a PC.
  if (ctx.hostRules) judgeData(cmd, args, texts, env, cwd, v);
  judgePaths(cmd, args, texts, env, cwd, v);
}

function judgeHost(cmd, args, texts, v, hostRules) {
  const plain = texts.filter((t) => !t.startsWith('-'));
  if (cmd === 'sops') {
    const decode = texts.some((t) => ['-d', '--decrypt', 'decrypt', 'exec-env', 'exec-file', '--extract'].includes(t) || /^-[a-z]*d[a-z]*$/.test(t));
    const files = plain.filter((t) => /(^|\/)secrets\/|\.sops(\.|$)|lifekit(-gateway)?\.env/.test(t));
    if (decode && files.length) v.add(`sops decodes ${files[0]}`);
    return;
  }
  if (!hostRules) return;
  if (cmd === 'systemctl') {
    if (texts.includes('--user')) return;
    const verb = plain[0];
    if (POLICY.restartVerbs.includes(verb)) v.add(`systemctl ${verb} ${plain.slice(1).join(' ')}`.trim() + ' changes a host unit');
    else if (POLICY.powerVerbs.includes(verb)) v.add(`systemctl ${verb} takes the host down`);
  } else if (cmd === 'service' && plain.length >= 2 && POLICY.restartVerbs.includes(plain[1])) v.add(`service ${plain[0]} ${plain[1]} changes a host service`);
  else if (['reboot', 'shutdown', 'poweroff', 'halt'].includes(cmd) && !texts.includes('-c') && !texts.includes('--help')) v.add(`${cmd} takes the host down`);
  else if (/^mkfs(\.|$)/.test(cmd)) v.add(`${cmd} formats a device`);
  else if (cmd === 'dd' && texts.some((t) => /^of=\/dev\//.test(t))) v.add('dd writes to a device');
  else if (cmd === 'tailscale' && ['serve', 'funnel', 'down', 'logout', 'up', 'set'].includes(plain[0]) && !plain.includes('status')) v.add(`tailscale ${plain[0]} changes the host's tailnet access`);
}

// The program texts an interpreter's options hand it. A script option's text is the rest of its
// word or the next word; when the rest is not empty the next word is read as well, because node
// takes `-pe` as two options where perl and python take `-e'...'` as attached text. Also returns
// which words hold script text (`at`) and where the script's arguments start (`end`): after attached
// text the next word may be either, unless the text is only option letters, as node's -pe is.
function interpreterScripts(texts, lang) {
  const scripts = []; const at = new Set(); let end = 0;
  for (let k = 0; k < texts.length; k++) {
    if (!texts[k].startsWith('-') || texts[k] === '-') continue;
    const { letters, arg, used } = readOption(texts, k, lang);
    const last = letters.at(-1);
    if (last && lang.script.includes(last)) {
      const first = !(lang.ends && end);
      if (arg) { scripts.push(arg); at.add(k + used - 1); if (first) end = k + used; }
      if (used === 1 && texts[k + 1] != null) {
        scripts.push(texts[k + 1]);
        if ([...arg].every((l) => lang.script.includes(l))) { at.add(k + 1); if (first) end = k + 2; }
        continue;
      }
    }
    k += used - 1;
  }
  return { scripts, at, end };
}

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

function judgeDocker(cmd, args, env, cwd, v, { daemon, hostRules }) {
  const texts = args.map((a) => a.text);
  const scratch = (n) => POLICY.scratchContainers.some((g) => fnmatch(g, n));
  // Global options before the subcommand.
  let k = 0; let project = null; let flagDaemon = null;
  const globalWithArg = new Set(['-H', '--host', '-c', '--context', '--config', '-l', '--log-level', '-p', '--project-name', '-f', '--file', '--profile', '--env-file', '--project-directory']);
  const sub = []; const subAt = [];
  while (k < texts.length) {
    const t = texts[k];
    if (t.startsWith('-')) {
      if (t === '-H' || t === '--host') flagDaemon = daemonOf(texts[k + 1]); else if (t.startsWith('--host=')) flagDaemon = daemonOf(t.slice(7));
      else if (t === '-c' || t === '--context' || t.startsWith('--context=')) flagDaemon = 'remote';
      if (t === '-p' || t === '--project-name') project = texts[k + 1]; else if (t.startsWith('--project-name=')) project = t.split('=')[1];
      k += globalWithArg.has(t) ? 2 : 1; continue;
    }
    sub.push(t); subAt.push(k); k++;
  }
  const isCompose = cmd === 'docker-compose' || sub[0] === 'compose';
  const verbs = cmd === 'docker-compose' ? sub : (sub[0] === 'compose' ? sub.slice(1) : sub);
  const rest = (from) => args.filter((a) => !a.text.startsWith('-')).map((a) => a.text).slice(from);

  const where = flagDaemon ?? daemon;
  if (where === 'isolated') return;
  const prod = where === 'remote' || hostRules;
  const vi = cmd !== 'docker-compose' && (sub[0] === 'compose' || sub[0] === 'container') ? 1 : 0;
  const verb0 = sub[vi];
  if (verb0 === 'exec' && dumpsEnv(execCommand(args.slice(subAt[vi] + 1)))) v.add('docker exec prints the container\'s environment, which holds its secrets');
  if (['run', 'create'].includes(verb0)) {
    // Handing a secret path (or a directory holding one) to a container is a read of it.
    for (const a of args) for (const p of argPaths(a, env, cwd)) { const hit = secretHit(p, env, { recursive: true }); if (hit) v.add(`mounts ${p}, which holds secret path ${hit}, into a container`); }
  }
  if (!prod) return;
  if (isCompose) {
    if (['up', 'down', 'stop', 'restart', 'rm', 'kill'].includes(verbs[0]) && !(project && scratch(project))) v.add(`docker compose ${verbs[0]} changes the containers of a compose project${project ? ` (${project})` : ''}`);
    if (verbs[0] === 'down' && texts.some((t) => t === '-v' || t === '--volumes') && !(project && scratch(project))) v.add('docker compose down -v deletes the project\'s volumes');
    return;
  }
  if (verbs[0] === 'volume' && ['rm', 'remove', 'prune'].includes(verbs[1])) {
    const names = rest(2); const dynamic = args.some((a) => a.dynamic);
    if (verbs[1] === 'prune' || dynamic || !names.length || names.some((n) => !POLICY.cacheVolumes.some((g) => fnmatch(g, n)))) v.add(`docker volume ${verbs[1]} ${names.join(' ')}`.trim() + ' deletes a volume outside the cache volumes');
    return;
  }
  if (verbs[0] === 'system' && verbs[1] === 'prune' && texts.some((t) => t === '--volumes')) { v.add('docker system prune --volumes deletes unused volumes'); return; }
  const cverb = verbs[0] === 'container' ? verbs[1] : verbs[0];
  if (['stop', 'restart', 'rm', 'kill'].includes(cverb)) {
    const names = rest(verbs[0] === 'container' ? 2 : 1); const dynamic = args.some((a) => a.dynamic);
    if (dynamic || !names.length || names.some((n) => !scratch(n))) v.add(`docker ${cverb} ${names.join(' ')}`.trim() + ' stops or removes a container');
  }
}

// The production data root a path is under or above, unless it is a cache volume.
function underData(p, env) {
  const depth = env.volRoot.split('/').filter(Boolean).length; const segs = p.split('/').filter(Boolean);
  if (relate(p, env.volRoot) === 'inside' && segs.length > depth && POLICY.cacheVolumes.some((g) => fnmatch(g, segs[depth]))) return null;
  for (const r of [...env.dataRoots, env.volRoot]) if (relate(p, r)) return r;
  return null;
}

const recursiveFlag = (args) => hasShort(args, 'rRa') || hasLong(args, '--recursive', '--archive', '--dereference-recursive');

// Production data: rm -r, mv, truncation.
function judgeData(cmd, args, texts, env, cwd, v) {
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
function judgePaths(cmd, args, texts, env, cwd, v) {
  const findExec = cmd === 'find' && (texts.includes('-exec') || texts.includes('-execdir'));
  if (POLICY.nameOnly.includes(cmd) && !findExec) return;
  if (cmd === 'ssh-keygen' && (hasShort(args, 'ly'))) return;
  if (['grep', 'egrep', 'fgrep', 'rg'].includes(cmd) && (hasShort(args, 'lLcq') || hasLong(args, '--files-with-matches', '--files-without-match', '--count', '--quiet'))) return;
  const recursive = POLICY.recursiveTools.includes(cmd)
    || (['cp', 'grep', 'egrep', 'fgrep', 'scp'].includes(cmd) && recursiveFlag(args))
    || (cmd === 'find' && (texts.includes('-exec') || texts.includes('-execdir')))
    || (cmd === 'grep' && hasLong(args, '--directories=recurse'));
  const sshLike = ['ssh', 'scp', 'sftp'].includes(cmd);
  for (let i = 0; i < args.length; i++) {
    if (sshLike && texts[i - 1] === '-i') continue;
    for (const p of argPaths(args[i], env, cwd)) { const hit = secretHit(p, env, { recursive }); if (hit) v.add(`${cmd} reads secret path ${p} (${hit})`); }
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
function readLiterals(script, matches, lang) {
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

// The arguments of the call whose parenthesis opens at text[at], split at top-level commas outside
// quotes, or null when it does not close within 1,000 characters, which counts as a write: the bound
// keeps nested calls (open(open(open(...)))) from costing quadratic time.
function callArgs(text, at) {
  const args = []; let depth = 0; let from = at + 1;
  for (let i = at; i < Math.min(text.length, at + 1000); i++) {
    const c = text[i];
    if (c === '"' || c === "'") { const q = c; i++; while (i < text.length && text[i] !== q) { if (text[i] === '\\') i++; i++; } continue; }
    if (c === '(' || c === '[' || c === '{') depth++;
    else if (c === ')' || c === ']' || c === '}') { if (--depth === 0) { args.push(text.slice(from, i).trim()); return args.filter(Boolean); } }
    else if (c === ',' && depth === 1) { args.push(text.slice(from, i).trim()); from = i + 1; }
  }
  return null;
}

// Whether every open() in a Python script only reads: the builtin with a read mode ('r', 'rb', 'rt')
// or none, or a method (Path.open, io.open, os.open) whose every positional argument is a read mode.
// The method form cannot tell a mode from a path or flags, so os.open(p, os.O_WRONLY) and
// gzip.open(p) count as writes. A bare `open` handed on as a value (partial(open, mode="w")) does too.
function pythonOpens(text) {
  const readMode = (a) => /^["'][rbtU]*["']$/.test(a);
  const keyword = /^(\w+)\s*=(?!=)\s*([^]*)$/;
  const kept = ([, name, value]) => ['encoding', 'errors', 'newline', 'buffering'].includes(name) || (name === 'mode' && readMode(value));
  for (const m of text.matchAll(/(\.\s*)?(?<![\w$])open(?![\w$])(\s*\()?/g)) {
    const args = m[2] && callArgs(text, m.index + m[0].length - 1);
    if (!args || args.map((a) => keyword.exec(a)).some((k) => k && !kept(k))) return false;
    const positional = args.filter((a) => !keyword.test(a));
    if (m[1] ? !positional.every(readMode) : positional.length > 2 || (positional[1] != null && !readMode(positional[1]))) return false;
  }
  return true;
}

// The top-level module of each import in a Python script: `import a.b as c, d` and `from a.b import
// c`. A relative import (from . import x) names '' and so is never one of the read-only modules.
function pythonImports(text) {
  return [...text.matchAll(/(?<![\w$.])(?:from\s+([\w.]+)\s+)?import(?![\w$])([ \t\w,.]*)/g)]
    .flatMap((m) => (m[1] != null ? [m[1]] : m[2].split(',').map((part) => part.trim().split(/\s+/)[0]))).map((n) => n.split('.')[0]);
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
function readOnlyCall(seg, words, ctx, key, scripts, fromStdin) {
  const ro = READ_ONLY[key];
  if (ctx.depth !== 1 || words[0] !== seg.words[0] || seg.nested.length || !safeRedirects(seg)) return false;
  if (!(ctx.segments ?? []).every((s) => s === seg || printOnly(s))) return false;
  const args = words.slice(1); const texts = args.map((a) => a.text); const operands = [];
  for (let k = 0; k < texts.length; k++) {
    const t = texts[k];
    if (!t.startsWith('-') || t === '-') { operands.push(args[k]); continue; }
    if (t.startsWith('--') && !(ro.long ?? []).includes(t.slice(2).split('=')[0])) return false;
    const { letters, arg, used } = readOption(texts, k, INTERPRETERS[key]);
    if (!t.startsWith('--') && letters.some((l) => !ro.options.includes(l))) return false;
    if (ro.moduleOption?.includes(letters.at(-1)) && !ro.modules.has(String(arg).replace(/^-/, '').split('=')[0])) return false;
    k += used - 1;
  }
  if (fromStdin && operands.length && operands[0].text !== '-') return false;
  if (ro.files && !operands.every((w) => w.text === '-' || (!w.dynamic && !w.glob && /^[\w./@%+=,:~-]+$/.test(w.text)))) return false;
  return scripts.every((script) => {
    const text = ro.quiet ? script.replace(ro.quiet, ' ') : script;
    return !ro.runs.test(text) && (!ro.opens || ro.opens(text)) && (ro.imports?.(text) ?? []).every((m) => ro.modules.has(m));
  });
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
function makeEnvPath(piece, env) { return norm(piece.replace(/^~(?=\/|$)/, env.home).replace(/\$HOME|\$\{HOME\}/g, env.home)); }

export function judgeText(text, ctx, v) {
  if ((ctx.depth = (ctx.depth ?? 0) + 1) > 8) return;
  const segments = parseShell(text);
  const sub = { ...ctx, cwd: ctx.cwd, assignments: { ...ctx.assignments }, segments };
  for (const seg of segments) {
    for (const n of seg.nested) judgeText(n, sub, v);
    judgeSegment(seg, sub, v);
  }
  ctx.depth -= 1;
}

// ---------- hook entry ----------
export function evaluate(input, { home = os.homedir(), platform = process.platform } = {}) {
  const tool = input.tool_name; const ti = input.tool_input ?? {}; const cwd = input.cwd || process.cwd();
  const env = makeEnv(home, cwd); const v = new Set();
  const ctx = { env, cwd: env.cwd, assignments: {}, daemon: daemonOf(process.env.DOCKER_HOST), hostRules: platform !== 'win32', depth: 0 };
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
  try { out = answer(evaluate(input)); } catch (e) { return failOpen(e?.message ?? String(e)); }
  if (out) process.stdout.write(`${JSON.stringify(out)}\n`);
}

if (path.basename(process.argv[1] ?? '') === 'lifekit-guard.mjs') await main();
