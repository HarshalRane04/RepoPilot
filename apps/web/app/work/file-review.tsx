import { Component, lazy, Suspense, useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { AlertTriangle, CheckCircle2, ChevronLeft, ChevronRight, FileText, MessageSquare, MessageSquarePlus, Search } from "lucide-react";
import { useWorkspace } from "../data";
import { plain, readValue, storeValue } from "../lib/workspace";
import { allFiles, breakdown, diffIssue, reopenFiles, visibleFiles, type FileFilter, type FileQuery, type ReviewFile } from "../lib/file-order";
import { allowCharacterKey } from "../lib/shortcuts";
import { DiffSections } from "./diff-sections";
import { FileBreakdown } from "./file-breakdown";
import type { noteDrafts } from "../lib/review";
import { Badge, Button, CopyButton, IconButton, Notice } from "../components/ui";

const Diff = lazy(() => import("./diff"));

class DiffBoundary extends Component<{ children: ReactNode; raw: string }, { failed: boolean }> {
  state = { failed: false };
  static getDerivedStateFromError() { return { failed: true }; }
  render() {
    if (this.state.failed) return <><Notice tone="warning">Showing plain text because syntax rendering failed.</Notice><pre>{this.props.raw}</pre></>;
    return this.props.children;
  }
}

export type ReviewChange = { note?: string; viewed?: boolean };

export function useReviewNotes(notes: ReturnType<typeof noteDrafts>) {
  const { notify } = useWorkspace();
  const [drafts, setDrafts] = useState(notes.read);
  const dirty = notes.dirty(drafts);
  function edit(path: string, value: string | null) {
    if (!notes.write(path, value)) notify("This tab cannot store drafts. Save your note before leaving.", "warning");
    setDrafts(existing => {
      const next = new Map(existing);
      if (value === null || value === notes.saved(path)) next.delete(path);
      else next.set(path, value);
      return next;
    });
  }
  function saved(path: string, note: string, stored: string) {
    edit(path, null);
    if (stored !== note.trim()) notify("Saved with sensitive values redacted.", "warning");
  }
  return { drafts, dirty, edit, saved, initial: notes.saved };
}

type ReviewActions = {
  comparison?: false; viewed: string[]; editable: boolean; pending: boolean; notes: ReturnType<typeof useReviewNotes>;
  update: (path: string, change: ReviewChange) => void;
} | { comparison: true; viewed?: never; editable?: never; pending?: never; notes?: never; update?: never };

export function FileReview<T extends ReviewFile>({
  files, viewed = [], editable = false, pending = false, notes, update, filePatch, fallback, fileHint,
  treeFoot, children, initialPath, sessionId, staleNote, comparison,
}: ReviewActions & {
  files: T[];
  initialPath?: string | null; sessionId?: string; staleNote?: (file: T) => boolean;
  filePatch: (file: T, index: number) => string | undefined;
  fallback?: string; fileHint?: (file: T) => ReactNode; treeFoot?: ReactNode; children?: ReactNode;
}) {
  const { characterKeys } = useWorkspace();
  const key = sessionId ? "pilot.review.position." + sessionId : null;
  const [initial] = useState(() => reopenFiles(files, viewed, key && readValue(key, true), initialPath));
  const [current, select] = useState(initial.path);
  const [query, setQuery] = useState(initial.query);
  const { filter, group } = query;
  const summary = useMemo(() => breakdown(files), [files]);
  const matches = useMemo(() => visibleFiles(files, viewed, query), [files, viewed, query]);
  // File patches use the source order. Only the navigation order changes.
  const selected = matches.find(file => file.path === current) ?? matches[0];
  const index = selected ? files.indexOf(selected) : -1;
  const path = selected?.path;
  const raw = selected && filePatch(selected, index);
  const position = matches.indexOf(selected);
  const next = matches[position + 1];
  const previous = matches[position - 1];
  function apply(change: Partial<FileQuery>) {
    const nextQuery = { ...query, ...change };
    setQuery(nextQuery);
    if (change.order || change.group || change.type) {
      const first = visibleFiles(files, viewed, nextQuery)[0];
      if (first) select(first.path);
    }
  }
  useEffect(() => {
    if (key && path) storeValue(key, JSON.stringify({ path, query }), true);
  }, [key, path, query]);
  const [preference, setMode] = useState<"split" | "unified" | "raw">(() =>
    readValue("pilot.diff") === "unified" ? "unified" : "split");
  const [wide, setWide] = useState(() => window.matchMedia("(min-width: 1100px)").matches);
  const [linePicker, showLinePicker] = useState("");
  const [open, setOpen] = useState(false);
  const tree = useRef<HTMLElement>(null);
  const panel = useRef<HTMLElement>(null);
  const mode = preference === "split" && !wide ? "unified" : preference;
  const showSegments = useMemo(() => raw?.includes("\n@@ ") && raw.length < 200_000 &&
    raw.split("\n").every(line => line.length < 6000), [raw]);
  const allowLines = showSegments && mode !== "raw" && !staleNote?.(selected);

  function choose(file?: ReviewFile) {
    if (!file) return;
    select(file.path);
    if (open) setOpen(false);
    const rect = panel.current?.getBoundingClientRect();
    if (rect && (rect.top < 0 || rect.top > window.innerHeight - 110)) {
      panel.current?.scrollIntoView({ block: "start" });
    }
  }
  useEffect(() => {
    const query = window.matchMedia("(min-width: 1100px)");
    const changed = () => setWide(query.matches);
    query.addEventListener("change", changed);
    return () => query.removeEventListener("change", changed);
  }, []);
  useEffect(() => {
    const nav = tree.current;
    const button = nav?.querySelector<HTMLButtonElement>("[aria-pressed=true]");
    if (!button || !nav) return;
    const rect = button.getBoundingClientRect();
    const bounds = nav.getBoundingClientRect();
    if (rect.top < bounds.top) nav.scrollTop += rect.top - bounds.top;
    if (rect.bottom > bounds.bottom) nav.scrollTop += rect.bottom - bounds.bottom;
  }, [path, query, open]);
  useEffect(() => {
    if (!characterKeys) return;
    function move(e: KeyboardEvent) {
      if (!path || !["v", "j", "k"].includes(e.key) || !allowCharacterKey(e)) return;
      if (e.key === "v" && !e.repeat && editable && !pending) {
        e.preventDefault();
        update?.(path, { viewed: !viewed.includes(path) });
      } else if (e.key === "j" || e.key === "k") {
        e.preventDefault();
        choose(e.key === "j" ? next : previous);
      }
    }
    document.addEventListener("keydown", move);
    return () => document.removeEventListener("keydown", move);
  }, [characterKeys, editable, pending, path, viewed, next, previous, update]);

  const toolbar = (hasLines: boolean) => selected && <>
    <header className="diff-toolbar">
      <code>{path}</code><CopyButton compact value={path} label="Copy file path" />
      {selected?.change_type === "create" && <Badge tone="positive">New file</Badge>}
      <div className="flex-spacer" />
      {showSegments && <div className="segments" role="group" aria-label="Diff format">
        {(["unified", "split", "raw"] as const).filter(key => key !== "split" || wide).map(key => <button key={key} aria-pressed={key === mode}
          onClick={() => { setMode(key); if (key !== "raw") storeValue("pilot.diff", key); }}>{plain(key)}</button>)}
      </div>}
      {editable && allowLines && <IconButton icon={MessageSquarePlus} label="Add a line note" disabled={!hasLines}
        aria-expanded={linePicker === path} onClick={() => showLinePicker(linePicker === path ? "" : path)} />}
      {!comparison && <label className="check" title={characterKeys ? "Toggle viewed (V)" : "Toggle viewed"}>
        <input type="checkbox" checked={viewed.includes(path)} disabled={!editable || pending}
          onChange={e => update?.(path, { viewed: e.target.checked })} /> Viewed file
      </label>}
    </header>
    {fileHint?.(selected)}
    {!raw && fallback && <Notice tone="warning">Could not separate this file. Showing the complete patch below.</Notice>}
  </>;

  return <>
    <FileBreakdown summary={summary} count={files.length} query={query} set={apply}
      open={open} toggle={() => setOpen(!open)} viewed={comparison ? null : viewed.length} />
    <div className="review-layout" data-tree={files.length < 4 || open ? "visible" : "collapsed"}>
      <aside className="file-tree">
        <div><strong>Changed files</strong><span>{comparison ? files.length : `${viewed.length}/${files.length} viewed`}</span></div>
        {!comparison && <progress value={viewed.length} max={files.length} aria-label="Review progress" />}
        {(files.length >= 4 || files.some(f => f.change || f.warning)) && <>
          <label className="input-icon"><Search size={14} /><input type="search" placeholder="Filter files" aria-label="Filter files"
            maxLength={240} value={filter} onChange={e => apply({ filter: e.target.value })} /></label>
          <select aria-label="Show files" value={group} onChange={e => apply({ group: e.target.value as FileFilter })}>
            <option value="all">All files</option>{!comparison && <option value="unviewed">Unviewed only</option>}
            {!!summary.recovered.length && <option value="recovered">From full GitHub diff</option>}
            {!!summary.gaps.missing.length && <option value="missing">Missing text diff</option>}
            {!!summary.gaps.masked.length && <option value="masked">Masked content</option>}
            {files.some(f => f.change) && <option value="changes">New and updated</option>}
          </select>
        </>}
        <nav ref={tree} aria-label="Changed files">{matches.map(file => {
          const issue = diffIssue(file);
          const split = file.path.lastIndexOf("/") + 1;
          const seen = viewed.includes(file.path);
          return <button key={file.path} aria-pressed={path === file.path} onClick={() => choose(file)}
            title={file.path} aria-label={[file.path, "+" + file.additions, "−" + file.deletions,
              seen && "Viewed", issue === "missing" ? "Missing diff" : issue && "Masked content",
              notes?.dirty.includes(file.path) ? "Unsaved note" : notes?.initial(file.path) && "Has note"].filter(Boolean).join(" ")}>
            {seen ? <CheckCircle2 className="positive ink" size={14} /> : <FileText size={14} />}
            <code><span className="basename">{file.path.slice(split)}</span>
              <small>{split > 0 && <span>{file.path.slice(0, split)}</span>}
                {file.change && <em>{plain(file.change)}</em>}
                {file.change_type === "create" && <em className="positive ink">New</em>}
                {comparison && file.change_type === "delete" && <em className="danger ink">Removed</em>}
                {issue && <AlertTriangle size={12} className="warning ink" />}
                {notes?.dirty.includes(file.path) ? <MessageSquare size={12} className="warning ink" /> :
                  notes?.initial(file.path) && <MessageSquare size={12} />}
                <span className="file-stat"><b className="positive ink">+{file.additions}</b> <b className="danger ink">−{file.deletions}</b></span>
              </small>
            </code>
          </button>;
        })}</nav>
        {treeFoot && <div className="tree-foot">{treeFoot}</div>}
      </aside>
      {!selected ? <div className="empty">
        <h2>{group === "unviewed" ? "No unviewed files in this selection" : "No matching files"}</h2>
        <Button onClick={() => apply({ ...allFiles, order: query.order })}>Show all files</Button>
      </div> : <article className="file-panel" ref={panel}>
        {raw && mode !== "raw" && showSegments ?
          <DiffSections key={"diff:" + path} patch={raw} toolbar={toolbar} characterKeys={characterKeys} closePicker={() => showLinePicker("")}>
            {(patch, wrap, section) => <div className="diff-view">
              <DiffBoundary key={mode + section} raw={patch}>
                <Suspense fallback={<pre tabIndex={0} aria-label="Plain diff while highlighting">{patch}</pre>}>
                  <Diff patch={patch} mode={mode} wrap={wrap} picker={linePicker === path} closePicker={() => showLinePicker("")}
                    personal={allowLines && notes ? {
                      editable, pending, value: notes.drafts.get(path) ?? notes.initial(path), dirty: notes.dirty.includes(path),
                      edit: next => notes.edit(path, next),
                      save: () => update?.(path, { note: notes.drafts.get(path) ?? notes.initial(path) }),
                    } : undefined} />
                </Suspense>
              </DiffBoundary>
            </div>}
          </DiffSections> :
          <>{toolbar(false)}
            {(raw || fallback) && <div className="diff-view" key={"raw:" + path}><pre tabIndex={0}>{raw || fallback}</pre></div>}
          </>}
        {notes && <ReviewNote key={"note:" + path} initial={notes.initial(path)} editable={editable} pending={pending}
          value={notes.drafts.get(path)} edit={value => notes.edit(path, value)} save={note => update?.(path, { note })} />}
      </article>}
    </div>
    <footer className="review-footer">
      <IconButton label="Previous file" icon={ChevronLeft} onClick={() => choose(previous)} disabled={!previous} />
      <code>{position < 0 ? "–" : position + 1} / {matches.length}</code>
      <IconButton label="Next file" icon={ChevronRight} onClick={() => choose(next)} disabled={!next} />
      <div className="flex-spacer" />
      {notes && !!notes.dirty.length && <button className="text-link warning ink" onClick={() => {
        setQuery({ ...allFiles, order: query.order });
        choose(files.find(file => file.path === notes.dirty[0]));
        requestAnimationFrame(() => panel.current?.querySelector<HTMLButtonElement>(".review-note > button")?.focus());
      }}>{notes.dirty.length === 1 ? "1 unsaved note" : `${notes.dirty.length} unsaved notes`}</button>}
      {children}
    </footer>
  </>;
}

function ReviewNote({ initial, value, editable, pending, edit, save }: {
  initial: string; value?: string; editable: boolean; pending: boolean;
  edit: (value: string | null) => void; save: (note: string) => void;
}) {
  const note = value ?? initial;
  const dirty = note.trim() !== initial;
  const [open, setOpen] = useState(!!initial || dirty);
  const input = useRef<HTMLTextAreaElement>(null);
  if (!editable && !initial && !dirty) return null;
  return <div className="review-note">
    <button aria-expanded={open} onClick={() => {
      setOpen(!open);
      if (!open) requestAnimationFrame(() => input.current?.focus());
    }}>
      <MessageSquare size={14} />{initial ? "Review note" : "Add a note"}{dirty && <Badge tone="warning">Unsaved</Badge>}
    </button>
    {open && (editable ? <>
      <textarea ref={input} aria-label="Review note" value={note} rows={3} maxLength={4000} placeholder="What should you remember about this change?"
        readOnly={pending} onChange={e => edit(e.target.value)} />
      <div className="spread"><small>Saved in RepoPilot. No GitHub comment.</small>
        <div className="actions">
          {dirty && <Button disabled={pending} variant="ghost" onClick={() => edit(null)}>Discard edit</Button>}
          <Button disabled={!dirty || pending} onClick={() => save(note)}>{initial && !note.trim() ? "Clear note" : "Save note"}</Button>
        </div>
      </div>
    </> : <>
      {initial && <p className="pre-wrap">{initial}</p>}
      {dirty && <Notice tone="warning">Your unsaved draft is still available to copy.<p className="pre-wrap">{note}</p>
        <Button onClick={() => edit(null)}>Discard edit</Button></Notice>}
    </>)}
  </div>;
}
