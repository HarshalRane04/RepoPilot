export type DiffSection = {
  index: number;
  text: string;
  label: string;
};

export type SectionIndex = { header: string; sections: DiffSection[]; wide: boolean };

// Keep every byte of context, including the original @@ coordinates, so a
// focused section can use the same inline annotations as the complete file.
export function indexDiff(patch: string): SectionIndex {
  const wide = /^.{221}/m.test(patch);
  const empty = { header: "", sections: [], wide };
  if (patch.includes("\ndiff --git ")) return empty;
  const starts = [...patch.matchAll(/^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@([^\n]*)/gm)];
  if (starts.length < 2) return empty;
  const sections = starts.map((start, index) => {
    const text = patch.slice(start.index, starts[index + 1]?.index);
    const context = start[5].trim() || text.match(/^[+-][ \t]*(\S[^\n]*)/m)?.[1] || "";
    const line = start[4] === "0" ? "Original L" + start[1] : "L" + start[3];
    const label = [line, context.length > 60 ? context.slice(0, 59) + "…" : context].filter(Boolean).join(" · ");
    return { index, text, label };
  });
  return { header: patch.slice(0, starts[0].index), sections, wide };
}

export function matchingSections(sections: DiffSection[], query: string): DiffSection[] {
  const search = query.trim().toLowerCase();
  return search ? sections.filter(section => section.text.toLowerCase().includes(search)) : sections;
}
