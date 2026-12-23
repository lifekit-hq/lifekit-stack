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

export const SEND_TOOL = "send_gmail_message";
// Only OpenClaw's own ask_user counts as the owner's answer. A tool of that name
// on an MCP server arrives as `<server>__ask_user` and could hand back a forged
// "answered" result, so suffix matches are for sends only.
export const ASK_TOOL = "ask_user";
export const ANSWER_TTL_MS = 60 * 60_000;
const MAX_ANSWERS_PER_SESSION = 20;

const ADDRESS =
  /[a-z0-9.!#$%&'*+/=?^_`{|}~-]+@[a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)+/gi;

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

function isSendLabel(label) {
  // "Send (Recommended)" is the needs-you skill's spelling of the first option.
  return /^send$/i.test(String(label ?? "").replace(/\s*\([^)]*\)\s*$/, "").trim());
}

// From one finished ask_user call: the address list of each question the owner
// answered with Send alone. The answered result is OpenClaw's own
// (ask-user-tool, 2026.12.14): details {status: "answered", answers: {answers:
// {<question id>: [chosen labels]}}}.
export function sendAnswers(params, result) {
  const details = result?.details;
  if (!details || details.status !== "answered") return [];
  const chosen = details.answers?.answers;
  if (!chosen || typeof chosen !== "object") return [];
  const questions = Array.isArray(params?.questions) ? params.questions : [];
  const out = [];
  for (const q of questions) {
    if (!q || typeof q.id !== "string" || q.multiSelect === true) continue;
    const picked = chosen[q.id.trim()];
    if (!Array.isArray(picked) || picked.length !== 1 || !isSendLabel(picked[0])) continue;
    const addresses = addressesIn(q.question ?? "");
    if (addresses.length > 0) out.push(addresses);
  }
  return out;
}

export class Gate {
  constructor(now = () => Date.now()) {
    this.now = now;
    this.answers = new Map();
  }

  #key(agentId, sessionKey) {
    const agent = String(agentId ?? "").trim();
    const session = String(sessionKey ?? "").trim();
    return agent && session ? `${agent}\u0000${session}` : "";
  }

  #fresh(key) {
    const cutoff = this.now() - ANSWER_TTL_MS;
    const list = (this.answers.get(key) ?? []).filter((a) => a.at > cutoff);
    if (list.length) this.answers.set(key, list);
    else this.answers.delete(key);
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
