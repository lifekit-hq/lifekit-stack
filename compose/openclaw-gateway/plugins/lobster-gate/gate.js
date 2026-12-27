// The lobster-gate's decision, kept apart from the gateway so it can be tested
// alone (index.js wires it to the hooks; docs/runbook.md, "Lobster gate").
//
// The Lobster plugin runs shell steps with the gateway's whole environment and
// no exec policy, and its parameters can name any pipeline, file or working
// directory. So the tool is allowed only as this table says, for every other
// call, agent or parameter it refuses:
//   run     agent kit, `pipeline` exactly one of WORKFLOW_FILES, no cwd, optional
//           argsJson holding only the reader's job id
//   resume  the full resume token that this same agent and session received from
//           a Lobster result in the last 15 minutes, with responseJson or cancel
// An approvalId resumes a paused step with only an 8-character id that any chat
// can read from Lobster's state folder (LOBSTER_STATE_DIR), and an approval step is the agent's own tool call,
// never the owner's tap, so neither is allowed.

export const ALLOWED_AGENT = "kit";
// Files the deploy installs outside Kit's workspace, as the gateway's own node
// uid (scripts/lib/deploy-common.sh needs_you_workflow_install). Kit's tools
// cannot write there (fs.workspaceOnly, exec grants), but a process running as
// that uid could: the gate confines which file runs, not who can edit it.
export const WORKFLOW_FILES = new Set([
  "/home/node/.openclaw/gates/needs-you-digest/needs-you-digest.lobster",
]);
export const TOKEN_TTL_MS = 15 * 60_000;
const MAX_TOKENS = 50;
const MAX_RESPONSE_CHARS = 100_000;
const MAX_TIMEOUT_MS = 120_000;
const JOB_ID = /^[A-Za-z0-9_-]{1,64}$/;
const RUN_KEYS = new Set(["action", "pipeline", "argsJson", "timeoutMs", "maxStdoutBytes"]);
const RESUME_KEYS = new Set(["action", "token", "responseJson", "cancel", "timeoutMs", "maxStdoutBytes"]);

// Claude Code names a gateway tool mcp__openclaw__<name> in its own transcript;
// the gateway's hooks see <name>. Both spellings are read the same.
function bareName(toolName) {
  const name = String(toolName ?? "").trim();
  return name.startsWith("mcp__openclaw__") ? name.slice("mcp__openclaw__".length) : name;
}

export function isLobsterTool(toolName) {
  const name = bareName(toolName);
  return name === "lobster" || name.endsWith("__lobster");
}

export function refusal(why) {
  return `The Lobster gate refused this call: ${why}. Run the digest workflow named in your task with the lobster tool, and resume only with the full resumeToken its last result gave you in this run.`;
}

// Every resume token in one Lobster result: the tool's own details envelope, or
// failing that the JSON text of its content.
export function resumeTokens(result) {
  const found = new Set();
  const walk = (node, depth) => {
    if (!node || typeof node !== "object" || depth > 6) return;
    for (const [key, value] of Object.entries(node)) {
      if (key === "resumeToken" && typeof value === "string" && value) found.add(value);
      else walk(value, depth + 1);
    }
  };
  walk(result?.details, 0);
  if (found.size === 0 && Array.isArray(result?.content)) {
    for (const part of result.content) {
      if (typeof part?.text !== "string") continue;
      try {
        walk(JSON.parse(part.text), 0);
      } catch {
        // not JSON: no token in this part
      }
    }
  }
  return [...found];
}

const isPositiveInt = (v) => Number.isInteger(v) && v > 0;

export class Gate {
  constructor(now = () => Date.now()) {
    this.now = now;
    this.tokens = new Map(); // token -> {agentId, sessionKey, at}
  }

  record(agentId, sessionKey, tokens) {
    if (agentId !== ALLOWED_AGENT || !sessionKey) return 0;
    const at = this.now();
    for (const [t, v] of this.tokens) if (at - v.at > TOKEN_TTL_MS) this.tokens.delete(t);
    for (const token of tokens) {
      this.tokens.set(token, { agentId, sessionKey, at });
      if (this.tokens.size > MAX_TOKENS) this.tokens.delete(this.tokens.keys().next().value);
    }
    return tokens.length;
  }

  decide(agentId, sessionKey, params) {
    const no = (why) => ({ allow: false, reason: refusal(why) });
    if (agentId !== ALLOWED_AGENT) return no(`only agent ${ALLOWED_AGENT} may run Lobster`);
    if (!sessionKey) return no("the call has no session");
    if (!params || typeof params !== "object" || Array.isArray(params)) return no("the call has no parameters");
    const action = params.action;
    if (action !== "run" && action !== "resume") return no(`the action ${JSON.stringify(action)} is not run or resume`);
    const allowedKeys = action === "run" ? RUN_KEYS : RESUME_KEYS;
    for (const key of Object.keys(params)) {
      if (params[key] === undefined) continue;
      if (!allowedKeys.has(key)) return no(`the parameter ${key} is not allowed on ${action}`);
    }
    if (params.timeoutMs !== undefined && !(isPositiveInt(params.timeoutMs) && params.timeoutMs <= MAX_TIMEOUT_MS)) {
      return no(`timeoutMs must be a whole number up to ${MAX_TIMEOUT_MS}`);
    }
    if (params.maxStdoutBytes !== undefined && !isPositiveInt(params.maxStdoutBytes)) {
      return no("maxStdoutBytes must be a positive whole number");
    }
    return action === "run" ? this.#run(params, no) : this.#resume(agentId, sessionKey, params, no);
  }

  #run(params, no) {
    if (typeof params.pipeline !== "string" || !WORKFLOW_FILES.has(params.pipeline)) {
      return no("pipeline must be exactly one of the listed workflow files");
    }
    if (params.argsJson !== undefined) {
      let args;
      try {
        args = typeof params.argsJson === "string" ? JSON.parse(params.argsJson) : null;
      } catch {
        args = null;
      }
      if (!args || typeof args !== "object" || Array.isArray(args)) return no("argsJson must be a JSON object");
      for (const [k, v] of Object.entries(args)) {
        if (k !== "reader" || typeof v !== "string" || !JOB_ID.test(v)) {
          return no("argsJson may hold only reader, one job id");
        }
      }
    }
    return { allow: true };
  }

  #resume(agentId, sessionKey, params, no) {
    if (typeof params.token !== "string" || !params.token) return no("resume needs the full resume token");
    const issued = this.tokens.get(params.token);
    if (!issued) return no("that resume token was not issued to this session");
    if (issued.agentId !== agentId || issued.sessionKey !== sessionKey) return no("that resume token was issued to another session");
    if (this.now() - issued.at > TOKEN_TTL_MS) {
      this.tokens.delete(params.token);
      return no("that resume token is older than 15 minutes");
    }
    const hasResponse = params.responseJson !== undefined;
    const hasCancel = params.cancel !== undefined;
    if (hasResponse === hasCancel) return no("resume takes exactly one of responseJson or cancel");
    if (hasCancel && params.cancel !== true) return no("cancel must be true");
    if (hasResponse && (typeof params.responseJson !== "string" || params.responseJson.length > MAX_RESPONSE_CHARS)) {
      return no(`responseJson must be a string of at most ${MAX_RESPONSE_CHARS} characters`);
    }
    return { allow: true };
  }
}
