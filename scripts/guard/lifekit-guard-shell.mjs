// The guard hook's shell reading: the policy tables, the tokenizer, path facts and the readings of one
// command line's wrappers, variables and interpreter calls. It imports nothing of the hook's own.
import os from 'node:os';
import path from 'node:path';
import { spawnSync } from 'node:child_process';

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

export const DOCKER_EXEC = { withArg: 'euw', long: { env: 'e', 'env-file': '=', user: 'u', workdir: 'w', index: '=', 'detach-keys': '=' } };

const TRANSPARENT = new Set(['sudo', 'env', 'timeout', 'nice', 'ionice', 'nohup', 'time', 'command', 'exec', 'builtin',
  'stdbuf', 'setsid', 'xargs', 'doas', 'chronic', 'then', 'do', 'else', 'elif', 'if', 'while', 'until', '{', '!']);

export const SHELLS = new Set(['bash', 'sh', 'zsh', 'dash', 'ksh', 'ash']);

// `script`: the options whose argument is program text. Perl's -l and -0 take at most digits, so
// they stay flags and `-le` still reads -e; -i takes only attached text, so `-pi -e` does too.
// `ends`: the first script ends the options, so every word after it is the script's argument.
export const INTERPRETERS = {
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
export const LAUNCHERS = new Set([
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
export const TEST_CALLS = {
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
// Python also has `launches`, `code` and `freeModules`, what a launch-free call is read for (see
// launchFreeCall). Node has none: x["constr" + "uctor"] reaches Function, and through it any launcher,
// by a name built at run time.
// What makes a Python or Node script start a process, evaluate code or reach a name chosen at run time
// (see READ_ONLY.runs). `countWrites`: whether it also counts a script that writes files, which a read-only
// call may not do and an edit of the task's own files does.
const PYTHON_LAUNCHES = [
  String.raw`(?<![\w$])(?:subprocess|system|popen\w*|spawn\w*|posix_spawn\w*|exec\w*|fork\w*|startfile|getoutput|getstatusoutput|check_call|check_output`,
  String.raw`call|run|Popen|create_subprocess_\w+|eval|compile|getattr|setattr|delattr|globals|locals|vars|breakpoint\w*|help|methodcaller|attrgetter|Formatter`,
  String.raw`get_field|pty|ctypes|importlib|pickle|marshal|shelve|yaml|multiprocessing|pexpect|chdir|remote_exec|_getframe|f_builtins|f_globals|f_locals)(?![\w$])`,
  String.raw`(?<![\w$])__\w+__|sys\s*\.\s*path`,
];
export function pythonRuns(countWrites) {
  return new RegExp([
    ...PYTHON_LAUNCHES,
    String.raw`(?<![\w$])(?:shutil|FileType|stream${countWrites ? String.raw`|dump|fdopen|pwrite\w*|write\w*` : ''})(?![\w$])|(?<![\w$])file\s*=(?!=)`,
  ].join('|'));
}

export function nodeRuns(countWrites) {
  return new RegExp(String.raw`child_process|exec|spawn|fork|${countWrites ? 'eval' : String.raw`(?<![\w$])eval(?![\w$])`}|Function|constructor|prototype|__proto__|\bvm\b|[Ww]orker|binding|dlopen|mainModule|import|inspector|\brepl\b|${countWrites ? String.raw`append|[Ww]rite|` : ''}Reflect|Proxy|global|module|process\s*\[|this\s*\[|cluster|wasi|chdir|fetch|WebSocket`);
}

export const READ_ONLY = {
  python: {
    options: 'cuBEIsSPqbOR', opens: pythonOpens, imports: pythonImports,
    modules: new Set(['sys', 're', 'json', 'collections', 'itertools', 'functools', 'math', 'statistics', 'datetime', 'time', 'string',
      'textwrap', 'csv', 'pathlib', 'os', 'glob', 'fnmatch', 'hashlib', 'base64', 'binascii', 'heapq', 'bisect', 'typing', 'dataclasses', 'enum',
      'decimal', 'fractions', 'random', 'unicodedata', 'difflib', 'pprint', 'argparse', 'zlib', 'html', 'copy', 'struct', 'calendar', 'zoneinfo',
      'shlex', 'tomllib']),
    quiet: /sys\s*\.\s*std(?:out|err)\s*\.\s*write(?![\w$])|file\s*=\s*sys\s*\.\s*std(?:out|err)(?![\w$])/g,
    runs: pythonRuns(true),
    launches: new RegExp(PYTHON_LAUNCHES.join('|')),
    code: pythonCode,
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
// The modules a launch-free script may load: it may write files, but typing and functools are out, since
// get_type_hints and singledispatch evaluate a string annotation as code and Python's `code` blanks strings.
READ_ONLY.python.freeModules = new Set([...READ_ONLY.python.modules, 'shutil', 'tempfile', 'io'].filter((m) => !['typing', 'functools'].includes(m)));

// Commands that may share a command line with a read-only call: none runs what it reads or writes a
// file (sort -o and uniq's second operand are refused below). Read as typed, so never after a wrapper.
export const PRINT_ONLY = new Set(['cd', 'pushd', 'popd', 'echo', 'printf', 'true', 'false', ':', 'head', 'tail', 'wc', 'cut', 'tr', 'nl', 'column', 'fold',
  'cat', 'grep', 'egrep', 'fgrep', 'sort', 'uniq', 'jq', 'date', 'pwd', 'ls']);

export const QUIET_TARGETS = new Set(['/dev/null', '/dev/stdout', '/dev/stderr', '/dev/tty']);

// Words that never stand in a for loop's target, so an `in` after one is a membership test.
export const NOT_LOOP_TARGET = new Set(['in', 'if', 'and', 'or', 'not', 'is', 'else', 'lambda', 'for', 'while', 'return', 'yield']);

const ASSIGNMENT = /^[A-Za-z_][A-Za-z0-9_]*=/;


// ---------- shell tokenizer ----------
// Splits a command line the way the shell does for the facts we judge: simple commands, their
// words, redirections, heredoc bodies and the text inside $(...) or backticks. Not a full parser.
export function parseShell(src) {
  const text = src.replace(/\r\n?/g, '\n');
  const segments = []; const pendingHeredocs = [];
  let seg = newSeg(); let cur = ''; let started = false; let glob = false; let dynamic = false; let pendingRedir = null; let i = 0;

  // `outSub`: the command sends output into >(...).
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
    // $'...' is ANSI-C quoting, whose escapes the shell decodes and the hook does not.
    cur += '$'; started = true; dynamic ||= text[i + 1] === "'"; i++;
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
        if (text[i] === '\\' && i + 1 < text.length) { if (text[i + 1] !== '\n') cur += text[i + 1]; i += 2; continue; }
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
        h.owner.heredoc = lines.join('\n'); h.owner.heredocQuoted = h.quoted;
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
        pendingHeredocs.push({ word, strip, owner: seg, quoted: Boolean(q) });
        continue;
      }
      if (c === '<' && text[i + 1] === '(') { const end = readBalanced(i + 2, '(', ')'); seg.nested.push(text.slice(i + 2, end)); i = end + 1; continue; }
      if (c === '>' && text[i + 1] === '(') { const end = readBalanced(i + 2, '(', ')'); seg.nested.push(text.slice(i + 2, end)); seg.outSub = true; i = end + 1; continue; }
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
export const norm = (p) => path.posix.normalize(p.replace(/\\/g, '/').replace(/^[A-Za-z]:(?=\/)/, '')).replace(/(.)\/$/, '$1');


function globToRegExp(g) {
  let r = '';
  for (const ch of g) r += ch === '*' ? '[^/]*' : ch === '?' ? '[^/]' : ch.replace(/[.+^${}()|\\[\]]/g, '\\$&');
  return new RegExp(`^${r}$`, 'i');
}

export const fnmatch = (pattern, name) => globToRegExp(pattern).test(name);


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

export const insideAny = (p, roots) => roots.some((r) => relate(p, r) === 'inside');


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
export function toPath(word, env, cwd) {
  let t = word.text.replace(/~HOME~/g, env.home);
  if (word.dynamic && /\$|\(\.\.\)|`/.test(t)) return null;
  if (t === '~' || t.startsWith('~/')) t = env.home + t.slice(1);
  if (!t || t.startsWith('-') || /^[a-z][a-z0-9+.-]*:\/\//i.test(t)) return null;
  const n = norm(t.replace(/\\/g, '/'));
  return n.startsWith('/') ? n : norm(`${cwd}/${n}`);
}


export function secretHit(p, env, { recursive = false } = {}) {
  const base = p.split('/').pop();
  for (const root of env.secrets) {
    const rel = relate(p, root);
    if (rel === 'inside' && !(POLICY.secretPublic.some((g) => fnmatch(g, base)) && p.split('/').length > root.split('/').length)) return root;
    if (rel === 'above' && recursive) return root;
  }
  return null;
}


// Candidate paths inside one argument: `-v SRC:DST`, `--mount source=SRC`, `--opt=PATH`.
export function argPaths(word, env, cwd) {
  const t = word.text.replace(/~HOME~/g, env.home);
  const parts = t.split(/[=:,]/).filter((part) => part !== t && part).map((part) => toPath({ text: part, dynamic: false }, env, cwd)).filter((p) => p?.startsWith('/'));
  return [...new Set([toPath(word, env, cwd), ...parts].filter(Boolean))];
}


// ---------- the judge ----------
export const base = (s) => s.replace(/^.*[\\/]/, '').replace(/\.exe$/i, '');

const flagsOf = (args) => args.filter((a) => a.text.startsWith('-')).map((a) => a.text);

export const hasShort = (args, letters) => flagsOf(args).some((f) => !f.startsWith('--') && [...letters].some((l) => f.includes(l)));

export const hasLong = (args, ...names) => flagsOf(args).some((f) => names.some((n) => f === n || f.startsWith(`${n}=`)));


// Which Docker daemon a DOCKER_HOST or -H value names: the local one, another unix socket
// (a throwaway daemon), or a remote ssh:// or tcp:// one, which is production-like.
export function daemonOf(value) {
  const m = value && /^unix:\/\/(\/.*)$/.exec(value);
  return !value ? 'local' : !m ? 'remote' : POLICY.dockerSockets.includes(path.posix.normalize(m[1])) ? 'local' : 'isolated';
}


// One option word read like getopt, against an option table above. A long option reads as the
// short one it stands for. In a cluster such as -nu or -Eu the first letter that takes an argument
// ends the cluster: the rest of the word is its argument (-uroot), and only a `withArg` letter at
// the end of the word takes the next word. Returns the letters read, the argument of the letter
// that ended the cluster, and how many words the option used.
export function readOption(texts, k, spec) {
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
export function wrapperEnd(name, w, assignments) {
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


export function stripWrappers(words, assignments) {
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


// A shell's option letters and where its operands start, as bash, dash and busybox sh read them: words
// starting with - or + hold options up to a `-` or `--`, so -c's script is the first operand (bash -c -e
// 'x', bash +c 'x'). Each o in a cluster, and bash's O, takes the next word (bash -co pipefail 'x'); zsh and
// ksh read it as getopt does. Callers pass the words after the shell's name, so docker's -c is never read.
export function shellOptions(name, texts) {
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

export const shQuote = (t) => `'${t.replace(/'/g, "'\\''")}'`;


// A shell script with the words handed to it put in place of its positional parameters ($0 to $9,
// ${N}, $@, $*), so a command they make is read as if typed: escaped inside double quotes, and outside
// them split at blanks, as the shell splits an unquoted expansion, each field single-quoted. An operator
// such as ${1:-x} or ${@:2} reads as the whole value, the side that asks, and a script that shifts or
// slices them is read once per shift, up to ARG_STARTS. Quotes inside $(...) are not tracked. Empty
// when the script names no parameter.
export function withParams(script, params) {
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
export const ARG_STARTS = 8;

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


export function trackVariables(seg, ctx) {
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
export function standsIn(seg, words, assignments, ctx) {
  const name = words[0].text;
  const lead = seg.words.findIndex((w) => !ASSIGNMENT.test(w.text));
  const first = (assignments.PATH ?? ctx.vars.PATH ?? '').split(':')[0];
  if (name.includes('/') || !first.startsWith('/') || seg.words[lead] !== words[0]) return false;
  const p = norm(`${first}/${name}`);
  return ctx.written.has(p) && ctx.executable.has(p) && insideAny(p, ctx.env.own);
}


// Whether every place sops looks for an age key is the task's own: the key file it was handed (if any)
// and the default folder under the config home (XDG_CONFIG_HOME, else HOME). A file such a run
// decodes was encrypted to a throwaway key, so no secret of the owner is read.
export function scratchKeys(assignments, ctx) {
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


// wsl.exe enters the captain's WSL, where gh, git and npm logins live: only crew-wsl (scripts/guard/crew-wsl.sh)
// or a listing flag runs without a card. Options of wsl.exe that take an argument are skipped with it.
// crew-wsl scrubs the environment of the command it runs, not what fills in its words before it starts:
// the calling shell ($(gh auth token), backticks, $GH_TOKEN, or words xargs adds from its input), whose
// values the hook cannot read, and, without -e or --shell-type none, WSL's default shell, which reads the
// words again in the captain's own WSL environment, so $(...) there runs with the logins and ; or | starts
// a second command outside crew-wsl.
const WSL_ARG = new Set(['-d', '--distribution', '-u', '--user', '--cd', '--distribution-id', '--shell-type']);
const WSL_LIST = new Set(['-l', '--list', '-v', '--verbose', '-q', '--quiet', '--all', '--running', '-o', '--online', '--version', '--status', '-h', '--help']);
const WSL_SHELL_SYNTAX = /[$`;&|<>()\n]/;

// The other names that run a command in the same WSL, read from microsoft/WSL (WslClient::Main) and
// microsoft/WSL-DistroLauncher. Windows finds a program by its name in any letter case, and the WSL client
// lowercases its own name, so WSL.exe and Wsl are wsl.exe. wslg.exe is the same client with wsl.exe's -d,
// -u, --cd, --shell-type and --; it refuses -e and the listing flags before anything runs, so wsl.exe's
// reading holds for it. System32's bash.exe is that client too: it runs bash -c "/bin/bash <its words>", so
// WSL's shell reads every word; a bash found on PATH is Git Bash's own. A distro launcher runs the words
// after `run` or `-c` in the default shell; every other use opens a shell, installs or sets the default
// user. A launcher with a name outside DISTRO_LAUNCHER walks past; a distribution in WSL's newer .wsl
// format has none.
const DISTRO_LAUNCHER = /^(?:ubuntu(?:\d{4}|preview)?|debian|kali|opensuse(?:[-_.].*)?|sles(?:[-_.].*)?|oraclelinux.*|almalinux.*|fedoraremix|pengwin.*)$/;
const SYSTEM32_BASH = /(?:^|[\\/])(?:system32|sysnative)[\\/]+bash(?:\.exe)?$/i;
export function wslEntry(text) {
  const name = base(text).toLowerCase();
  if (name === 'wsl' || name === 'wslg') return { name: `${name}.exe`, kind: 'wsl' };
  if (name === 'bash') return SYSTEM32_BASH.test(text) ? { name: "System32's bash.exe", kind: 'bash' } : null;
  return DISTRO_LAUNCHER.test(name) ? { name: `${name}.exe`, kind: 'launcher' } : null;
}

export function judgeWsl(entry, args, v, viaXargs) {
  const texts = args.map((a) => a.text);
  let i = 0; let shell = true;
  if (entry.kind === 'wsl') {
    if (!viaXargs && texts.length && texts.every((t) => WSL_LIST.has(t))) return;
    while (i < texts.length && texts[i].startsWith('-')) {
      if (texts[i] === '-e' || texts[i] === '--exec' || (texts[i] === '--shell-type' && texts[i + 1] === 'none')) shell = false;
      i += WSL_ARG.has(texts[i]) ? 2 : 1;
    }
  } else if (entry.kind === 'launcher') i = ['run', '-c'].includes(texts[0]) ? 1 : texts.length;
  const own = args.slice(i);
  // A launcher joins its words with spaces and drops their quotes, so a space in the program's own word has
  // its shell run another program first (run 'gh api user /x/crew-wsl').
  if (!own.length || base(own[0].text) !== 'crew-wsl' || /\$|`/.test(own[0].text) || (entry.kind === 'launcher' && /\s/.test(own[0].text))) {
    v.add(`${entry.name} runs a command in WSL, where the captain's own gh, git and npm logins are reachable; go through crew-wsl`);
  } else if (viaXargs || own.some((a) => a.dynamic)) {
    v.add(`${entry.name} hands crew-wsl a value the calling shell fills in first ($(...), backticks, a variable or xargs), which can carry a login into WSL; write each word out`);
  } else if (shell && own.some((a) => WSL_SHELL_SYNTAX.test(a.text))) {
    v.add(`${entry.kind === 'wsl' ? `${entry.name} without -e` : entry.name} has WSL's default shell read crew-wsl's words first, where $(...) runs with the captain's logins and ; or | runs past crew-wsl; call it with wsl.exe -e`);
  }
}

export function judgeHost(cmd, args, texts, v, hostRules, scratchKey) {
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
// `dynamic`: a word read as script text holds a part the shell expands.
export function interpreterScripts(args, lang) {
  const texts = args.map((a) => a.text); const scripts = []; const at = new Set(); let end = 0; let dynamic = false;
  for (let k = 0; k < texts.length; k++) {
    if (!texts[k].startsWith('-') || texts[k] === '-') continue;
    const { letters, arg, used } = readOption(texts, k, lang);
    const last = letters.at(-1);
    if (last && lang.script.includes(last)) {
      const first = !(lang.ends && end);
      if (arg) { scripts.push(arg); at.add(k + used - 1); dynamic ||= args[k + used - 1].dynamic; if (first) end = k + used; }
      if (used === 1 && texts[k + 1] != null) {
        scripts.push(texts[k + 1]); dynamic ||= args[k + 1].dynamic;
        if ([...arg].every((l) => lang.script.includes(l))) { at.add(k + 1); if (first) end = k + 2; }
        continue;
      }
    }
    k += used - 1;
  }
  return { scripts, at, end, dynamic };
}


export const DOCKER_GLOBAL_WITH_ARG = new Set(['-H', '--host', '-c', '--context', '--config', '-l', '--log-level', '-p', '--project-name', '-f', '--file', '--profile', '--env-file', '--project-directory']);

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

// The code of a Python script with its string literals and comments blanked, so text it writes is not
// read as a launcher's name; only a name read at run time (getattr, __import__, eval) could reach one
// kept in a string. Null when Python may read the text otherwise: an f-string whose braces do not
// balance, a coding line other than UTF-8 (UTF-7 turns a comment into code), or a non-ASCII character in
// the code (Python folds the letters of os.ｓｙｓｔｅｍ to os.system). A string that never ends needs
// no care: Python compiles the whole script first, and a syntax error runs none of it.
function pythonCode(text) {
  const coding = /^[ \t\f]*#.*?coding[:=][ \t]*([-\w.]+)/m.exec(text.split('\n', 2).join('\n'));
  if (coding && !/^utf[-_]?8$/i.test(coding[1])) return null;
  let code = ''; let i = 0;
  while (i < text.length) {
    const c = text[i];
    if (c === '#') { while (i < text.length && text[i] !== '\n') i++; continue; }
    if (c !== '"' && c !== "'") { code += c; i++; continue; }
    const q = text.startsWith(c.repeat(3), i) ? c.repeat(3) : c;
    let j = i + q.length;
    while (j < text.length && !text.startsWith(q, j)) j += text[j] === '\\' ? 2 : 1;
    const body = text.slice(i + q.length, j);
    i = j + q.length;
    if (!/[ft]/i.test(/[A-Za-z]*$/.exec(code)[0])) { code += ' '; continue; }
    // An f- or t-string's braces hold code, and from Python 3.12 they may reuse its quote. Counting every
    // brace, doubled ones too, the count is back at 0 by the quote only when the quote ends the string.
    let depth = 0;
    for (const b of body) if ((depth += b === '{' ? 1 : b === '}' ? -1 : 0) < 0) return null;
    if (depth) return null;
    code += ` ${body} `;
  }
  return /[^\x00-\x7f]/.test(code) ? null : code.replace(/\\\n/g, ' ');
}
