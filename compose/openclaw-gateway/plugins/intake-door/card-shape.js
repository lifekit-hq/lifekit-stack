// card-shape.js - Kit's message shape at the gateway: at most 10 visible lines,
// the answer first (docs/message-format.md, "Agent cards"). index.js wires it to
// message_sending for every message Kit sends on Telegram.
//
// The rule's owner is skills/kit-cards/cardshape.py, which card.py and the
// daily unrouted check import. A run checks its own draft with card.py check,
// an exec call, so the check never ran when a run's exec was denied: on 27 Dec
// Kit's Sunday review sent an 11-line fault report. So the gateway keeps the
// cap on the way out. MAX_LINES and the visible-line count below mirror
// cardshape.MAX_LINES and cardshape.text_lines, and
// scripts/tests/test_kit_message_cap.py holds the two to the same counts.

export const MAX_LINES = 10;
export const MORE = "More";

// cardshape.DETAILS and SUMMARY: a <details> body is folded shut in a Telegram
// rich message, so only its <summary> is a visible line.
const DETAILS = /<details>([\s\S]*?)<\/details>/gi;
const SUMMARY = /<summary>([\s\S]*?)<\/summary>/i;
// The line breaks of Python's str.splitlines, which cardshape counts by.
const BREAK = /\r\n|[\n\r\v\f\x1c\x1d\x1e\x85\u2028\u2029]/;
const FENCE = /^ {0,3}(`{3,}|~{3,})/;

export function visibleText(text) {
  return String(text ?? "").replace(DETAILS, (_, body) => SUMMARY.exec(body)?.[1] ?? "");
}

export function textLines(text) {
  return visibleText(text)
    .split(BREAK)
    .filter((line) => line.trim() !== "");
}

// A section of the folded tail opens in place: a <details> inside the new one
// would end it at its own </details>, which Telegram and cardshape both read
// as the outer section's end.
function opened(text) {
  return text.replace(DETAILS, (_, body) => {
    const summary = SUMMARY.exec(body);
    const rest = (summary ? body.replace(SUMMARY, "") : body).trim();
    return summary ? `${summary[1].trim()}\n${rest}` : rest;
  });
}

// The message with every line past the ninth visible one folded into one
// closed `More` section, so the owner sees its first lines as written and at
// most 10 lines in all, and loses none: the rest is one tap away. Null when the
// message keeps to the cap, or when no cut fits (its first visible part alone
// runs past the cap), so it goes out as written.
export function foldPastCap(content) {
  if (typeof content !== "string" || textLines(content).length <= MAX_LINES) return null;
  const lines = content.split("\n");
  const sections = [...content.matchAll(DETAILS)].map((m) => [m.index, m.index + m[0].length]);
  let at = 0;
  let fence = null;
  let cut = 0;
  let fenceAtCut = null;
  for (let i = 0; i < lines.length; i++) {
    at += lines[i].length;
    const mark = FENCE.exec(lines[i]);
    if (mark && !fence) fence = { mark: mark[1], open: lines[i].trim() };
    else if (mark && mark[1][0] === fence.mark[0] && mark[1].length >= fence.mark.length && lines[i].trim() === mark[1]) fence = null;
    const inside = sections.some(([start, end]) => start < at && at < end);
    if (!inside) {
      // A cut inside a code block closes it with a fence line, which counts.
      const shown = textLines(lines.slice(0, i + 1).join("\n")).length + (fence ? 1 : 0);
      if (shown > MAX_LINES - 1) break;
      cut = i + 1;
      fenceAtCut = fence;
    }
    at += 1;
  }
  if (cut === 0) return null;
  const head = lines.slice(0, cut);
  const tail = lines.slice(cut);
  if (fenceAtCut) {
    head.push(fenceAtCut.mark);
    tail.unshift(fenceAtCut.open);
  }
  const rest = opened(tail.join("\n")).trim();
  if (!rest) return null;
  const folded = `${head.join("\n").trimEnd()}\n\n<details><summary>${MORE}</summary>\n\n${rest}\n\n</details>`;
  return textLines(folded).length <= MAX_LINES ? folded : null;
}

// Whether the Telegram account that sends the message renders a <details>
// section: OpenClaw reads richMessages from the account's own entry, else from
// channels.telegram (resolveTelegramRichMessages, 2026.12.14). With rich
// messages off the tags would reach the owner as text.
export function rendersDetails(config, accountId) {
  const telegram = config?.channels?.telegram;
  const account = telegram?.accounts?.[accountId || telegram?.defaultAccount || "default"];
  return (account?.richMessages ?? telegram?.richMessages) === true;
}
