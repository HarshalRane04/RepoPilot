// Keep references in the file's private plain-text note. They survive copying,
// and old notes remain readable in clients with no inline renderer.
export type Side = "additions" | "deletions";
export type Line = { side: Side; lineNumber: number };
export type Annotation = Line & { text: string };
export type HunkRange = { start: number; end: number; side: Side };

export const isSameLine = (left: Line, right?: Line) =>
  left.side === right?.side && left.lineNumber === right.lineNumber;

export const lineName = (line: Line) =>
  (line.side === "deletions" ? "Original L" : "New L") + line.lineNumber;

export function hunkRanges(diff: string): HunkRange[] {
  const ranges: HunkRange[] = [];
  for (const match of diff.matchAll(/^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@/gm)) {
    for (const side of ["additions", "deletions"] as const) {
      const i = side === "deletions" ? 1 : 3;
      const start = Number(match[i]);
      const count = Number(match[i + 1] ?? "1");
      if (start > 0 && count > 0 && Number.isSafeInteger(start + count)) {
        ranges.push({ side, start, end: start + count - 1 });
      }
    }
  }
  return ranges;
}

export function inHunk(ranges: HunkRange[], line: Line) {
  return Number.isSafeInteger(line.lineNumber) && ranges.some(r =>
    r.side === line.side && line.lineNumber >= r.start && line.lineNumber <= r.end);
}

export function lineNotes(note: string, ranges: HunkRange[]): Annotation[] {
  const found = new Set<string>();
  const items: Annotation[] = [];
  for (const text of note.split("\n")) {
    const match = text.match(/^\[(Original|New) L([1-9]\d*)\] (.*)$/);
    if (!match) continue;
    const side: Side = match[1] === "Original" ? "deletions" : "additions";
    const item = { side, lineNumber: Number(match[2]), text: match[3] };
    if (inHunk(ranges, item) && !found.has(lineName(item))) {
      items.push(item);
      found.add(lineName(item));
    }
  }
  return items;
}

export function withLineNote(note: string, line: Line, text: string) {
  const prefix = "[" + lineName(line) + "] ";
  const before = note.split("\n");
  const i = before.findIndex(row => row.startsWith(prefix));
  const content = text.replace(/[\r\n]+/g, " ");
  if (i >= 0) {
    if (!content) before.splice(i, 1);
    else before[i] = prefix + content;
    return before.join("\n");
  }
  if (!content) return note;
  return note + (note && !note.endsWith("\n") ? "\n" : "") + prefix + content;
}
