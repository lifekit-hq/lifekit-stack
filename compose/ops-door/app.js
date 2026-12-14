/**
 * ops-door core: an Alertmanager-compatible webhook payload (Grafana's webhook
 * contact point sends the same shape) becomes one `alert` item in the fleet
 * store per alert fingerprint (decision 0019, lifekit-stack#834), through the
 * shared envelope and receipt. The envelope and the receipt are the
 * build-standards entry "Envelope and receipt at every door" (vault,
 * 2026-11-16); this file enforces it where the item is made and never restates
 * it - docs/runbook.md "Ops door" cites the entry.
 *
 * The store is injected (`store`, see store.js), so the whole lifecycle is
 * tested against an in-memory one.
 *
 * Lifecycle per alert, keyed by fingerprint (alert name + identifying labels):
 *   firing, no open item   -> open one (a finished one is reopened, and the
 *                             store records which)
 *   firing, open item      -> the store adds a count and the latest occurrence
 *   resolved               -> close the open item as completed
 *
 * Count, latest occurrence and the reopen link live in the store, so the
 * receiver holds no state of its own and a restart loses nothing.
 */

import { createHash } from "node:crypto";

// Labels that describe the rule's routing or its folder, not the thing that is
// broken: left out of the fingerprint so a severity change does not fork an
// incident.
export const IGNORED_LABELS = new Set(["severity", "grafana_folder"]);
export const KIND = "alert";
export const OWNER = "firstmate";
// What every alert without a runbook annotation points at: the per-rule
// remedies, and the door's own section.
export const DEFAULT_RUNBOOK = 'docs/runbook.md "Alert remedies"';
const MAX_TEXT = 300;

/** A payload the door refuses: the sender is wrong, so retrying cannot help (400). */
export class PayloadError extends Error {
  status = 400;
}

// One line, no control characters: these strings end up in the store's text fields.
const clip = (s, n = MAX_TEXT) => {
  const t = String(s ?? "")
    .replace(/[\u0000-\u001f\u007f]+/g, " ")
    .replace(/\s+/g, " ")
    .trim();
  return t.length > n ? `${t.slice(0, n - 1)}…` : t;
};

/** Identifying labels, sorted, without routing noise or internal `__` labels. */
export function identifyingLabels(labels = {}) {
  return Object.keys(labels)
    .filter((k) => !k.startsWith("__") && !IGNORED_LABELS.has(k))
    .sort()
    .map((k) => [k, String(labels[k])]);
}

/** `{ text, id }`: the readable fingerprint and its short stable hash. */
export function fingerprintOf(labels = {}) {
  const name = labels.alertname ?? "unknown";
  const rest = identifyingLabels(labels).filter(([k]) => k !== "alertname");
  const text = rest.length
    ? `${name}{${rest.map(([k, v]) => `${k}="${v}"`).join(",")}}`
    : name;
  const id = createHash("sha256").update(text).digest("hex").slice(0, 12);
  return { text, id };
}

/** The item id the store gives a fingerprint (`<kind>-<key>`, jobq.py). */
export const itemId = (fp) => `${KIND}-${fp.id}`;

/** The one line saying where to read about this alert: its own annotation, else the default. */
export function runbookLine(alert) {
  const a = alert.annotations ?? {};
  return clip(a.runbook_url || a.runbook, 200) || DEFAULT_RUNBOOK;
}

export const severityOf = (alert) => clip(alert.labels?.severity, 20) || "unknown";

/**
 * A payload is `{ alerts: [ { status, labels: {...}, ... } ] }`; anything else is
 * refused whole, before the first alert is applied.
 */
export function validatePayload(payload) {
  if (!payload || typeof payload !== "object" || !Array.isArray(payload.alerts)) {
    throw new PayloadError("payload has no alerts list");
  }
  for (const [i, alert] of payload.alerts.entries()) {
    if (!alert || typeof alert !== "object" || !alert.labels || typeof alert.labels !== "object" || Array.isArray(alert.labels)) {
      throw new PayloadError(`alert ${i} has no labels`);
    }
    if (typeof alert.labels.alertname !== "string" || !alert.labels.alertname) {
      throw new PayloadError(`alert ${i} has no alertname`);
    }
    if (alert.status !== "firing" && alert.status !== "resolved") {
      throw new PayloadError(`alert ${i} has status ${JSON.stringify(alert.status)}`);
    }
  }
}

export function createApp({
  store,
  owner = OWNER,
  now = () => new Date().toISOString(),
  log = () => {},
}) {
  const counters = { firing: 0, repeat: 0, reopened: 0, resolved: 0, ignored: 0, malformed: 0, errors: 0 };
  let tail = Promise.resolve();

  const isOpen = (r) => r && (r.state === "submitted" || r.state === "working");

  async function onFiring(alert, fp) {
    const id = itemId(fp);
    const before = await store.status(id);
    const severity = severityOf(alert);
    const runbook = runbookLine(alert);
    const summary = clip(alert.annotations?.summary) || fp.text;
    const receipt = await store.enqueue(KIND, fp.id, {
      origin: "grafana",
      owner,
      class: "ops",
      fingerprint: clip(fp.text, 200),
      thread: `ops-door:${fp.id}`,
      acceptance: clip(`[${severity}] ${fp.text} stays resolved for its \`for\` window. Runbook: ${runbook}`, 400),
      label: clip(`[${severity}] ${summary}`),
      payload: JSON.stringify({
        severity,
        runbook,
        summary,
        description: clip(alert.annotations?.description, 600),
        labels: Object.fromEntries(identifyingLabels(alert.labels)),
        firing_since: alert.startsAt || now(),
      }),
    });
    const outcome = isOpen(before) ? "repeat" : before ? "reopened" : "firing";
    counters[outcome]++;
    log("info", "alert item", { item: receipt.id, fingerprint: fp.id, outcome });
    return { ...receipt, fingerprint: fp.id, outcome };
  }

  async function onResolved(alert, fp) {
    const id = itemId(fp);
    const current = await store.status(id);
    if (!isOpen(current)) {
      counters.ignored++;
      return { fingerprint: fp.id, state: "ignored", reason: current ? "item already closed" : "no open item" };
    }
    const at = alert.endsAt && !alert.endsAt.startsWith("0001") ? alert.endsAt : now();
    const receipt = await store.close(id, "completed", `resolved at ${at}`);
    counters.resolved++;
    log("info", "alert item closed", { item: id, fingerprint: fp.id });
    return { ...(receipt ?? { id }), fingerprint: fp.id, outcome: "resolved" };
  }

  async function handleAlert(alert) {
    const fp = fingerprintOf(alert.labels);
    return alert.status === "resolved" ? onResolved(alert, fp) : onFiring(alert, fp);
  }

  /** Serialise whole payloads: one receiver, no two alerts racing the same item. */
  function handlePayload(payload) {
    try {
      validatePayload(payload);
    } catch (err) {
      counters.malformed++;
      return Promise.reject(err);
    }
    const run = tail.then(async () => {
      const receipts = [];
      for (const alert of payload.alerts) receipts.push(await handleAlert(alert));
      return { receipts };
    });
    tail = run.catch(() => {});
    return run.catch((err) => {
      counters.errors++;
      throw err;
    });
  }

  const metrics = () =>
    [
      "# HELP ops_door_events_total Alert notices handled, by outcome.",
      "# TYPE ops_door_events_total counter",
      ...Object.entries(counters).map(([k, v]) => `ops_door_events_total{outcome="${k}"} ${v}`),
      "",
    ].join("\n");

  return { handlePayload, metrics, counters };
}
