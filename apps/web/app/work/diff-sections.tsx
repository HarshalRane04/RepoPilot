import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { ChevronDown, ChevronUp, Search, WrapText, X } from "lucide-react";
import { IconButton } from "../components/ui";
import { allowCharacterKey } from "../lib/shortcuts";
import { indexDiff, matchingSections } from "../lib/diff-sections";

export function DiffSections({ patch, toolbar, characterKeys = true, closePicker, children }: {
  patch: string;
  characterKeys?: boolean;
  toolbar?: (hasLines: boolean) => ReactNode;
  closePicker: () => void;
  children: (text: string, wrap: boolean, key: string) => ReactNode;
}) {
  const { header, sections, wide } = useMemo(() => indexDiff(patch), [patch]);
  const [selection, select] = useState<number>(-1);
  const [query, setQuery] = useState("");
  const [searching, setSearching] = useState(false);
  const [wrapChoice, setWrap] = useState<boolean>();
  const wrap = wrapChoice ?? !wide;
  const origin = useRef<HTMLDivElement>(null);
  const searchButton = useRef<HTMLDivElement>(null);
  const matches = useMemo(() => matchingSections(sections, query), [sections, query]);
  const filtering = !!query.trim();
  const selected = matches.find(item => item.index === selection) ?? (filtering ? matches[0] : undefined);
  const position = selected ? matches.indexOf(selected) : -1;
  const previous = matches[position < 0 ? matches.length - 1 : position - 1];
  const next = matches[position + 1];

  function jump(index: number, search = query) {
    select(index);
    setQuery(search);
    closePicker();
    const panel = origin.current;
    if (panel && panel.getBoundingClientRect().top < 0) panel.scrollIntoView({ block: "start" });
  }

  function clearSearch() {
    setSearching(false);
    jump(-1, "");
    searchButton.current?.querySelector("button")?.focus({ preventScroll: true });
  }

  useEffect(() => {
    function move(e: KeyboardEvent) {
      if (!["[", "]"].includes(e.key) || !allowCharacterKey(e)) return;
      const target = e.key === "]" ? next : e.key === "[" ? previous : undefined;
      if (target) {
        e.preventDefault();
        jump(target.index);
      }
    }
    if (!sections.length || !characterKeys) return;
    window.addEventListener("keydown", move);
    return () => window.removeEventListener("keydown", move);
  });

  if (!sections.length && !wide) return <>{toolbar?.(true)}{children(patch, wrap, "full")}</>;
  const empty = filtering && !matches.length;
  return <>
    {toolbar?.(!empty)}
    <div ref={origin} className="diff-sections">
      <div className="hunk-nav" role="group" aria-label="Diff navigation">
        {sections.length > 0 ? <>
          <select aria-label="Diff section" value={empty ? -2 : selected?.index ?? -1}
            title={selected?.label ?? "Full diff"} onChange={e => {
              const index = Number(e.target.value);
              if (index < 0) clearSearch();
              else jump(index);
            }}>
            {empty && <option value={-2} disabled>No results</option>}
            <option value={-1}>Full diff · {sections.length} sections</option>
            {matches.map(({ label, index }, i) =>
              <option key={index} value={index}>{i + 1} of {matches.length} · {label}</option>)}
          </select>
          <IconButton label="Previous section" title={characterKeys ? "Previous section ([)" : "Previous section"} icon={ChevronUp} disabled={!previous}
            onClick={() => previous && jump(previous.index)} />
          <IconButton label="Next section" title={characterKeys ? "Next section (])" : "Next section"} icon={ChevronDown} disabled={!next}
            onClick={() => next && jump(next.index)} />
          <div ref={searchButton}>
            <IconButton label={searching ? "Close section search" : "Search sections"} icon={searching ? X : Search}
              aria-expanded={searching} onClick={() => searching ? clearSearch() : setSearching(true)} />
          </div>
        </> : <span>Long lines</span>}
        {wide && <IconButton label="Wrap long lines" icon={WrapText} aria-pressed={wrap} onClick={() => setWrap(!wrap)} />}
        {searching && <div className="hunk-search">
          <input type="search" maxLength={240} aria-label="Filter sections by text" autoFocus placeholder="Find text in a section…"
            value={query} onChange={e => jump(-1, e.target.value)}
            onKeyDown={e => {
              if (e.key === "Escape") { e.preventDefault(); clearSearch(); }
              if (e.key === "Enter" && filtering && matches.length) {
                e.preventDefault();
                const target = e.shiftKey ? previous ?? matches[matches.length - 1] : next ?? matches[0];
                jump(target.index);
              }
            }} />
          <span role="status">{matches.length} of {sections.length} sections</span>
        </div>}
      </div>
      {empty ? <div className="empty">No matching sections</div> :
        children(selected ? header + selected.text : patch, wrap, selected ? String(selected.index) : "full")}
    </div>
  </>;
}
