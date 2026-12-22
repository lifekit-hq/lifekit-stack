// The ledger-pulse gate: the trigger script of the `ledger-pulse` cron row
// (docs/runbook.md, "The finance heartbeat, retired for an isolated cron job").
// It only asks pulse_gate.py, which owns every decision. A run with nothing pending, no stale
// provider and outside the morning slot fires nothing and costs no model turn;
// any other answer is a fault: throw, so the row shows the error.
// A run that wakes also gets the owner's standing intents (watch.py, docs/runbook.md,
// "The watch list: standing intents in scheduled runs"). That read never decides the
// wake and never throws: a fault there becomes one line for the checklist's step 9.
const res = await exec({
  command:
    "python3 /home/node/.openclaw/gates/ledger-pulse/pulse_gate.py check",
});
const out = String(res?.aggregated ?? res?.details?.aggregated ?? "").trim();
const [head, ...rest] = out.split("\n");
if (head === "PULSE idle") {
  return { fire: false };
}
if (head === "PULSE wake" && rest.length > 0) {
  let watch;
  try {
    const w = await exec({
      command: "python3 /home/node/.openclaw/gates/watch-list/watch.py",
    });
    const text = String(w?.aggregated ?? w?.details?.aggregated ?? "").trim();
    const [first, ...list] = text.split("\n");
    if (first === "WATCH none") {
      watch = "";
    } else if (first === "WATCH list" && list.length > 0) {
      watch = list.join("\n");
    } else {
      const why = first.replace(/^WATCH fault: /, "") || "no output";
      watch = `Watch list unavailable: ${why.slice(0, 200)}`;
    }
  } catch (err) {
    watch = `Watch list unavailable: ${String(err?.message ?? err).slice(0, 200)}`;
  }
  const reason = `Gate wake reason: ${rest.join("; ")}`;
  return { fire: true, message: watch ? `${reason}\n\n${watch}` : reason };
}
throw new Error(`pulse_gate.py check: ${out.slice(0, 500) || "no output"}`);
