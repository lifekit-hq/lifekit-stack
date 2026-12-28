// The mail gate's decision, kept apart from the gateway so it can be tested
// alone (index.js wires it to the hooks; docs/runbook.md, "Mail gate").
//
// A send_gmail_message call passes only when the owner answered Send to an
// ask_user question in the same agent session within the last hour, and that
// question's text names every address in the call's to, cc and bcc. One Send
// answer lets one mail through. For a send, every doubt refuses: a recipient
// field the regex cannot read whole, reply_all (the connector then takes the
// recipients from the thread, where this check cannot see them), a call with no
// session, or no matching answer.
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

const ADDRESS =
  /[a-z0-9.!#$%&'*+/=?^_`{|}~-]+@[a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)+/gi;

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

// From one finished ask_user call: the address list of each question the owner
// answered with Send alone, the Decide question left out. The answered result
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
    const addresses = addressesIn(q.question ?? "");
    if (addresses.length > 0) out.push(addresses);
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
  constructor(now = () => Date.now()) {
    this.now = now;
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

  record(agentId, sessionKey, addressLists) {
    const key = this.#key(agentId, sessionKey);
    if (!key || addressLists.length === 0) return 0;
    const list = this.#fresh(key);
    for (const addresses of addressLists) list.push({ addresses: new Set(addresses), at: this.now() });
    this.answers.set(key, list.slice(-MAX_ANSWERS_PER_SESSION));
    return addressLists.length;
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
    const list = this.#fresh(key);
    for (let i = list.length - 1; i >= 0; i--) {
      if (to.addresses.every((a) => list[i].addresses.has(a))) {
        list.splice(i, 1);
        if (list.length === 0) this.answers.delete(key);
        return { allow: true, count: to.addresses.length };
      }
    }
    return { allow: false, reason: refusal("no Send answer from the owner in this session in the last hour names all of its addresses") };
  }
}

export function refusal(why) {
  return (
    `mail-gate refused this send: ${why}. A mail goes only after the owner answers Send to an ask_user ` +
    "question in this same session, asked within the hour, whose question text names every address in " +
    "to, cc and bcc (options Send and Skip). One Send answer allows one mail. Nothing was sent. Ask that " +
    "question, then send once with exactly those addresses. A run without ask_user (a scheduled run or a " +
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
