// The mail gate's decision, kept apart from the gateway so it can be tested
// alone (index.js wires it to the hooks; docs/runbook.md, "Mail gate").
//
// A send_gmail_message call passes when every address in its to, cc and bcc is on
// the trusted list (the owner's own address and the support desks of merchants
// they have ordered from; index.js reads the list). Any other address needs the
// owner's Send answer: an ask_user question answered Send in the same agent
// session within the last hour, whose text names every address the call sends to
// that is not trusted, as the owner reads it rendered (asShown): Markdown marks
// around an address are not part of it, and an address only in a link's target is
// not named. One Send answer covers every such mail to those addresses
// for that hour, so a retry or a follow-up needs no new ask. For a send, every
// doubt refuses: a recipient field the regex cannot read whole, reply_all (the
// connector then takes the recipients from the thread, where this check cannot
// see them), a call with no session, or no matching answer.
//
// A manage_event call is held the same way (docs/runbook.md, "Mail gate"): the
// connector cannot limit itself, since calendar:full is its only writing level.
// Only action "create" can pass, with no attendees, after an Add answer to an
// ask_user question in the same session within the hour whose text names the
// event's title, its start as the ask prints it (28 Dec 2026 10:30) and its timezone, with no
// recurrence. One Add answer lets one event through. Update,
// delete and RSVP are refused outright: the owner changes those in Calendar.
//
// The Decide question is never that answer (docs/runbook.md, "Mail gate"). A
// Decide tap asks each open decision as an ask_user question with the id
// "decision" (skills/needs-you/SKILL.md), and a mail or an event waits for the
// second prompt after it. So a Send or Add answer to a question with that id is
// not kept, and an ask whose Decide question names a mail address or a ledger id
// is refused before the owner sees it.

export const SEND_TOOL = "send_gmail_message";
// Only OpenClaw's own ask_user counts as the owner's answer. A tool of that name
// on an MCP server arrives as `<server>__ask_user` and could hand back a forged
// "answered" result, so suffix matches are for sends only.
export const CALENDAR_TOOL = "manage_event";
export const ASK_TOOL = "ask_user";
export const ANSWER_TTL_MS = 60 * 60_000;
export const DECIDE_QUESTION_ID = "decision";
const MAX_ANSWERS_PER_SESSION = 20;
// OpenClaw's TELEGRAM_TEXT_CHUNK_LIMIT (2026.12.14).
const MAX_QUESTION_CHARS = 4000;
// An HTML tag or comment, or a control character other than a tab or a line break.
const UNREADABLE = /<!--|<\/?[a-z][a-z0-9-]*(?:\s[^<>]*)?\/?>|[\u0000-\u0008\u000b\u000c\u000e-\u001f\u007f]/i;

