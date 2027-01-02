// The mail gate's decision, kept apart from the gateway so it can be tested
// alone (index.js wires it to the hooks; docs/runbook.md, "Mail gate").
//
// A send_gmail_message call passes when every address in its to, cc and bcc is on
// the trusted list (the owner's own address and the support desks of merchants
// they have ordered from; index.js reads the list) and it carries no attachment.
// Any other send needs the owner's yes on OpenClaw's plugin approval, which the
// plugin raises from the send's real to, cc and bcc and attachment names
// (approvalFor), not from any wording of Kit's. An allow-once answer keeps covering
// those addresses and attachments in the same agent session for the hour (remember),
// so a retry or a follow-up needs no new approval. For a send, every doubt refuses:
// a recipient field the regex cannot read whole, reply_all (the connector then takes
// the recipients from the thread, where this check cannot see them), or a call with
// no session.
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
// "decision" (skills/needs-you/SKILL.md), and an event waits for the second prompt
// after it. So an Add answer to a question with that id is not kept, and an ask
// whose Decide question names a mail address or a ledger id is refused before the
// owner sees it.

export const SEND_TOOL = "send_gmail_message";
// Only OpenClaw's own ask_user counts as the owner's Add answer. A tool of that name
// on an MCP server arrives as `<server>__ask_user` and could hand back a forged
// "answered" result, so suffix matches are for sends only.
export const CALENDAR_TOOL = "manage_event";
export const ASK_TOOL = "ask_user";
export const ANSWER_TTL_MS = 60 * 60_000;
export const DECIDE_QUESTION_ID = "decision";
const MAX_ANSWERS_PER_SESSION = 20;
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

// The trusted list: one address per line, read from the line's first word. A line
// starting with # is a comment, and a first word that is not a whole address trusts
// nothing, so a malformed line leaves its address to the owner's approval.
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
  const byField = {};
  for (const field of ["to", "cc", "bcc"]) {
    const value = p[field];
    if (value === undefined || value === null || value === "") continue;
    const found = typeof value === "string" ? addressesIn(value) : [];
    const rest = typeof value === "string" ? value.replace(ADDRESS, "") : "@";
    if (found.length === 0 || rest.includes("@")) {
      return { ok: false, why: `its ${field} field holds an address the gate cannot read` };
    }
    byField[field] = found;
    for (const a of found) all.add(a);
  }
  return { ok: true, addresses: [...all], byField };
}

// The send fields the gate reads as text. Any other field that reads as a file, or
// any structured field, is taken as an attachment and is named in the approval.
const KNOWN_SEND_PARAMS = new Set(["user_google_email", "to", "cc", "bcc", "subject", "body", "body_format", "thread_id", "reply_all"]);
// The connector takes an attachment as a path, a url or base64 content (docs/google-mcp-setup.md).
const ATTACHMENT_KEY = /attach|file|path|url|document|upload|blob|content/i;
// Metadata and the inline bytes of a file are not its name.
const NOT_A_NAME_KEY = /mime|type|size|content|data|base64/i;
// Stands for an attachment with no name the approval could show (inline bytes only):
// no earlier yes covers it, so such a send asks every time.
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

// The file name of an attachment's name: the last part of a path or url.
const fileOf = (name) => name.split(/[\\/]/).pop();

