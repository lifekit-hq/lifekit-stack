#!/usr/bin/env node
// lifekit-guard: a Claude Code PreToolUse hook that answers "ask" before a crewmate
//   - deletes production data (docker volumes, files under the data roots),
//   - changes the production host outside a deploy (stop/restart of production
//     containers and units, reboot, mkfs, dd to a device, tailscale serve, funnel, down, logout,
//     up and set, docker compose up), or
//   - reads, copies or decodes a secret file.
// Read-only commands and the crew's own throwaway work (containers it started, edits inside its own
// folders, greps and help reads) answer nothing, so the call runs. It never answers deny or exits 2:
// the captain's yes on Infinitary's consent card lets the exact call through, once.
// Design and limits: docs/runbook.md, "Guard hook (production and secret files)".
//
// One file with no dependency: Infinitary keeps a copy of only the files its command line
// names, and runs it with `node` under cmd.exe on Windows as under sh on Linux.
import os from 'node:os';
import path from 'node:path';
import { spawnSync } from 'node:child_process';
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';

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
    'getfacl', 'find', 'echo', 'printf', 'cd', 'pushd', 'fuser', 'ssh-add', 'ssh-keyscan', 'true', 'false', 'for', 'select', 'case',
    'export', 'declare', 'typeset', 'readonly', 'local', 'unset'],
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
// What makes a Python or Node script start a process, evaluate code or reach a name chosen at run time
// (see READ_ONLY.runs). `countWrites`: whether it also counts a script that writes files, which a read-only
// call may not do and an edit of the task's own files does.
function pythonRuns(countWrites) {
  return new RegExp([
    String.raw`(?<![\w$])(?:subprocess|system|popen\w*|spawn\w*|posix_spawn\w*|exec\w*|fork\w*|startfile|getoutput|getstatusoutput|check_call|check_output`,
    String.raw`call|run|Popen|create_subprocess_\w+|eval|compile|getattr|setattr|delattr|globals|locals|vars|breakpoint|help|methodcaller|attrgetter|Formatter`,
    String.raw`get_field|pty|ctypes|importlib|pickle|marshal|shelve|yaml|multiprocessing|pexpect|shutil|FileType|stream|chdir${countWrites ? String.raw`|dump|fdopen|pwrite\w*|write\w*` : ''})(?![\w$])`,
    String.raw`(?<![\w$])__\w+__|sys\s*\.\s*path|(?<![\w$])file\s*=(?!=)`,
  ].join('|'));
}
function nodeRuns(countWrites) {
  return new RegExp(String.raw`child_process|exec|spawn|fork|${countWrites ? 'eval' : String.raw`(?<![\w$])eval(?![\w$])`}|Function|constructor|prototype|__proto__|\bvm\b|[Ww]orker|binding|dlopen|mainModule|import|inspector|\brepl\b|${countWrites ? String.raw`append|[Ww]rite|` : ''}Reflect|Proxy|global|module|process\s*\[|this\s*\[|cluster|wasi|chdir|fetch|WebSocket`);
}
const READ_ONLY = {
  python: {
    options: 'cuBEIsSPqbOR', opens: pythonOpens, imports: pythonImports,
    modules: new Set(['sys', 're', 'json', 'collections', 'itertools', 'functools', 'math', 'statistics', 'datetime', 'time', 'string',
      'textwrap', 'csv', 'pathlib', 'os', 'glob', 'fnmatch', 'hashlib', 'base64', 'binascii', 'heapq', 'bisect', 'typing', 'dataclasses', 'enum',
      'decimal', 'fractions', 'random', 'unicodedata', 'difflib', 'pprint', 'argparse', 'zlib', 'html', 'copy', 'struct', 'calendar', 'zoneinfo',
      'shlex', 'tomllib']),
    quiet: /sys\s*\.\s*std(?:out|err)\s*\.\s*write(?![\w$])|file\s*=\s*sys\s*\.\s*std(?:out|err)(?![\w$])/g,
    runs: pythonRuns(true),
  },
  node: {
    options: 'ep', long: ['eval', 'print', 'input-type'],
    modules: new Set(['fs', 'path', 'readline', 'util', 'os', 'zlib', 'crypto', 'url', 'querystring', 'string_decoder', 'events', 'assert', 'buffer']),
    quiet: /process\s*\.\s*std(?:out|err)\s*\.\s*write(?![\w$])/g,
    runs: nodeRuns(true),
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
      const pipe = c === '|' && text[i + 1] !== '|';
      endSeg(); i++;
      while (text[i] === c || (c === '|' && text[i] === '&')) i++;
      if (pipe && segments.length) { segments.at(-1).pipeOut = true; seg.pipeIn = true; }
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

// Infinitary gives each task two folders under its own id: a working copy (worktrees) and a folder for
// temp files, evidence and handovers (crewmates). Both come from the hook's own cwd, never from a `cd`
// in the command, so a command cannot move itself into another task's folders.
const CREW_FOLDER = /^(.*\/\.config\/infinitary)\/(?:crewmates|worktrees)\/([0-9a-f]{8})(?=\/|$)/;
function crewAreas(cwd) {
  const m = CREW_FOLDER.exec(cwd);
  if (!m) return { own: [], ownTemp: [] };
  return { own: [`${m[1]}/crewmates/${m[2]}`, `${m[1]}/worktrees/${m[2]}`], ownTemp: [`${m[1]}/crewmates/${m[2]}/temp`] };
}
const insideAny = (p, roots) => roots.some((r) => relate(p, r) === 'inside');

export function makeEnv(home = os.homedir(), cwd = process.cwd()) {
  const h = norm(home);
  const expand = (p) => norm(p.replace(/^~(?=\/|$)/, h));
  return {
    home: h,
    cwd: norm(cwd),
    ...crewAreas(norm(cwd)),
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
  let w = words.slice(); let sudo = false;
  for (;;) {
    while (w.length && ASSIGNMENT.test(w[0].text)) { assign(assignments, w[0].text); w = w.slice(1); }
    if (!w.length) break;
    const name = base(w[0].text);
    if (w[0].text.startsWith('$')) { w = w.slice(1); continue; }
    if (!TRANSPARENT.has(name)) break;
    if (name === 'time' || name === 'command' || name === 'exec' || name === 'builtin' || ['then', 'do', 'else', 'elif', 'if', 'while', 'until', '{', '!'].includes(name)) { w = w.slice(1); continue; }
    const { at, shell, edit } = wrapperEnd(name, w, assignments);
    if (shell) return { words: [{ text: 'sudo-shell' }], assignments, sudo: true };
    if (edit) return { words: [{ text: 'sudoedit' }, ...w.slice(at)], assignments, sudo: true };
    // sudo resets the environment (PATH, HOME and the rest), so what was set before it never reaches the command.
    if (name === 'sudo') { sudo = true; for (const k of Object.keys(assignments)) delete assignments[k]; }
    w = w.slice(at);
  }
  return { words: w, assignments, sudo };
}

// Where the script a shell runs with -c stands (bash -lc, sh -ec, bash -o pipefail -c), or -1. Callers
// pass only the words after the shell's own name, so another tool's -c (docker's context flag) is never read.
function shellScriptAt(texts) {
  const ci = texts.findIndex((t) => /^-[a-z]*c[a-z]*$/.test(t));
  return ci >= 0 && ci + 1 < texts.length ? ci + 1 : -1;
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

// The shell variables a command line sets for itself (S=/x/y, export HOME=/x), so a later $S/home
// reads as the path it is. A word with an unset variable, a command substitution or a glob stays as
// typed and stays unresolved, which is how it was judged before.
function expandWord(w, vars) {
  if (!w.dynamic || /\$\(|`/.test(w.text)) return w;
  let whole = true;
  const text = w.text.replace(/\$(?:\{(\w+)\}|(\w+))/g, (all, a, b) => { const val = vars[a ?? b]; if (val == null) { whole = false; return all; } return val; });
  return { ...w, text, dynamic: !whole };
}
const SETTERS = new Set(['export', 'declare', 'typeset', 'readonly', 'local']);
const UNREADABLE_IS_REMOTE = new Set(['DOCKER_HOST', 'DOCKER_CONTEXT', 'COMPOSE_FILE']);
const SUBSTITUTION = /\$\(\.\.\.\)|`\.\.`/g;
// Whether the one `$(...)` that is this assignment's whole value is a single command that prints the id
// of a container it made. Nested commands are matched to words in order, and a segment whose
// substitutions the words do not account for one to one matches none.
function capturesCreated(seg, word) {
  const counts = seg.words.map((x) => (x.text.match(SUBSTITUTION) ?? []).length);
  if (counts.reduce((a, b) => a + b, 0) !== seg.nested.length) return false;
  const at = seg.words.indexOf(word);
  const first = counts.slice(0, at).reduce((a, b) => a + b, 0);
  const segs = parseShell(seg.nested[first]);
  return segs.length === 1 && createsContainer(segs[0].words);
}

function trackVariables(seg, ctx) {
  seg.words = seg.words.map((w) => expandWord(w, ctx.vars));
  seg.redirs = seg.redirs.map((r) => ({ ...r, target: expandWord(r.target, ctx.vars) }));
  for (const r of seg.redirs) {
    const p = ['>', '>>', '>|'].includes(r.op) && !r.target.dynamic && toPath(r.target, ctx.env, ctx.cwd);
    if (p) { ctx.written.add(p); if (r.op !== '>>' && seg.heredoc != null) ctx.heredocs.set(p, seg.heredoc); }
  }
  // A mode that sets an execute bit on a file this command line wrote.
  if (seg.words[0]?.text === 'chmod' && seg.words.length > 2 && /^(?:[0-7]*[1357][0-7]{0,2}|[ugoa]*[+=][rwXst]*x[rwXst]*)(?:,.*)?$/.test(seg.words[1].text)) {
    for (const w of seg.words.slice(2)) { const p = !w.dynamic && !w.text.startsWith('-') && toPath(w, ctx.env, ctx.cwd); if (p) ctx.executable.add(p); }
  }
  // A compound command's keyword leads the segment (`do cid=$(...)`) and sets nothing itself.
  const lead = seg.words.findIndex((w) => !/^(?:do|then|else|elif|if|while|until|\{|!)$/.test(w.text));
  const body = lead < 0 ? [] : seg.words.slice(lead);
  const first = body[0]?.text;
  const sets = SETTERS.has(first) ? body.slice(1) : body;
  if (!sets.length || !sets.every((w) => ASSIGNMENT.test(w.text) || (SETTERS.has(first) && w.text.startsWith('-')))) return;
  for (const w of sets) {
    if (!ASSIGNMENT.test(w.text)) continue;
    const [name, ...rest] = w.text.split('='); const value = rest.join('=');
    // A daemon or compose file chosen by a value the hook cannot read is another one than the local default.
    if (w.dynamic) { ctx.unreadable.add(name); if (UNREADABLE_IS_REMOTE.has(name)) ctx.vars[name] = 'unknown:'; else delete ctx.vars[name]; } else { ctx.unreadable.delete(name); ctx.vars[name] = value; }
    // A variable holds a container the task made only until it is set again to anything else.
    if (value === '$(...)' && capturesCreated(seg, w)) ctx.created.vars.add(name);
    else ctx.created.vars.delete(name);
    // HOME decides where `~` and $HOME point, and so which secret paths a command names.
    if (name === 'HOME' && value.startsWith('/') && !w.dynamic) ctx.env = { ...ctx.env, home: norm(value) };
  }
}

// Whether a bare command name runs a stand-in this command line wrote into a folder of the task, made
// executable and put first on PATH (PATH=$R/bin:$PATH systemctl ...), so the host's own program never
// runs. Behind sudo or any other wrapper it does not count: sudo looks the program up on its own PATH.
function standsIn(seg, words, assignments, ctx) {
  const name = words[0].text;
  const lead = seg.words.findIndex((w) => !ASSIGNMENT.test(w.text));
  const first = (assignments.PATH ?? ctx.vars.PATH ?? '').split(':')[0];
  if (name.includes('/') || !first.startsWith('/') || seg.words[lead] !== words[0]) return false;
  const p = norm(`${first}/${name}`);
  return ctx.written.has(p) && ctx.executable.has(p) && insideAny(p, ctx.env.own);
}

function judgeSegment(seg, ctx, v) {
  trackVariables(seg, ctx);
  const { env } = ctx;
  const { words, assignments, sudo } = stripWrappers(seg.words, { ...ctx.assignments });
  // What the shell exported before a sudo is not in the environment sudo gives its command.
  const view = sudo ? { ...ctx, vars: Object.fromEntries(Object.entries(ctx.vars).filter(([k]) => !/^(PATH|HOME|XDG_CONFIG_HOME|SOPS_\w+|COMPOSE_\w+)$/.test(k))) } : ctx;
  const named = (n) => assignments[n] ?? ctx.vars[n];
  const daemon = named('DOCKER_CONTEXT') != null ? 'remote' : named('DOCKER_HOST') != null ? daemonOf(named('DOCKER_HOST')) : ctx.daemon;
  // What a shell wrapper or `eval` runs inherits the assignments written before it.
  const inherit = { ...view, assignments: sudo ? { ...assignments } : { ...ctx.assignments, ...assignments }, daemon };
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
    // -c's script gets the words after it as $0, $1, ...; -s reads its script from stdin and gets the
    // words after it as $1, ...; with neither, the first operand is a script file, which the hook cannot read.
    const at = shellScriptAt(texts); const si = at < 0 ? texts.findIndex((t) => /^-[a-z]*s[a-z]*$/.test(t)) : -1;
    const script = at >= 0 ? texts[at] : seg.heredoc ?? seg.herestring;
    const params = at >= 0 ? args.slice(at + 1) : si >= 0 ? [words[0], ...args.slice(si + 1).filter((w, k) => k || w.text !== '--')] : [];
    if (script != null) for (const s of [script, ...withParams(script, params)]) judgeText(s, inherit, v);
    if (at < 0 && si < 0) judgePaths(cmd, args, texts, env, cwd, v);
    return;
  }
  if (cmd === 'eval') { judgeText(texts.join(' '), inherit, v); return; }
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
    if (scripts.length > 0 && !readOnly && editCall(seg, words, ctx, key, scripts)) return;
    for (const script of scripts) judgeScript(script, inherit, v, key, readOnly);
    // An inline script's arguments follow its text, or the `-` that reads it from stdin. A read-only
    // call can only print them. Every word but the script's text is read for paths, as any command's.
    const dash = fromStdin ? texts.indexOf('-') : -1;
    if (!readOnly) judgeArgs(end ? args.slice(end) : dash >= 0 ? args.slice(dash + 1) : [], inherit, v);
    const rest = args.filter((_, k) => !at.has(k));
    judgePaths(cmd, rest, rest.map((a) => a.text), env, cwd, v);
    return;
  }
  if (cmd === 'docker' || cmd === 'podman' || cmd === 'docker-compose') {
    const viaXargs = seg.words.some((w) => base(w.text) === 'xargs');
    judgeDocker(cmd, args, env, cwd, v, { daemon, hostRules: ctx.hostRules, ctx: view, seg, viaXargs, assignments });
  }

  if (standsIn(seg, words, assignments, ctx)) return;
  judgeHost(cmd, args, texts, v, ctx.hostRules, !sudo && scratchKeys(assignments, ctx));
  // Production data lives on the VPS, not on a PC.
  if (ctx.hostRules) judgeData(cmd, args, texts, env, cwd, v);
  judgePaths(cmd, args, texts, env, cwd, v);
}

// Whether every place sops looks for an age key is the task's own: the key file it was handed (if any)
// and the default folder under the config home (XDG_CONFIG_HOME, else HOME). A file such a run
// decodes was encrypted to a throwaway key, so no secret of the owner is read.
function scratchKeys(assignments, ctx) {
  const own = (text) => {
    // A value with an expansion the hook could not make names no known path.
    if (!text || /[$`]/.test(text)) return false;
    const p = toPath({ text, dynamic: false }, ctx.env, ctx.cwd);
    return Boolean(p) && insideAny(p, ctx.env.own);
  };
  const value = (name) => assignments[name] ?? ctx.vars[name];
  const keyFile = value('SOPS_AGE_KEY_FILE');
  // Any other place sops takes a key from (an inline key, a command, an SSH key), set here or in the hook's own environment.
  if (['SOPS_AGE_KEY', 'SOPS_AGE_KEY_CMD', 'SOPS_AGE_SSH_PRIVATE_KEY_FILE', 'SOPS_AGE_SSH_PRIVATE_KEY_CMD'].some((n) => value(n) != null || process.env[n] != null)
    || (keyFile != null && !own(keyFile))) return false;
  // From 3.10 sops also tries ~/.ssh/id_ed25519 under HOME, so HOME is the task's own whatever else is set.
  const xdg = value('XDG_CONFIG_HOME');
  return own(assignments.HOME ?? ctx.env.home) && (xdg == null || own(xdg));
}

function judgeHost(cmd, args, texts, v, hostRules, scratchKey) {
  const plain = texts.filter((t) => !t.startsWith('-'));
  if (cmd === 'sops') {
    if (scratchKey) return;
    const decode = texts.some((t) => ['-d', '--decrypt', 'decrypt', 'exec-env', 'exec-file', '--extract'].includes(t) || /^-[a-z]*d[a-z]*$/.test(t));
    const files = plain.filter((t) => /(^|\/)secrets\/|\.sops(\.|$)|lifekit(-gateway)?\.env/.test(t));
    if (decode && files.length) v.add(`sops decodes ${files[0]}`);
    return;
  }
  if (!hostRules || texts.includes('--help')) return;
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
    const texts = words.slice(1).map((w) => w.text); const at = shellScriptAt(texts);
    return at >= 0 && [texts[at], ...withParams(texts[at], words.slice(at + 2))].some(scriptDumpsEnv);
  }
  return false;
}

function scriptDumpsEnv(text) {
  return parseShell(text).some((seg) => dumpsEnv(seg.words) || seg.nested.some(scriptDumpsEnv));
}

const DOCKER_GLOBAL_WITH_ARG = new Set(['-H', '--host', '-c', '--context', '--config', '-l', '--log-level', '-p', '--project-name', '-f', '--file', '--profile', '--env-file', '--project-directory']);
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
      out[n] = hit ? { found: true, restart: hit[2], project: hit[3] ?? '', dir: hit[4] ?? '' } : { found: false };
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

// Whether a command prints the id of a container it makes: `create`, or a detached `run`. An attached
// run prints what the container writes, which can be any text.
function createsContainer(words) {
  const { words: w } = stripWrappers(words, {});
  if (!w.length || !['docker', 'podman'].includes(base(w[0].text))) return false;
  const texts = w.slice(1).map((x) => x.text); const sub = [];
  for (let k = 0; k < texts.length; k++) {
    if (texts[k].startsWith('-')) { if (DOCKER_GLOBAL_WITH_ARG.has(texts[k])) k++; continue; }
    sub.push(texts[k]);
  }
  const verb = sub[0] === 'container' ? sub[1] : sub[0];
  return verb === 'create' || (verb === 'run' && texts.some((t) => t === '--detach' || t === '--detach=true' || /^-[A-Za-z]*d[A-Za-z]*$/.test(t)));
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

function judgeDocker(cmd, args, env, cwd, v, { daemon, hostRules, ctx, seg, viaXargs, assignments }) {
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

function readOnlyCall(seg, words, ctx, key, scripts, fromStdin) {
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

// Whether a literal that is one word reads as a path outside the places an edit may reach: the task's
// own folders, /tmp and /dev/null. Relative names resolve against the working directory.
function leavesOwnFolders(text, ctx) {
  if (/^[a-z][a-z0-9+.-]*:\/\//i.test(text) || !/[/~]/.test(text) || /\s/.test(text)) return false;
  const p = text.startsWith('~') || text.startsWith('/') ? makeEnvPath(text, ctx.env) : norm(`${ctx.cwd}/${text}`);
  return !(insideAny(p, ctx.env.own) || relate(p, '/tmp') === 'inside' || p === '/dev/null');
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
function editCall(seg, words, ctx, key, scripts) {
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
  const sub = { ...ctx, cwd: ctx.cwd, assignments: { ...ctx.assignments }, vars: { ...ctx.vars }, segments };
  for (const seg of segments) {
    for (const n of seg.nested) judgeText(n, sub, v);
    judgeSegment(seg, sub, v);
  }
  ctx.depth -= 1;
}

// ---------- hook entry ----------

// The daemon's answers cost a process each, so `all` is asked once per call of the hook.
function memoDocker(docker) {
  let all;
  return { inspect: (names) => docker.inspect(names), ps: (args) => docker.ps(args), config: (...a) => docker.config(...a), all: () => (all === undefined ? (all = docker.all()) : all) };
}
const readText = (f) => { try { return readFileSync(f, 'utf8'); } catch { return null; } };

export function evaluate(input, { home = os.homedir(), platform = process.platform, docker = localDocker, readText: read = readText } = {}) {
  const tool = input.tool_name;
  const ti = input.tool_input ?? {};
  const cwd = input.cwd || process.cwd();
  const env = makeEnv(home, cwd);
  const v = new Set();
  const ctx = { env, cwd: env.cwd, assignments: {}, vars: {}, daemon: process.env.DOCKER_CONTEXT ? 'remote' : daemonOf(process.env.DOCKER_HOST), hostRules: platform !== 'win32', depth: 0, docker: memoDocker(docker), readText: read, written: new Set(), executable: new Set(), heredocs: new Map(),
    created: { vars: new Set() }, unreadable: new Set() };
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