const ADDRESS =
  /[a-z0-9.!#$%&'*+/=?^_`{|}~-]+@[a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)+/gi;
const WHOLE_ADDRESS = new RegExp(`^${ADDRESS.source}$`, "i");

// The ways a question names a needs-you entry: the skill's `(call <id>)`, the
// ids needs_you.py gives mail-derived entries (reply-<message id>,
// appt-<message id>) and the Gmail ids of an entry's `ref:` context.
const LEDGER_ID = /\(call\s+[a-z0-9]+(?:-[a-z0-9]+)*\s*\)|\b(?:reply|appt)-[0-9a-f]{8,32}\b|\b(?:msg|thread)=[0-9a-f]{8,32}\b/i;

// Claude Code names a gateway tool mcp__openclaw__<name> in its own transcript;
// the gateway's hooks see <name>. Both spellings are read the same.
function bareName(toolName) {
  const name = String(toolName ?? "").trim();
  return name.startsWith("mcp__openclaw__") ? name.slice("mcp__openclaw__".length) : name;
}

export function isSendTool(toolName) {
  const name = bareName(toolName);
  return name === SEND_TOOL || name.endsWith(`__${SEND_TOOL}`);
}

export function isCalendarTool(toolName) {
  const name = bareName(toolName);
  return name === CALENDAR_TOOL || name.endsWith(`__${CALENDAR_TOOL}`);
}

export function isAskTool(toolName) {
  return bareName(toolName) === ASK_TOOL;
}

function addressesIn(text) {
  return [...new Set((String(text).match(ADDRESS) ?? []).map((a) => a.toLowerCase()))];
}

// An address as the owner reads it in a question: a ' on both sides of it, not
// inside a word, is a quotation mark, though ' is a legal address character.
function shownAddressesIn(shown) {
  const text = String(shown);
  const out = new Set();
  for (const m of text.matchAll(ADDRESS)) {
    const quoted =
      m[0].startsWith("'") && text[m.index + m[0].length] === "'" && !/[\p{L}\p{N}]/u.test(text[m.index - 1] ?? "");
    out.add((quoted ? m[0].slice(1) : m[0]).toLowerCase());
  }
  return [...out];
}

// What the owner reads of an ask_user question. Its text is Markdown, which Telegram
// and the Control UI show rendered (OpenClaw's ask-user docs), and its marks are
// legal address characters too: read as written, "to **ana@example.com**?" names
// "**ana@example.com". So the gate reads the text as CommonMark with GitHub's ~~
// strikethrough renders it: a code span's content, an escaped mark as itself, and
// emphasis marks that pair removed; a link shows its text, and a reference
// definition or a code fence's info string shows nothing, so an address only there
// is not named. Those two are removed from the whole text first, in a list or a
// quote too, a code span is read only within its line, and a mark pairs only within
// its line, though Markdown does both across a paragraph's lines: each shortcut
// drops text the owner sees, which names fewer addresses, or keeps a mark they do
// not, which reads that text as written. An indented code block, which shows its
// Markdown as written, is read rendered too. sendAnswers never passes this a
// question with HTML or a control character.
//
// A space is matched in one place only, so a long run of markers cannot backtrack
// for ever, and a marker need not be followed by a space: reading more lines as a
// quote or list only removes more.
const CONTAINER = String.raw`[ \t]*(?:(?:>|[-*+]|\d{1,9}[.)])[ \t]*)*`;
// A definition's destination and title may each start on the next line.
const REFERENCE_DEFINITION = new RegExp(
  String.raw`^${CONTAINER}\[(?:\\.|[^[\]\\\n])+\]:[ \t]*(?:\n${CONTAINER})?\S.*$(?:\n[ \t]*["'(].*$)?`,
  "gm",
);
// A backtick fence's info string holds no backtick; one that does is no fence.
const FENCE_INFO = new RegExp(String.raw`^(${CONTAINER}(?:\`{3,}(?=[^\`\n]*$)|~{3,})).*$`, "gm");
// A mark after an odd number of backslashes is escaped, so it opens nothing.
const UNESCAPED = String.raw`(?<=(?:^|[^\\])(?:\\\\)*)`;
// A code span opens and closes with backtick runs of one length (CommonMark 6.1).
const CODE_SPAN = new RegExp(String.raw`(?<!\`)${UNESCAPED}(\`+)(?!\`)(.*?[^\`])\1(?!\`)`, "g");
// A code span stands in the text as \u0000<n>\u0001 until its line is read, so a
// bracket in one opens no link: it binds before a link does (CommonMark 6.1).
const CODE_REF = /\u0000(\d+)\u0001/;
const INLINE_LINK = new RegExp(
  UNESCAPED +
    String.raw`\[((?:\\[\s\S]|[^[\]\\]|\[(?:\\[\s\S]|[^[\]\\])*\])*)\]\([ \t]*(?:<[^<>\n]*>|[^\s()<>]*(?:\([^\s()]*\)[^\s()<>]*)*)(?:[ \t]+(?:"[^"\n]*"|'[^'\n]*'|\([^()\n]*\)))?[ \t]*\)`,
  "g",
);
const ESCAPABLE = /[!-/:-@[-`{-~]/;
const WHITESPACE = /\s/u;
const PUNCTUATION = /[\p{P}\p{S}]/u;

function asShown(markdown) {
  const codes = [];
  return markdown
    .replace(FENCE_INFO, "$1")
    .replace(REFERENCE_DEFINITION, "")
    .split("\n")
    .map((line) => line.replace(CODE_SPAN, (_, ticks, content) => `\u0000${codes.push(content) - 1}\u0001`))
    .join("\n")
    .replace(INLINE_LINK, "$1")
    .split("\n")
    .map((line) => shownLine(line, codes))
    .join("\n");
}

function shownLine(line, codes) {
  // One entry per character the owner may see; a literal one is never a mark.
  const chars = [];
  line.split(CODE_REF).forEach((part, i) => {
    if (i % 2 === 1) {
      for (const c of codes[Number(part)]) chars.push({ c, literal: true });
      return;
    }
    for (let k = 0; k < part.length; k++) {
      if (part[k] === "\\" && ESCAPABLE.test(part[k + 1] ?? "")) chars.push({ c: part[++k], literal: true });
      else chars.push({ c: part[k], literal: false });
    }
  });
  return withoutEmphasis(chars);
}

// CommonMark's emphasis rules (6.2, "process emphasis"): a run of * or _ (or a run of
// exactly two ~) is a mark only where it flanks a word and pairs with a closing run
// of the same character; an unpaired run, or an _ inside a word such as
// ana_lee@example.com, is shown as written. A run closes from its left end and opens
// from its right end, so one run can do both.
function withoutEmphasis(chars) {
  const runs = [];
  for (let i = 0; i < chars.length; ) {
    const { c, literal } = chars[i];
    let j = i;
    while (!literal && "*_~".includes(c) && j < chars.length && chars[j].c === c && !chars[j].literal) j++;
    if (j === i || (c === "~" && j - i !== 2)) {
      i = Math.max(j, i + 1);
      continue;
    }
    const before = chars[i - 1]?.c ?? " ";
    const after = chars[j]?.c ?? " ";
    const left = !WHITESPACE.test(after) && (!PUNCTUATION.test(after) || WHITESPACE.test(before) || PUNCTUATION.test(before));
    const right = !WHITESPACE.test(before) && (!PUNCTUATION.test(before) || WHITESPACE.test(after) || PUNCTUATION.test(after));
    const open = c === "_" ? left && (!right || PUNCTUATION.test(before)) : left;
    const close = c === "_" ? right && (!left || PUNCTUATION.test(after)) : right;
    runs.push({ c, start: i, end: j, length: j - i, closed: 0, opened: 0, open, close });
    i = j;
  }
  const left = (run) => run.length - run.closed - run.opened;
  const oddMatch = (opener, closer) =>
    closer.c !== "~" &&
    (opener.close || closer.open) &&
    (opener.length + closer.length) % 3 === 0 &&
    !(opener.length % 3 === 0 && closer.length % 3 === 0);
  // The runs that may still open, nearest last (CommonMark's delimiter stack). A
  // closer that finds no opener sets its character's bottom, so no later closer
  // searches below it again: a long run of marks stays linear, not quadratic.
  const stack = [];
  const bottom = { "*": 0, _: 0, "~": 0 };
  const hidden = new Set();
  for (const run of runs) {
    const closer = run;
    if (closer.close) {
      let o = stack.length - 1;
      while (left(closer) > 0 && o >= bottom[closer.c]) {
        const opener = stack[o];
        if (opener.c !== closer.c || oddMatch(opener, closer)) {
          o--;
          continue;
        }
        const use = closer.c === "~" ? 2 : Math.min(2, left(opener), left(closer));
        for (let n = 0; n < use; n++) {
          hidden.add(opener.end - 1 - opener.opened - n);
          hidden.add(closer.start + closer.closed + n);
        }
        opener.opened += use;
        closer.closed += use;
        // The runs between a pair can no longer pair with anything outside it.
        stack.length = left(opener) > 0 ? o + 1 : o;
        for (const c of "*_~") bottom[c] = Math.min(bottom[c], stack.length);
        o = stack.length - 1;
      }
      if (left(closer) > 0) bottom[closer.c] = stack.length;
    }
    if (run.open && left(run) > 0) stack.push(run);
  }
  return chars.filter((_, i) => !hidden.has(i)).map((ch) => ch.c).join("");
}

// The trusted list: one address per line, read from the line's first word. A line
// starting with # is a comment, and a first word that is not a whole address trusts
// nothing, so a malformed line leaves its address to the owner's Send answer.
export function trustedSet(text) {
  const out = new Set();
  for (const line of String(text ?? "").split(/\r?\n/)) {
    const word = (line.trim().split(/\s+/)[0] ?? "").replace(/^<|>$/g, "");
    if (!word || word.startsWith("#")) continue;
    if (WHOLE_ADDRESS.test(word)) out.add(word.toLowerCase());
  }
  return out;
}

// Every address a send goes to, or why the gate cannot tell.
export function recipients(params) {
  const p = params && typeof params === "object" ? params : {};
  if (p.reply_all === true || String(p.reply_all).toLowerCase() === "true") {
    return { ok: false, why: "reply_all takes its addresses from the thread, where the gate cannot see them; name them in to and cc instead" };
  }
  if (typeof p.to !== "string" || !p.to.trim()) {
    return { ok: false, why: "it has no to address" };
  }
  const all = new Set();
  for (const field of ["to", "cc", "bcc"]) {
    const value = p[field];
    if (value === undefined || value === null || value === "") continue;
    const found = typeof value === "string" ? addressesIn(value) : [];
    const rest = typeof value === "string" ? value.replace(ADDRESS, "") : "@";
    if (found.length === 0 || rest.includes("@")) {
      return { ok: false, why: `its ${field} field holds an address the gate cannot read` };
    }
    for (const a of found) all.add(a);
  }
  return { ok: true, addresses: [...all] };
}

// The send fields the gate reads as text. Any other field that reads as a file, or
// any structured field, is taken as an attachment and must be named by the Send ask.
const KNOWN_SEND_PARAMS = new Set(["user_google_email", "to", "cc", "bcc", "subject", "body", "body_format", "thread_id", "reply_all"]);
// The connector takes an attachment as a path, a url or base64 content (docs/google-mcp-setup.md).
const ATTACHMENT_KEY = /attach|file|path|url|document|upload|blob|content/i;
// Metadata and the inline bytes of a file are not its name.
const NOT_A_NAME_KEY = /mime|type|size|content|data|base64/i;
// Stands for an attachment with no name the ask could show (inline bytes only): no
// Send ask can name it, so such a send always asks, and the refusal says why.
const UNNAMED_ATTACHMENT = "\u0000unnamed attachment";

function namesIn(value, out) {
  if (typeof value === "string") {
    const name = squash(value);
    if (name && name !== "false") out.push(name);
  } else if (Array.isArray(value)) {
    for (const item of value) namesIn(item, out);
  } else if (value && typeof value === "object") {
    for (const [key, item] of Object.entries(value)) if (!NOT_A_NAME_KEY.test(key)) namesIn(item, out);
  }
  return out;
}

// The names of every attachment a send carries (a file path, a file name or an id),
// lower case. A mail with an attachment is never trusted (the owner names it).
export function attachmentsOf(params) {
  const p = params && typeof params === "object" ? params : {};
  const out = [];
  for (const [key, value] of Object.entries(p)) {
    if (KNOWN_SEND_PARAMS.has(key) || value === undefined || value === null) continue;
    const structured = typeof value === "object";
    if (!structured && !ATTACHMENT_KEY.test(key)) continue;
    if (structured && Object.keys(value).length === 0) continue;
    const names = namesIn(value, []);
    if (structured && names.length === 0) out.push(UNNAMED_ATTACHMENT);
    else out.push(...names);
  }
  return [...new Set(out)];
}

// Whether an answer's question text names an attachment: its whole name, or its
// file name when the name is a path.
function namedIn(text, name) {
  const file = name.split(/[\\/]/).pop();
  return text.includes(name) || (file.length > 0 && text.includes(file));
}

// "Send (Recommended)" is the needs-you skill's spelling of the first option.
function labelIs(word, label) {
  return String(label ?? "").replace(/\s*\([^)]*\)\s*$/, "").trim().toLowerCase() === word;
}
const isSendLabel = (label) => labelIs("send", label);

function squash(text) {
  return String(text ?? "").toLowerCase().replace(/\s+/g, " ").trim();
}

function isDecideQuestion(q) {
  return typeof q?.id === "string" && q.id.trim().toLowerCase() === DECIDE_QUESTION_ID;
}

// Everything the owner reads of one question: its text, its header and each
// option's label and description.
function shownText(q) {
  const options = Array.isArray(q.options) ? q.options : [];
  return [q.question, q.header, ...options.flatMap((o) => [o?.label, o?.description])]
    .filter((part) => typeof part === "string")
    .join("\n");
}

// Whether an ask_user call may be shown: a Decide question that names a mail
// address or a ledger id is refused.
export function decideAsk(params) {
  const questions = Array.isArray(params?.questions) ? params.questions : [];
  for (const q of questions) {
    if (!isDecideQuestion(q)) continue;
    const text = shownText(q);
    if (addressesIn(text).length > 0) return { allow: false, reason: askRefusal("it names a mail address") };
    if (LEDGER_ID.test(text)) return { allow: false, reason: askRefusal("it names a ledger id") };
  }
  return { allow: true };
}

// From one finished ask_user call: the addresses and the text of each question the
// owner answered with Send alone, the Decide question left out. The answered result
// is OpenClaw's own (ask-user-tool, 2026.12.14): details {status: "answered",
// answers: {answers: {<question id>: [chosen labels]}}}.
export function sendAnswers(params, result) {
  const details = result?.details;
  if (!details || details.status !== "answered") return [];
  const chosen = details.answers?.answers;
  if (!chosen || typeof chosen !== "object") return [];
  const questions = Array.isArray(params?.questions) ? params.questions : [];
  const out = [];
  for (const q of questions) {
    if (!q || typeof q.id !== "string" || q.multiSelect === true || isDecideQuestion(q)) continue;
    const picked = chosen[q.id.trim()];
    if (!Array.isArray(picked) || picked.length !== 1 || !isSendLabel(picked[0])) continue;
    // OpenClaw passes some HTML tags to Telegram as formatting and shows others as
    // text, so "a<b></b>na@example.com" shows one address and links another, and a
    // control character shows as nothing or as a box: a question with either names
    // nothing. Nor does one longer than a Telegram message, which OpenClaw splits,
    // and the cap bounds the reading's work inside the gateway's hook.
    const question = String(q.question ?? "");
    const shown = question.length > MAX_QUESTION_CHARS || UNREADABLE.test(question) ? "" : asShown(question);
    const addresses = shownAddressesIn(shown);
    if (addresses.length > 0) out.push({ addresses, text: squash(shown) });
  }
  return out;
}

// From one finished ask_user call: the text of each question the owner answered
// with Add alone, squashed to lower case on one line, the Decide question left out.
export function addAnswers(params, result) {
  const details = result?.details;
  if (!details || details.status !== "answered") return [];
  const chosen = details.answers?.answers;
  if (!chosen || typeof chosen !== "object") return [];
  const questions = Array.isArray(params?.questions) ? params.questions : [];
  const out = [];
  for (const q of questions) {
    if (!q || typeof q.id !== "string" || q.multiSelect === true || isDecideQuestion(q)) continue;
    const picked = chosen[q.id.trim()];
    if (!Array.isArray(picked) || picked.length !== 1 || !labelIs("add", picked[0])) continue;
    const text = squash(q.question);
    if (text) out.push(text);
  }
  return out;
}

const MONTHS = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"];

// The start as the appointment ask prints it (needs_you.py, "%d %b %Y %H:%M"),
// so one Add answer covers that start and no other day or time.
function startWords(startTime) {
  const m = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}:\d{2})/.exec(String(startTime ?? ""));
  const month = m ? MONTHS[Number(m[2]) - 1] : undefined;
  return month ? `${m[3]} ${month} ${m[1]} ${m[4]}` : "";
}

export class Gate {
  // trusted() returns the lower-case addresses that need no Send answer; it is read
  // on every send, so an edit to the list needs no reload.
  constructor(now = () => Date.now(), trusted = () => new Set()) {
    this.now = now;
    this.trusted = trusted;
    this.answers = new Map();
    this.adds = new Map();
  }

  #key(agentId, sessionKey) {
    const agent = String(agentId ?? "").trim();
    const session = String(sessionKey ?? "").trim();
    return agent && session ? `${agent}\u0000${session}` : "";
  }

  #fresh(key, store = this.answers) {
    const cutoff = this.now() - ANSWER_TTL_MS;
    const list = (store.get(key) ?? []).filter((a) => a.at > cutoff);
    if (list.length) store.set(key, list);
    else store.delete(key);
    return list;
  }

  // Each answer is {addresses, text}: the addresses its question names and the question's text.
  record(agentId, sessionKey, answers) {
    const key = this.#key(agentId, sessionKey);
    if (!key || answers.length === 0) return 0;
    const list = this.#fresh(key);
    for (const { addresses, text } of answers) {
      list.push({ addresses: new Set(addresses), text, at: this.now() });
    }
    this.answers.set(key, list.slice(-MAX_ANSWERS_PER_SESSION));
    return answers.length;
  }

  recordAdds(agentId, sessionKey, questions) {
    const key = this.#key(agentId, sessionKey);
    if (!key || questions.length === 0) return 0;
    const list = this.#fresh(key, this.adds);
    for (const text of questions) list.push({ text, at: this.now() });
    this.adds.set(key, list.slice(-MAX_ANSWERS_PER_SESSION));
    return questions.length;
  }

  decideEvent(agentId, sessionKey, params) {
    const p = params && typeof params === "object" ? params : {};
    const action = String(p.action ?? "").trim().toLowerCase();
    if (action !== "create") {
      return { allow: false, reason: calendarRefusal(`only action create can pass, not ${action || "an empty action"}; the owner changes or removes events in Calendar`) };
    }
    const attendees = p.attendees;
    if (attendees !== undefined && attendees !== null && attendees !== "" && !(Array.isArray(attendees) && attendees.length === 0)) {
      return { allow: false, reason: calendarRefusal("it has attendees, and an invitation goes to other people") };
    }
    const title = squash(p.summary);
    if (Array.isArray(p.recurrence) ? p.recurrence.length > 0 : p.recurrence !== undefined && p.recurrence !== null && p.recurrence !== "") {
      return { allow: false, reason: calendarRefusal("it repeats, and one Add answer allows one event") };
    }
    if (/(?:z|[+-]\d{2}:?\d{2})$/i.test(String(p.start_time ?? "").trim())) {
      return { allow: false, reason: calendarRefusal("its start_time carries an offset or Z; give a local time and the timezone parameter") };
    }
    const zone = squash(p.timezone);
    const start = startWords(p.start_time);
    if (!title || !start || !zone) {
      return { allow: false, reason: calendarRefusal("it has no summary, no start_time with a date and clock time, or no timezone") };
    }
    const key = this.#key(agentId, sessionKey);
    if (!key) return { allow: false, reason: calendarRefusal("the call carries no agent session to match an answer in") };
    const list = this.#fresh(key, this.adds);
    for (let i = list.length - 1; i >= 0; i--) {
      if (list[i].text.includes(title) && list[i].text.includes(start) && list[i].text.includes(zone)) {
        list.splice(i, 1);
        if (list.length === 0) this.adds.delete(key);
        return { allow: true };
      }
    }
    return { allow: false, reason: calendarRefusal("no Add answer from the owner in this session in the last hour names its title and start") };
  }

  decide(agentId, sessionKey, params) {
    const to = recipients(params);
    if (!to.ok) return { allow: false, reason: refusal(to.why) };
    const key = this.#key(agentId, sessionKey);
    if (!key) return { allow: false, reason: refusal("the call carries no agent session to match an answer in") };
    const trusted = this.trusted();
    const asked = to.addresses.filter((a) => !trusted.has(a));
    const attachments = attachmentsOf(params);
    if (asked.length === 0 && attachments.length === 0) return { allow: true, count: to.addresses.length };
    const list = this.#fresh(key);
    const covers = (answer) =>
      asked.every((a) => answer.addresses.has(a)) && attachments.every((name) => namedIn(answer.text, name));
    if (list.some(covers)) return { allow: true, count: to.addresses.length };
    return {
      allow: false,
      reason: refusal(
        "no Send answer from the owner in this session in the last hour names all of its addresses that are not on the trusted list" +
          (attachments.length ? " and each attachment" : ""),
      ),
    };
  }
}

export function refusal(why) {
  return (
    `mail-gate refused this send: ${why}. A mail to an address off the trusted list goes only after the owner answers Send to an ask_user ` +
    "question in this same session, asked within the hour, whose question text names every address in " +
    "to, cc and bcc that is not on the trusted list, and each attachment by its file name, where the owner " +
    "reads them: not only as a link's target, in a question of at most 4000 characters with no HTML " +
    "(options Send and Skip). A mail with an attachment always asks. One Send answer covers every " +
    "mail to those addresses for that hour. Nothing was sent. Ask that question, then send to exactly " +
    "those addresses. A run without ask_user (a scheduled run or a " +
    "subagent) cannot send: record the reply in needs-you for the main session instead."
  );
}

function askRefusal(why) {
  return (
    `mail-gate refused this Decide question: ${why}. The ask_user question with id decision asks the ` +
    "entry's ask with no mail address, no (call <id>) and none of the entry's ids, because a Send or Add " +
    "answer to it never lets a mail or an event through. Nothing was asked. Ask it again without them; " +
    "after a Send or an Add, ask the second prompt as its own question with the id send or add: that " +
    "prompt names the addresses or the event, and its answer is the one the gate keeps."
  );
}

export function calendarRefusal(why) {
  return (
    `mail-gate refused this calendar write: ${why}. An event goes only after the owner answers Add to an ` +
    "ask_user question in this same session, asked within the hour, whose question text names the event's " +
    "title and its start as DD Mon YYYY HH:MM, such as 28 Dec 2026 10:30, and its timezone such as Europe/Dublin (options Add and Skip). One Add answer allows one event, as one " +
    "manage_event call with action create and no attendees. Nothing was written. Ask that question, then " +
    "create once. A run without ask_user (a scheduled run or a subagent) cannot write the calendar: leave " +
    "the entry in needs-you for the main session."
  );
}
