// needs-you-digest.mjs - the deterministic reads behind kit's needs-you digest
// (docs/runbook.md, "Kit's needs-you decisions and the daily digest").
//
//   node needs-you-digest.mjs [<open.json>]
//
// Prints, compactly, what the digest turn used to gather by hand: the open
// ledger entries, default needs-you/open.json under the current directory,
// oldest first, with their options already lettered. It reads only and sends
// nothing. The model keeps the judgment calls (the mail section) and
// writes the message. A failed read prints one line starting
// 'needs-you digest failed:' and still exits 0, so the turn reports it as the
// prompt says.
import { existsSync, readFileSync } from "node:fs";

const one = (s) => String(s ?? "").replace(/\s+/g, " ").trim();
const letters = (opts) => opts.map((o, i) => `${String.fromCharCode(65 + i)}) ${one(o)}`).join(" ");
const out = [];

// 1. The ledger.
const ledgerPath = process.argv[2] || "needs-you/open.json";
if (!existsSync(ledgerPath)) {
  out.push("ledger: none");
} else {
  try {
    const rows = JSON.parse(readFileSync(ledgerPath, "utf8"));
    if (!Array.isArray(rows)) throw new Error("not a JSON array");
    const old = (a, b) => String(a.opened ?? "").localeCompare(String(b.opened ?? ""));
    const sorted = [...rows].sort(old);
    out.push(`ledger: ${sorted.length} open, oldest first`);
    for (const e of sorted) {
      // A reply or appointment entry's context carries the mail's ids after
      // 'ref:'; they are for the send or the calendar add in the main session,
      // never for the owner's message.
      const hidesRef = /^(reply|appt)-/.test(String(e.id ?? ""));
      const ctx = hidesRef ? "" : one(e.context);
      const opts = Array.isArray(e.options) ? e.options : [];
      out.push(
        `- ${one(e.ask)}${ctx ? ` | context: ${ctx}` : ""}${opts.length ? ` | options: ${letters(opts)}` : ""}`,
      );
    }
  } catch (err) {
    out.push(`needs-you digest failed: ${one(err.message)}`);
  }
}

console.log(out.join("\n"));
