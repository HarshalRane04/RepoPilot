import { AlertTriangle, ArrowRight, ArrowUpDown, ChevronDown, FileDiff, Files } from "lucide-react";
import { categories, lines, orders, type FileOrder, type FileQuery, type breakdown } from "../lib/file-order";

type Props = {
  summary: ReturnType<typeof breakdown>;
  count: number;
  viewed: number | null;
  open: boolean;
  toggle: () => void;
  query: FileQuery;
  set: (change: Partial<FileQuery>) => void;
};

export function FileBreakdown({ summary: { groups, total, gaps, recovered }, count, query, set, viewed, open, toggle }: Props) {
  return <>
    {(["missing", "masked", "recovered"] as const).map(key => {
      const files = key === "recovered" ? recovered : gaps[key];
      if (!files.length) return null;
      const count = files.reduce((n, f) => n + lines(f), 0);
      return <button type="button" className={key === "recovered" ? "diff-gap recovered" : "diff-gap"} key={key} aria-pressed={query.group === key}
        onClick={() => set({ group: query.group === key ? "all" : key, type: "all", filter: "" })}>
        {key === "recovered" ? <FileDiff size={14} /> : <AlertTriangle size={14} />}
        <span><strong>{key === "missing" ? "Missing text diff" : key === "masked" ? "Masked content" : "From GitHub’s full diff"}</strong> · {files.length === 1 ?
          <code>{files[0].path}</code> : files.length + " files"}
          {total > 0 && <> · {count.toLocaleString()} of {total.toLocaleString()} changed lines</>}
        </span>
        <span className="inline">{query.group === key ? "Show all" : "Inspect"} <ArrowRight size={13} /></span>
      </button>;
    })}
    {count >= 4 && <div className="file-summary">
      {groups.length > 1 && total > 0 && <div className="churn" role="img"
        aria-label={"Changed lines by file type. " + groups.map(g => categories[g.key] + " " + g.lines).join(", ")}>
        {groups.filter(g => g.lines).map(g => <i data-file-type={g.key} key={g.key}
          title={categories[g.key] + " · " + g.lines.toLocaleString() + " changed lines"} style={{ flex: g.lines }} />)}
      </div>}
      <div className="type-list" role="group" aria-label="Filter by filename and folder">
        {groups.length > 1 && <>
          <button aria-pressed={query.type === "all"} onClick={() => set({ type: "all", group: "all", filter: "" })}>
            All <span>{count}</span>
          </button>
          {groups.map(g => {
            const hint = categories[g.key] + " · " + g.files + (g.files === 1 ? " file" : " files") + " · " + g.lines + " changed lines";
            return <button key={g.key} title={hint + " · Based on file path"} aria-label={hint}
              aria-pressed={query.type === g.key} onClick={() => set({
                type: query.type === g.key ? "all" : g.key, group: "all", filter: "",
              })}>
              <i data-file-type={g.key} />{categories[g.key]} <span>{g.files}</span>
            </button>;
          })}
        </>}
      </div>
      <button className="show-tree" aria-expanded={open} onClick={toggle}>
        <Files size={14} />Files <span>{viewed === null ? count : `${viewed}/${count} viewed`}</span><ChevronDown size={14} />
      </button>
      <label className="review-order">
        <ArrowUpDown size={13} />
        <select aria-label="Review order" value={query.order} onChange={e => set({ order: e.target.value as FileOrder })}>
          {Object.entries(orders).map(([key, label]) => <option key={key} value={key}>{label}</option>)}
        </select>
      </label>
    </div>}
  </>;
}
