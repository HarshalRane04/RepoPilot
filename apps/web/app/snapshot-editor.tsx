import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { ArrowRight, FileCode2, FilePlus2, RotateCcw, Search } from "lucide-react";
import type { RepositoryResponse, SourceFile } from "../lib/api";
import { post } from "../lib/http";
import { can, go, storeValue } from "./lib/workspace";
import { byteSize, checkWarnings, packagePreview, parseProject, proposedCheck, sameChecks, supportedPath, validChecks } from "./lib/import";
import { useAction, useResource, useWorkspace } from "./data";
import { Badge, Button, CopyButton, Dialog, ErrorBox, Loading, Notice } from "./components/ui";
import { SourceEditor } from "./components/source-editor";
import { editorKey, resolveRef, restoreEdits, type BufferDraft, type SourceRef } from "./lib/source";
import { PackageScripts, ReviewChecks } from "./components/review-checks";
import { useDesk } from "./work/desk";

type Revision = {
  id: string; title: string; commands: string[]; hash?: string; reviewRun?: string; edits: Record<string, string>; reload: () => Promise<void>;
};

export function EditTask({ repo, close, repair, references, context }: {
  repo: RepositoryResponse; close: () => void; context?: ReactNode; references?: SourceRef[];
  repair?: { run: string; hash: string; command?: string; references: SourceRef[] };
}) {
  const { issue, reload } = useDesk();
  const plan = issue.plan!;
  const start = useRef<HTMLHeadingElement>(null);
  useEffect(() => {
    start.current?.focus({ preventScroll: true });
  }, []);
  const query = repair ? "?" + new URLSearchParams({ from_run: repair.run, patch_hash: repair.hash }) : "";
  const source = useResource<{ files: SourceFile[]; index_id: string; edits: Record<string, string>; patch_hash?: string }>(
    `/plans/${plan.id}/editor${query}`, { revalidateOnFocus: false },
  );
  useEffect(() => {
    if (!source.isLoading && document.activeElement === start.current) start.current?.scrollIntoView({ block: "start" });
  }, [source.isLoading]);
  return <>
    <div className="spread"><h2 ref={start} tabIndex={-1} className="editor-title">{repair ? "Revise patch & checks" : "Edit a copy"}</h2>
      <Button onClick={close}>{repair ? (context ? "Back to checks" : "Back to changes") : "Back to plan"}</Button></div>
    {repair && <p>Editing a copy of <code>{repair.hash.slice(0, 12)}</code>. {context ? "Expand the check for details." : "Saving creates a new version that needs approval and fresh checks. The earlier review stays in history."}</p>}
    {context}
    <ErrorBox error={source.error} retry={() => source.mutate()} />
    {!source.data && !source.error && <Loading>Opening source…</Loading>}
    {source.data && (repo.index_id === source.data.index_id && (!repair || source.data.patch_hash === repair.hash) ?
      <SnapshotEditor key={plan.id} repo={repo} files={source.data.files} references={repair?.references ?? references} revision={{
        id: plan.id, title: issue.title, commands: plan.plan.commands_to_run?.length ? plan.plan.commands_to_run : repair?.command ? [repair.command] : [],
        hash: repair?.hash, reviewRun: repair && !context ? repair.run : undefined, edits: source.data.edits, reload,
      }} /> : <Notice tone="warning">The snapshot changed. Refresh the task to see the current source.</Notice>)}
  </>;
}