// "Send (Recommended)" is the needs-you skill's spelling of the first option.
function labelIs(word, label) {
  return String(label ?? "").replace(/\s*\([^)]*\)\s*$/, "").trim().toLowerCase() === word;
}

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
  // trusted() returns the lower-case addresses that need no approval; it is read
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

  // An allow-once answer to a send's approval: the addresses and the attachment names
  // it named, kept for the hour in this session. An unnamed attachment is never kept.
  remember(agentId, sessionKey, addresses, attachments) {
    const key = this.#key(agentId, sessionKey);
    if (!key || addresses.length === 0) return 0;
    const list = this.#fresh(key);
    const names = new Set(attachments.filter((n) => n !== UNNAMED_ATTACHMENT));
    list.push({ addresses: new Set(addresses), names, at: this.now() });
    this.answers.set(key, list.slice(-MAX_ANSWERS_PER_SESSION));
    return 1;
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

  // {allow: true}, {allow: false, reason} for a send the gate cannot judge, or
  // {approve: {addresses, asked, byField, attachments}} for one only the owner's
  // approval can let through: addresses is every address the call sends to, asked
  // those not on the trusted list, byField the addresses as to, cc and bcc hold them.
  decide(agentId, sessionKey, params) {
    const to = recipients(params);
    if (!to.ok) return { allow: false, reason: refusal(to.why) };
    const key = this.#key(agentId, sessionKey);
    if (!key) return { allow: false, reason: refusal("the call carries no agent session to match an approval in") };
    const trusted = this.trusted();
    const asked = to.addresses.filter((a) => !trusted.has(a));
    const attachments = attachmentsOf(params);
    if (asked.length === 0 && attachments.length === 0) return { allow: true, count: to.addresses.length };
    const list = this.#fresh(key);
    const covers = (yes) =>
      asked.every((a) => yes.addresses.has(a)) && attachments.every((name) => yes.names.has(name));
    if (list.some(covers)) return { allow: true, count: to.addresses.length };
    return { approve: { addresses: to.addresses, asked, byField: to.byField, attachments } };
  }
}

// The approval OpenClaw shows the owner for a send (plugin approvals, 2026.12.14): the
// gateway caps the title at 80 characters and the description at 512, and shows at most
// five recipients in the scope. So the description carries the whole list: every address
// the gate parsed, by field, and each attachment's file name, in that order. A mail whose
// list does not fit is refused, never cut, so the owner never approves what they cannot read.
export const APPROVAL_TIMEOUT_MS = 10 * 60_000;
const DESCRIPTION_CAP = 512;
export function approvalFor({ addresses, asked, byField, attachments }) {
  const named = [...new Set(attachments.map((n) => (n === UNNAMED_ATTACHMENT ? "an attachment with no name" : fileOf(n))))];
  const parts = ["to", "cc", "bcc"].filter((f) => byField[f]?.length).map((f) => `${f}: ${byField[f].join(", ")}`);
  if (named.length) parts.push(`attachments: ${named.join(", ")}`);
  const description = `Send this mail? ${parts.join(" | ")}. Allow once also covers more mail to these addresses in this chat for 1 hour.`;
  if (description.length > DESCRIPTION_CAP) return null;
  return {
    title: `Send mail to ${addresses.length === 1 ? addresses[0] : `${addresses.length} addresses`}`.slice(0, 80),
    description,
    severity: "warning",
    scope: {
      kind: "message-send",
      target: "email",
      recipientCount: addresses.length,
      recipients: (asked.length ? asked : addresses).slice(0, 5),
      audience: "external",
    },
    allowedDecisions: ["allow-once", "deny"],
    timeoutMs: APPROVAL_TIMEOUT_MS,
  };
}

export const TOO_LONG =
  "its addresses and attachment names do not fit the approval the owner reads (512 characters); split it into mails with fewer addresses and attachments";

export function refusal(why) {
  return (
    `mail-gate refused this send: ${why}. A mail to an address off the trusted list, or with an ` +
    "attachment, goes only after the owner answers allow-once on the approval the gateway raises for it. " +
    "Name every address in to and cc and bcc, not reply_all, and send again: the owner is then asked. " +
    "Nothing was sent."
  );
}

function askRefusal(why) {
  return (
    `mail-gate refused this Decide question: ${why}. The ask_user question with id decision asks the ` +
    "entry's ask with no mail address, no (call <id>) and none of the entry's ids, because a Send or Add " +
    "answer to it never lets an event through. Nothing was asked. Ask it again without them; a mail's " +
    "second prompt is the approval the gateway raises when the send is made, and an event's is its own " +
    "question with the id add."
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
