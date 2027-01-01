// needs-you-digest.mjs - the health read behind kit's needs-you digest
// (docs/runbook.md, "Kit's needs-you decisions and the daily digest").
//
//   node needs-you-digest.mjs [<open.json>]
//
// Prints one line: how many decisions the ledger holds open, 'ledger: none'
// when there is no ledger, or 'needs-you digest failed: <reason>' when it
// cannot be read. The digest turn reads only that first line. The card script
// (skills/kit-cards/card.py digest) reads the ledger itself and lists the
// decisions, so this reads nothing else and sends nothing. It exits 0 either way.
import { existsSync, readFileSync } from "node:fs";

const one = (s) => String(s ?? "").replace(/\s+/g, " ").trim();
const ledgerPath = process.argv[2] || "needs-you/open.json";

if (!existsSync(ledgerPath)) {
  console.log("ledger: none");
} else {
  try {
    const rows = JSON.parse(readFileSync(ledgerPath, "utf8"));
    if (!Array.isArray(rows)) throw new Error("not a JSON array");
    console.log(`ledger: ${rows.length} open`);
  } catch (err) {
    console.log(`needs-you digest failed: ${one(err.message)}`);
  }
}