export function SnapshotEditor({ repo, files, revision, references, initialRef }: {
  repo: RepositoryResponse; files: SourceFile[]; revision?: Revision; references?: SourceRef[]; initialRef?: SourceRef;
}) {
  const { data, refresh, offline } = useWorkspace();
  const editable = can(data.user.role, "admin") && !data.runtime.local_blocker;
  const key = editorKey(data.user.username, repo.index_id, revision?.id, revision?.hash);
  const [buffer, setBuffer] = useState<BufferDraft>(() => {
    const entry = restoreEdits(key);
    if (entry) return entry;
    const commands = revision && validChecks(revision.commands) ? revision.commands : [];
    return { requestId: crypto.randomUUID(), edits: revision?.edits ?? {}, title: revision?.title ?? "",
      command: commands[0] || "", additional: commands.slice(1) };
  });
  const [saved, setSaved] = useState(true);
  const [jump, setJump] = useState(() => initialRef && resolveRef(initialRef, files, buffer.edits) ? initialRef : undefined);
  const [selection, select] = useState(() => jump?.path ??
    (buffer.selected && (files.some(f => f.path === buffer.selected) || Object.hasOwn(buffer.edits, buffer.selected)) ?
      buffer.selected : Object.keys(buffer.edits)[0]) ?? files.find(f => /\.(py|tsx?|jsx?|[cm][jt]s)$/.test(f.path))?.path ?? files[0]?.path);
  const [query, setQuery] = useState("");
  const [adding, setAdding] = useState(false);
  const [reverting, setReverting] = useState(false);
  const available = useMemo(() => references?.filter(ref => resolveRef(ref, files, revision?.edits ?? {})).slice(0, 6),
    [references, files, revision?.edits]);
  const action = useAction();
  const changes = Object.entries(buffer.edits).map(([path, content]) => ({ path, content }));
  const profile = proposedCheck(files, changes);
  const selectedChecks = buffer.explicitCommand || (revision && buffer.command)
    ? [buffer.command, ...(buffer.additional || [])].filter(Boolean) : profile.commands;
  const added = changes.filter(change => !files.some(file => file.path === change.path)).map(change => change.path);
  const paths = [...files, ...added.map(path => ({ path, content: "" }))];
  const file = paths.find(f => f.path === selection) ?? paths[0];
  if (!file) return <Notice tone="warning">No readable files in this snapshot.</Notice>;
  const { path, content } = file;
  const linked = !!repo.git_links && (Object.hasOwn(repo.git_links, path) || Object.values(repo.git_links).includes(path));
  const created = added.includes(path);
  const unchanged = !!revision?.hash && sameChecks(revision.commands, selectedChecks) && changes.length === Object.keys(revision.edits).length &&
    changes.every(change => revision.edits[change.path] === change.content);
  const dirty = Object.hasOwn(buffer.edits, path);
  const text = dirty ? buffer.edits[path] : content;
  const locked = !dirty && changes.length >= 5;
  const oversize = changes.find(change => change.content.length > 25_000 && byteSize(change.content) > 100_000);
  function choose(next: string, ref?: SourceRef) {
    setJump(ref);
    select(next);
  }
  function update(patch: Partial<BufferDraft>) {
    const next = { ...buffer, selected: path, ...patch, requestId: crypto.randomUUID() };
    setBuffer(next);
    setSaved(storeValue(key, revision || Object.keys(next.edits).length || next.title ? JSON.stringify(next) : null, true));
    action.clear();
  }
  function edit(next: string) {
    const edits = { ...buffer.edits };
    if (!created && next === content) delete edits[path];
    else edits[path] = next;
    update({ edits });
  }
  function revert() {
    const edits = { ...buffer.edits };
    delete edits[path];
    setReverting(false);
    const selected = created ? files[0].path : path;
    choose(selected);
    update({ edits, selected });
  }
  function add(name: string) {
    update({ edits: { ...buffer.edits, [name]: "" }, selected: name });
    choose(name, { path: name, line: 1 });
    setQuery("");
    setAdding(false);
  }
  function propose() {
    void action.run(async () => {
      const title = buffer.title.trim() || "Review edits in " + repo.name;
      const proposal = { title, command: selectedChecks[0], additional_commands: selectedChecks.slice(1),
        files: changes, added_paths: added };
      parseProject(JSON.stringify({ name: repo.name, files, proposal }));
      const endpoint = revision ? `/plans/${revision.id}/edits` : `/local/${repo.id}/propose`;
      const result = await post<{ issue_id: string }>(endpoint, {
        index_id: repo.index_id, request_id: buffer.requestId, proposal,
        ...(revision?.reviewRun && { review: { run: revision.reviewRun, patch_hash: revision.hash } }),
      });
      storeValue(key, null, true);
      if (revision) await revision.reload();
      else void refresh();
      go(`issues/${result.issue_id}?tab=changes`);
    });
  }

  return <>
    {initialRef && !jump && !resolveRef(initialRef, files, buffer.edits) &&
      <Notice tone="warning">That source location is unavailable in this copy. Check the path and line number.</Notice>}
    {!!available?.length && <div className="check-locations">
      <span>From check output</span>
      {available.map(ref => <button key={ref.path + ":" + ref.line} disabled={!resolveRef(ref, files, buffer.edits)}
        onClick={() => { setQuery(""); choose(ref.path, { ...ref }); }}><code>{ref.path}:{ref.line}</code></button>)}
    </div>}
    <div className="review-layout">
      <label className="mobile-source">
        <select aria-label="Snapshot file" value={path} onChange={e => choose(e.target.value)}>
          {paths.map(file => <option key={file.path} value={file.path}>
            {file.path}{added.includes(file.path) ? " · New" : Object.hasOwn(buffer.edits, file.path) ? " · Edited" : ""}
          </option>)}
        </select>
      </label>
      <aside className="file-tree source-tree">
        <label className="input-icon"><Search size={14} /><input type="search" placeholder="Filter files…" value={query}
          onChange={e => setQuery(e.target.value)} aria-label="Filter files" /></label>
        <nav aria-label="Snapshot files">
          {paths.filter(f => f.path.toLowerCase().includes(query.toLowerCase())).map(f => <button key={f.path}
            aria-pressed={f.path === path} onClick={() => choose(f.path)}>
            <FileCode2 size={14} /><code>{f.path}</code>{added.includes(f.path) ? <Badge tone="positive">New</Badge> :
              Object.hasOwn(buffer.edits, f.path) && <i className="dot warning" />}
          </button>)}
        </nav>
      </aside>
      <article className="file-panel">
        <header className="diff-toolbar">
          <code>{path}</code>{created ? <Badge tone="positive">New</Badge> : dirty && <Badge tone="warning">Edited</Badge>}
          <span className="flex-spacer" />
          {dirty && editable && <Button icon={RotateCcw} variant="ghost" disabled={action.pending} onClick={() => setReverting(true)}>
            {created ? "Discard new file" : "Revert file"}</Button>}
          {editable && <Button icon={FilePlus2} variant="ghost" disabled={changes.length >= 5 || paths.length >= 200 || action.pending}
            onClick={() => setAdding(true)}>New file</Button>}
          <CopyButton value={text} label="Copy source" />
        </header>
        <SourceEditor key={path} path={path} text={text} onEdit={edit} jump={jump}
          readOnly={linked || !editable || locked || action.pending}
          status={linked ? "Read-only Git helper · export without --git-link to edit its target" : !editable ? "Read only" : locked ? "Five-file limit reached" : !saved ? "Storage unavailable" :
            unchanged ? "Change a file or check to continue" : changes.length ? "Edits saved in this tab" : "Edit a copy to start a review"} />
      </article>
    </div>
    {reverting && editable && <Dialog title={created ? "Discard new file?" : "Revert file?"} close={() => setReverting(false)}>
      <p>Your edits to <code>{path}</code> will be removed from this draft. Other files will stay as they are.</p>
      <div className="actions end"><Button data-autofocus onClick={() => setReverting(false)}>Cancel</Button>
        <Button variant="danger" onClick={revert}>{created ? "Discard" : "Revert"}</Button>
      </div>
    </Dialog>}
    {oversize && <Notice tone="warning">Reduce <code>{oversize.path}</code> to 100 KB or less to continue.</Notice>}
    {adding && editable && <AddFile paths={paths} add={add} close={() => setAdding(false)} />}
    {editable && <section className="proposal">
      <header><h2>Propose edits</h2><Badge>{changes.length}/5 files</Badge></header>
      <p className="quiet">{revision ? "Create a new plan on this task with the edited files and the selected checks. Earlier attempts stay in history." :
        "Inspect the diff before approving checks. The snapshot stays unchanged."}</p>
      {profile.ambiguous ? <Notice tone="warning">These edits span multiple projects. Review one project at a time so each check covers its files.</Notice> :
        !!changes.length && <small>Working directory · <code>{profile.directory === "." ? "Repository root" : profile.directory}</code></small>}
      {checkWarnings(changes.map(item => item.path), selectedChecks).map(text =>
        <Notice key={text} tone="warning">{text}</Notice>)}
      {revision?.hash && !sameChecks(revision.commands, selectedChecks) &&
        <Notice tone="warning">Previous checks · {revision.commands.join(", ")}. The revised plan needs fresh approval.</Notice>}
      <ReviewChecks values={selectedChecks} disabled={action.pending} change={values =>
        update({ command: values[0], additional: values.slice(1), explicitCommand: true })} />
      {!profile.ambiguous && <PackageScripts commands={selectedChecks} info={packagePreview(files, changes, profile.directory, selectedChecks)} />}
      <div className="proposal-form">
        {!revision && <input placeholder={"Review edits in " + repo.name} aria-label="Change title" maxLength={180} value={buffer.title}
          disabled={action.pending} onChange={e => update({ title: e.target.value })} />}
        <Button icon={ArrowRight} variant="primary" loading={action.pending} disabled={!validChecks(selectedChecks) || !changes.length || offline || unchanged || !!oversize || profile.ambiguous}
          onClick={propose}>Review edits</Button>
      </div>
      <ErrorBox error={action.error} />
    </section>}
  </>;
}

function AddFile({ paths, add, close }: { paths: SourceFile[]; add: (name: string) => void; close: () => void }) {
  const [name, setName] = useState("");
  const key = name.toLowerCase();
  const conflict = paths.some(({ path }) => {
    const other = path.toLowerCase();
    return key === other || key.startsWith(other + "/") || other.startsWith(key + "/");
  });
  const error = !name ? "" : conflict ? "There is already a file or folder at that path." :
    !supportedPath(name) ? "Choose a visible source file inside this snapshot." : "";
  return <Dialog title="New file" close={close}>
    <form className="new-file" onSubmit={e => { e.preventDefault(); if (name && !error) add(name); }}>
      <label className="field">Relative path
        <input data-autofocus placeholder="tests/test_window.py" value={name} maxLength={240} spellCheck={false}
          onChange={e => setName(e.target.value)} />
      </label>
      {error ? <ErrorBox error={error} /> : <p>The file will be part of this proposal. Your original source stays unchanged.</p>}
      <div className="actions end"><Button onClick={close}>Cancel</Button>
        <Button type="submit" icon={FilePlus2} variant="primary" disabled={!name || !!error}>Add file</Button></div>
    </form>
  </Dialog>;
}
