import { FolderOpen, Search } from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";
import { Button, Notice, Pager } from "./components/ui";
import { categories, type FileKind } from "./lib/file-order";
import { folderOptions, limits, matching, omittedConfig, selectionSize, sizeLabel, type Inventory } from "./lib/source-inventory";

const pageSize = 48;
type Filter = FileKind | "selection";

export function SourcePicker({ inventory, select, inspect, back, pending }: {
  inventory: Inventory; select: (paths: Set<string>) => void; inspect: (files: File[]) => void; back: () => void; pending: boolean;
}) {
  const { entries, selected, name, folders, large, excluded } = inventory;
  const [prefix, setPrefix] = useState("");
  const [query, search] = useState("");
  const [kind, filter] = useState<Filter>("all");
  const [offset, jump] = useState(0);
  const list = useRef<HTMLDivElement>(null);
  const input = useRef<HTMLInputElement>(null);
  useEffect(() => { input.current?.focus(); }, []);
  const chosen = useMemo(() => selectionSize(entries, selected), [entries, selected]);
  const missing = useMemo(() => omittedConfig(entries, selected), [entries, selected]);
  const results = useMemo(() => selectionSize(matching(entries, prefix, query, kind, selected)), [entries, prefix, query, kind, selected]);
  const options = useMemo(() => folderOptions(folders, prefix, query), [folders, prefix, query]);
  const start = Math.min(offset, Math.floor(Math.max(0, results.count - 1) / pageSize) * pageSize);
  useEffect(() => { if (list.current) list.current.scrollTop = 0; }, [start, prefix, query, kind]);
  function toggle(path: string) {
    const next = new Set(selected);
    if (next.has(path)) next.delete(path);
    else next.add(path);
    select(next);
  }
  function choose(only: boolean) {
    const next = new Set(only ? [] : selected);
    for (const item of results.rows) next.add(item.path);
    select(next);
  }
  const ratio = Math.max(chosen.count / limits.count, chosen.bytes / limits.bytes);
  const allMatch = results.rows.every(row => selected.has(row.path));
  const canRemove = results.rows.some(row => selected.has(row.path));
  const filtered = !!(query || prefix || kind !== "all");
  const issues = large.length + excluded;
  return <>
    <section className="pick-summary">
      <div className="spread">
        <strong className="inline"><FolderOpen size={16} />{name}</strong>
        <span className={chosen.fits ? "quiet" : "warning ink"} role="status">
          {chosen.count} / 200 files · {sizeLabel(chosen.bytes)} / 650 KB
        </span>
      </div>
      <progress max={1} value={Math.min(1, ratio)} className={chosen.fits ? "" : "warning"} aria-label="Import capacity used" />
      <p>Only the files you select will be read for preview. Nothing is uploaded yet.</p>
      {!!missing.length && <div className="pick-config">
        <span>Without <code>{missing[0]}</code>{missing.length > 1 && ` and ${missing.length - 1} more`}, different tests may run.</span>
        <button type="button" disabled={pending} onClick={() => select(new Set([...selected, ...missing]))}>
          Include {missing.length === 1 ? "config" : `${missing.length} config files`}
        </button>
      </div>}
      {!!issues && <details className="pick-skipped">
        <summary>{issues} excluded · {large.length > 0 ? `${large.length} over 100 KB` : "Path or format"}</summary>
        {!!excluded && <p>{excluded} hidden, unsupported or filtered by name, including dependencies and build output.</p>}
        {large.slice(0, 8).map(path => <code key={path}>{path}</code>)}
        {large.length > 8 && <small>And {large.length - 8} other large files.</small>}
      </details>}
    </section>
    {!!entries.length ? <>
      <div className="pick-filters">
        <label className="input-icon"><Search size={15} /><input ref={input} type="search" autoComplete="off"
          aria-label="Filter file paths" placeholder="Find a file or path" value={query}
          onChange={e => { search(e.target.value); jump(0); }} /></label>
        {!!folders.length && <select aria-label="Folder" value={prefix} onChange={e => { setPrefix(e.target.value); jump(0); }}>
          <option value="">All folders</option>
          {options.rows.map(folder => <option key={folder.path} value={folder.path}>{folder.path} · {folder.count}</option>)}
          {options.more && <option disabled>Type to find more folders…</option>}
        </select>}
        <select aria-label="Show files" value={kind} onChange={e => { filter(e.target.value as Filter); jump(0); }}>
          <option value="all">All types</option>
          <option value="selection">Selected</option>
          {Object.entries(categories).map(([key, label]) => <option key={key} value={key}>{label}</option>)}
        </select>
      </div>
      <div className="spread pick-tools">
        <span>{results.count} {results.count === 1 ? "match" : "matches"} · {sizeLabel(results.bytes)}</span>
        <div className="actions">
          {filtered && <button disabled={pending || !results.count || !results.fits || (allMatch && chosen.count === results.count)}
            onClick={() => choose(true)}>Only matches</button>}
          <button disabled={pending || allMatch || !results.fits} onClick={() => choose(false)}>{filtered ? "Add matches" : "Select all"}</button>
          {filtered && canRemove && results.count < entries.length &&
            <button disabled={pending} onClick={() => {
              const next = new Set(selected);
              for (const item of results.rows) next.delete(item.path);
              select(next);
            }}>Remove matches</button>}
          <button disabled={!chosen.count || pending} onClick={() => select(new Set())}>Clear all</button>
        </div>
      </div>
      <div className="pick-files" ref={list}>
        {results.rows.slice(start, start + pageSize).map(({ path, file }) => <label key={path}>
          <input type="checkbox" checked={selected.has(path)} aria-label={path} disabled={pending} onChange={() => toggle(path)} />
          <code>{path}</code><small>{sizeLabel(file.size)}</small>
        </label>)}
        {!results.count && <p className="quiet">No matches. Try another filter.</p>}
      </div>
      <Pager offset={start} total={results.count} limit={pageSize} change={jump} />
      {!chosen.fits && <Notice tone="warning">Reduce the selection to 200 files and 650 KB before previewing.</Notice>}
      {!chosen.count && !results.fits && <p className="quiet">Narrow the list with a folder or a path. Include the tests and configuration needed to run the check.</p>}
    </> : <Notice>No supported files fit. Choose a different folder or individual files up to 100 KB each.</Notice>}
    <div className="spread">
      <Button variant="ghost" disabled={pending} onClick={back}>Back</Button>
      <Button variant="primary" disabled={!chosen.count || !chosen.fits} loading={pending}
        onClick={() => inspect(chosen.rows.map(row => row.file))}>
        {chosen.count ? `Preview ${chosen.count} ${chosen.count === 1 ? "file" : "files"}` : "Preview selection"}
      </Button>
    </div>
  </>;
}
