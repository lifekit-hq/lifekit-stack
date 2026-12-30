// The needs-you push gate: the trigger script of the `needs-you-push` cron row
// (docs/runbook.md, "Pushing another agent's decision as it opens"). It only asks
// card.py push --check, which owns the rule and writes nothing. A tick with no new
// decision fires nothing and costs no model turn; any other answer is a fault:
// throw, so the row shows the error and its failure alert fires.
const res = await exec({
  command:
    "python3 /home/node/.openclaw/agents/kit/workspace/skills/kit-cards/card.py push --check",
});
const out = String(res?.aggregated ?? res?.details?.aggregated ?? "").trim();
if (out === "PUSH idle") {
  return { fire: false };
}
const wake = /^PUSH wake ([a-z0-9-]+(?: [a-z0-9-]+)*)$/.exec(out);
if (wake) {
  return { fire: true, message: `Gate wake reason: new decision ${wake[1]}` };
}
throw new Error(`card.py push --check: ${out.slice(0, 500) || "no output"}`);
