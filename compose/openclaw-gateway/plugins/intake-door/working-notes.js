// working-notes.js - the lines a scheduled run's message opens with that
// narrate the run instead of giving its answer (docs/runbook.md, "Working notes
// in scheduled runs"). index.js wires it to message_sending for every cron run.
//
// A claude-cli run's final reply is all its text after the last tool call, and
// the model often starts it with a line about its own work. On 27 Dec Kit's
// evening journal opened with "The draft passed the check with no faults, so
// I'm sending it as the final reply." It had run the shape check on the draft,
// which cannot see a line added after it, so the line went to the owner. The
// gateway drops such lines from the top of the message as it goes out, for
// every agent's scheduled runs (fixtures/scheduled-working-notes.json holds
// the real December openers and the real first lines that must stay).

// Each pattern names one way a line narrates the run. A line is dropped only
// from the top of the message and only while a line of the answer remains, so
// a message that is nothing but narration still reaches its reader.
const NARRATION = [
  // Delivering this very reply.
  /\bfinal (?:reply|message|answer)\b|\bautomatic delivery\b/i,
  /\b(?:i'?m|i am|i'?ll|i will) (?:now )?(?:sending|returning|posting|delivering)\b/i,
  /\bsending (?:it|this|that|the (?:message|brief|reply|report|digest|card|draft|note))\b|\bbefore sending\b/i,
  // Handing over what follows: "Here is the digest.", "Here it is."
  /\bhere(?:'s| is| are) (?:it|they|the\b[^.:]{0,40})[.:]?$|\bhere (?:it is|they are)[.:]?$/i,
  // The run's own next step or progress, in the first person.
  /\b(?:i'?m|i am) (?:now )?(?:re-?running|writing|composing|drafting|checking|finishing|gathering|pulling|recording|assembling|preparing|compiling)\b/i,
  /\bnext,? i'?m\b|\b(?:then|now) i'?ll\b/i,
  /^(?:still )?(?:gathering|composing|drafting|assembling|compiling)\b/i,
  // Its own draft and the check it ran on it.
  /\b(?:the|my|this) draft (?:passed|is (?:ready|checked|done))\b|\bpassed the (?:\w+ )?check\b|\bno faults\b/i,
  // The openers the shape check flags on a draft (skills/kit-cards/cardshape.py,
  // WORKING_NOTE), less its bare "checking", "reading" and the like: the check
  // only flags, and a dropped "Reading list: ..." would lose a line of the answer.
  /^\W*(?:let me|let's|i'm going to|i am going to|now (?:i|let)|first,? (?:i|let)|next,? (?:i|let)|okay,|alright,|time to)\b/i,
];

export function isWorkingNote(line) {
  const text = String(line ?? "").trim();
  return text !== "" && NARRATION.some((re) => re.test(text));
}

// The message without its leading working-note lines, or null when it opens
// with the answer, so such a message goes out as written.
export function dropWorkingNotes(content) {
  if (typeof content !== "string") return null;
  const lines = content.split("\n");
  let first = 0;
  while (first < lines.length && (lines[first].trim() === "" || isWorkingNote(lines[first]))) first++;
  const rest = lines.slice(first);
  if (rest.length === 0) return null;
  const dropped = lines.slice(0, first).some((l) => l.trim() !== "");
  return dropped ? rest.join("\n") : null;
}
