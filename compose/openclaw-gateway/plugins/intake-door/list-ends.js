// list-ends.js - where a list ends in a message that a Telegram account with
// rich messages on sends (docs/runbook.md, "List ends in rich messages").
// index.js wires it to message_sending for every such message.
//
// Kit writes one line per fact with no blank lines between them. OpenClaw
// 2026.12.14 turns the Markdown of a rich message into Bot API blocks by
// CommonMark's rules, which read a line written flush left right after a list
// item as more of that item (a lazy continuation line). On 28 Dec the morning
// brief's "**Next 7 days**" heading, its lines, the Calendar line and its first
// `<details><summary>Day plan</summary>` opener all became part of the last Do
// item: the heading lost its place, and the section's tags reached the owner as
// text, since a section that opens inside a list item and closes outside it is
// no section. A blank line before such a line ends the list, which is what the
// writer meant: the line sits at the left margin, not under the item's text.
//
// Inside a <details> body OpenClaw draws a list as plain "•" lines, so a line
// that continues an item there already shows on its own line, and a blank line
// would only add an empty one; the body is left alone, save for its tags.

const FENCE = /^ {0,3}(`{3,}|~{3,})/;
// A list item's first line: its indent, a bullet or a number, then a space, a
// tab or the line's end (`**bold**` and `---` are not items).
const ITEM = /^([ \t]*)([-*+]|\d{1,9}[.)])(?=[ \t]|$)([ \t]*)/;
const OPENS = /<details(?=[\s>])/gi;
const CLOSES = /<\/details\s*>/gi;

// Columns of leading whitespace, a tab reaching the next multiple of 4.
function width(space) {
  let col = 0;
  for (const ch of space) col = ch === "\t" ? col + 4 - (col % 4) : col + 1;
  return col;
}

function closesFence(line, fence) {
  const mark = FENCE.exec(line);
  return Boolean(mark && mark[1][0] === fence[0] && mark[1].length >= fence.length && line.trim() === mark[1]);
}

// The message with a blank line before each line that would otherwise continue
// the list item above it, or null when no line does, so it goes out as written.
export function endLists(content) {
  if (typeof content !== "string") return null;
  const out = [];
  let fence = null;
  // The content column of each list item still open, outermost first.
  let items = [];
  // Whether the line above is text, so this one could continue it.
  let afterText = false;
  let depth = 0;
  let changed = false;
  for (const line of content.split("\n")) {
    if (fence) {
      out.push(line);
      if (closesFence(line, fence)) fence = null;
      continue;
    }
    if (line.trim() === "") {
      out.push(line);
      afterText = false;
      continue;
    }
    const indent = width(/^[ \t]*/.exec(line)[0]);
    const item = ITEM.exec(line);
    if (item && indent <= (items.at(-1) ?? 0) + 3) {
      while (items.length && items.at(-1) > indent) items.pop();
      const marker = width(item[1]) + item[2].length;
      const gap = width(item[3]);
      items.push(marker + (gap >= 1 && gap <= 4 ? gap : 1));
    } else if (items.length && indent < items.at(-1)) {
      const tagged = (line.match(OPENS) || []).length + (line.match(CLOSES) || []).length > 0;
      if (afterText && (depth === 0 || tagged)) {
        out.push("");
        changed = true;
      }
      while (items.length && items.at(-1) > indent) items.pop();
    }
    out.push(line);
    afterText = true;
    const mark = FENCE.exec(line);
    if (mark) fence = mark[1];
    depth = Math.max(0, depth + (line.match(OPENS) || []).length - (line.match(CLOSES) || []).length);
  }
  return changed ? out.join("\n") : null;
}
