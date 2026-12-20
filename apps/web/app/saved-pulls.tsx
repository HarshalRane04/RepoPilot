import { useState } from "react";
import { useSWRConfig } from "swr";
import {
  ArrowLeft, ArrowRight, CheckCheck, ChevronRight, ExternalLink, FileDiff, GitMerge, GitPullRequest,
  GitPullRequestClosed, GitPullRequestDraft, Github, Lock, MessageSquare, RefreshCw, Search, Trash2,
} from "lucide-react";
import { post, request } from "../lib/http";
import { useAction, useClock, useResource, useWorkspace } from "./data";
import { can, formatDate, go, plain } from "./lib/workspace";
import {
  currentNotes, feedback, fileDiff, pullDrafts, pullFromInput, pullStatus, savedLink, snapshotChecks,
  type PullDetail, type PullProgress, type ReadingList,
} from "./lib/pulls";
import { FileReview, useReviewNotes, type ReviewChange } from "./work/file-review";
import { Badge, Button, CopyButton, Dialog, Empty, ErrorBox, IconButton, Loading, Notice, Relative } from "./components/ui";

const listPath = "/saved-pulls";
const savedHome = "#pull-requests?list=saved";
const states = { open: GitPullRequest, closed: GitPullRequestClosed, merged: GitMerge, draft: GitPullRequestDraft } as const;
const tones = { open: "positive", closed: "danger", merged: "accent", draft: "muted" } as const;

export function OpenPR({ close, initial, onOpened }: { close: () => void; initial: string; onOpened?: () => void }) {
  const { data, notify } = useWorkspace();
  const { mutate } = useSWRConfig();
  const [url, setUrl] = useState(initial);
  const [access, setAccess] = useState("public");
  const action = useAction();
  return <Dialog title="Open a GitHub pull request" close={() => { if (!action.pending) close(); }}>
    <form className="open-pull" onSubmit={e => {
      e.preventDefault();
      void action.run(async () => {
        const target = pullFromInput(url) || url.trim().split(/[?#]/)[0];
        const result = await post<{ id: string; existing: boolean }>(listPath, { url: target, access });
        if (target === initial) onOpened?.();
        void mutate(listPath);
        go(savedLink(result.id));
        close();
        notify(result.existing ? "Opened your saved snapshot. Refresh to check for updates." : "Saved a read-only snapshot.");
      });
    }}>
      <label>Pull request URL<input type="url" data-autofocus value={url} placeholder="https://github.com/owner/repo/pull/123"
        disabled={action.pending} onChange={e => setUrl(e.target.value)} maxLength={1024} required /></label>
      {can(data.user.role, "admin") && <label>Read access
        <select value={access} disabled={action.pending} onChange={e => setAccess(e.target.value)}>
          <option value="public">Public · No credentials</option>
          <option value="installation">Connected repository · Verified GitHub App</option>
        </select>
      </label>}
      <p>{access === "public" ? "Reads a public PR on GitHub.com." :
        "Uses a read token for this repository from the verified GitHub App."} This installation saves a copy of file changes,
        checks and your personal notes until you remove it. No code runs or comments are posted.</p>
      <small>Up to 300 files. Large or binary changes may need review on GitHub.</small>
      <ErrorBox error={action.error} />
      <div className="actions end"><Button type="button" disabled={action.pending} onClick={close}>Cancel</Button>
        <Button type="submit" icon={Github} variant="primary" loading={action.pending} disabled={!url.trim()}>
          {action.pending ? "Reading PR…" : "Open and save"}
        </Button>
      </div>
    </form>
  </Dialog>;
}

export function SavedList({ list }: { list: ReturnType<typeof useResource<ReadingList>> }) {
  // Public snapshots can belong to repositories absent from the local task
  // registry. Scope this list to its own repositories, never the active task.
  const [project, setProject] = useState("");
  const [query, setQuery] = useState("");
  const [filter, setFilter] = useState("all");
  const now = useClock();
  const { data, error, mutate } = list;
  if (error) return <ErrorBox error={error} retry={() => mutate()} />;
  if (!data) return <Loading />;
  const projects = [...new Set(data.items.map(row => row.repository))].sort();
  const rows = data.items.filter(row => (!project || row.repository === project) &&
    (filter === "all" || (filter === "unread" ? row.viewed_count < row.file_count :
      filter === "failed" ? row.failed : ["open", "draft"].includes(row.state))) &&
    [row.title, row.author, row.repository, "#" + row.number, row.head].join(" ").toLowerCase().includes(query.trim().toLowerCase()));
  if (!data.items.length) return <Empty title="No saved pull requests" icon={GitPullRequest}>
    Choose Open GitHub PR to review existing work. Return here to resume at the first unviewed file.
  </Empty>;
  return <>
    <div className="filter-line">
      <div className="filters" role="group" aria-label="Saved pull requests">
        {Object.entries({ all: "All", unread: "Unviewed files", open: "Open", failed: "Failed checks" }).map(([value, label]) =>
          <button key={value} aria-pressed={filter === value} onClick={() => setFilter(value)}>{label}</button>)}
      </div>
      <div className="filter-actions saved-filters">
        {(projects.length > 1 || project) && <select aria-label="Saved GitHub repository" value={project}
          onChange={e => setProject(e.target.value)}>
          <option value="">All repositories</option>
          {project && !projects.includes(project) && <option disabled>{project}</option>}
          {projects.map(name => <option key={name}>{name}</option>)}
        </select>}
        <label className="input-icon"><Search size={14} /><input type="search" placeholder="PR, repo, author or SHA"
          aria-label="Search saved PRs" value={query} onChange={e => setQuery(e.target.value)} /></label>
      </div>
    </div>
    {rows.map(row => {
      const State = states[row.state];
      const check = snapshotChecks(row);
      return <article className="saved-row" key={row.id}>
        <a className="review-name" href={savedLink(row.id)}>
          <State size={17} className={`ink ${tones[row.state]}`} />
          <span className="identity">
            <strong>{row.title}</strong>
            <small><code>{row.repository}#{row.number}</code><span>{row.author}</span>
              {row.access === "installation" && <Lock size={12} aria-label="Connected repository" />}
              <Badge tone={tones[row.state]}>{plain(row.state)}</Badge>
              {!!row.missing_diffs && <span className="ink warning">{row.missing_diffs} missing {row.missing_diffs === 1 ? "diff" : "diffs"}</span>}
              {!!row.masked_diffs && <span className="ink warning">Masked content</span>}
            </small>
          </span>
        </a>
        <a className="diff-counts" href={savedLink(row.id)}>
          <span><code className="positive ink">+{row.additions}</code> <code className="danger ink">−{row.deletions}</code></span>
          <small>{row.viewed_count}/{row.file_count} viewed</small>
        </a>
        <a href={savedLink(row.id, "checks")} className={`inline ink ${check.tone}`}>
          <i className="dot" />{check.label}
        </a>
        <small>Saved <Relative date={row.fetched_at} now={now} /></small>
        <ChevronRight size={15} />
      </article>;
    })}
    {!rows.length && <Empty title="No matching PRs" icon={Search} action={<Button onClick={() => {
      setFilter("all"); setQuery(""); setProject("");
    }}>Clear filters</Button>}>Try a different search, state or repository.</Empty>}
    <p className="quiet small pull-foot">Your snapshots · {data.items.length} of {data.limit} saved. Open a PR to refresh it from GitHub.</p>
  </>;
}

export function SavedPR({ id }: { id: string }) {
  const valid = /^[a-f0-9-]{36}$/i.test(id);
  const path = listPath + "/" + id;
  const remote = useResource<PullDetail>(valid ? path : null, { revalidateOnFocus: false, revalidateOnReconnect: false });
  const pull = remote.data;
  if (!valid || remote.error) return <div className="page">
    <a href={savedHome} className="text-link">Back to saved PRs</a>
    <ErrorBox error={remote.error || "Invalid saved PR link."} retry={valid ? () => remote.mutate() : undefined} />
  </div>;
  if (!pull) return <Loading />;
  return <Snapshot key={pull.id + pull.head + pull.base} path={path} pull={pull} />;
}

function Snapshot({ pull, path }: { pull: PullDetail; path: string }) {
  const { data, route, notify } = useWorkspace();
  const action = useAction();
  const { mutate } = useSWRConfig();
  const [confirm, setConfirm] = useState(false);
  const section = route.params.get("section");
  const show = section === "checks" || section === "notes" ? section : "changes";
  const notes = useReviewNotes(pullDrafts(data.user.username, pull));
  const dirty = notes.dirty.length > 0;
  const State = states[pull.state];
  const now = useClock();
  const checks = snapshotChecks(pull);
  const dirtyLink = savedLink(pull.id);
  function update(file: string, change: ReviewChange) {
    void action.run(async () => {
      const progress = await request<PullProgress>(path, {
        method: "PATCH", body: { path: file, version: pull.version, ...change },
      });
      await mutate<PullDetail>(path, last => last && last.version === pull.version ?
        { ...last, ...progress, viewed_count: progress.viewed.length } : last, { revalidate: false });
      void mutate(listPath);
      if (change.note !== undefined) notes.saved(file, change.note, progress.notes.find(note => note.path === file)?.text || "");
    });
  }
  function refresh() {
    if (dirty) return;
    void action.run(async () => {
      const updated = await post<PullDetail>(path + "/refresh", { version: pull.version });
      await mutate(path, updated, { revalidate: false });
      void mutate(listPath);
      notify(pull.head === updated.head && pull.base === updated.base ? "Checks refreshed. Same revision." :
        `Revision updated. ${updated.changed} new or changed, ${updated.removed.length} removed.`);
    });
  }
  function remove() {
    void action.run(async () => {
      await request(path + "?version=" + pull.version, { method: "DELETE" });
      for (const file of pull.files) notes.edit(file.path, null);
      go(savedHome);
      void mutate(listPath);
      await mutate(path, undefined, { revalidate: false });
      notify("Removed the saved PR and notes.");
    });
  }
  return <div className="page workbench saved-pr">
    <div className="task-path">
      <a href={savedHome}><ArrowLeft size={14} />Saved PRs</a><span>/</span>
      <code>{pull.repository}#{pull.number}</code>
      <Badge tone={tones[pull.state]}><State size={13} />{plain(pull.state)}</Badge>
      <div className="flex-spacer" />
      <a href={pull.url} target="_blank" rel="noreferrer">GitHub <ExternalLink size={13} /></a>
      <IconButton label="Remove saved PR" icon={Trash2} disabled={action.pending} onClick={() => setConfirm(true)} />
    </div>
    <div className="work-title"><h1>{pull.title}</h1></div>
    <div className="pull-context">
    <div className="pull-source">
      <strong>{pull.author}</strong>
      <code title={pull.head}>{pull.head_ref} · {pull.head.slice(0, 8)}</code>
      <ArrowRight size={14} aria-label="into" /><code title={pull.base}>{pull.base_ref}</code>
    </div>
    <details className="pull-description">
      <summary><ChevronRight size={14} />PR description</summary>
      {pull.description == null ? <p>Refresh this snapshot to read the description.</p> :
        pull.description ? <div><p className="pre-wrap" dir="auto">{pull.description}</p>
          {pull.description_truncated && <a className="text-link" href={pull.url} target="_blank" rel="noreferrer">
            Read the full description on GitHub <ExternalLink size={13} /></a>}</div> : <p>No description provided.</p>}
    </details>
    </div>
    <div className="snapshot-meta">
      <Github size={14} />Read-only · {pull.access === "installation" ? "GitHub App" : "Public"}
      <Relative date={pull.fetched_at} now={now} />
      <Button icon={RefreshCw} aria-label="Refresh from GitHub" title="Refresh from GitHub" variant="ghost"
        disabled={dirty || action.pending} onClick={refresh}>Refresh</Button>
    </div>
    {action.pending && !confirm && <div className="saving" role="status">Updating snapshot…</div>}
    {dirty && <Notice tone="warning">Save or discard your edits before refreshing.{" "}
      {show !== "changes" && <a className="text-link" href={dirtyLink}>Go to changes</a>}</Notice>}
    {!confirm && <ErrorBox error={action.error} retry={() => { action.clear(); return mutate(path); }} />}
    <nav className="tabs" aria-label="Saved PR sections">
      <a href={savedLink(pull.id)} aria-current={show === "changes" ? "page" : undefined}>
        <FileDiff size={15} />Changes<span>{pull.file_count}</span>
      </a>
      <a href={savedLink(pull.id, "checks")} aria-current={show === "checks" ? "page" : undefined}>
        <CheckCheck size={15} />Checks<span className={`ink ${checks.tone}`}>{pull.check_count}</span>
      </a>
      <a href={savedLink(pull.id, "notes")} aria-current={show === "notes" ? "page" : undefined}>
        <MessageSquare size={15} />Notes<span>{pull.notes.length}</span>
      </a>
    </nav>
    {show === "checks" ? <PullChecks pull={pull} /> :
      show === "notes" ? <PullNotes pull={pull} clear={file => update(file, { note: "" })} disabled={dirty || action.pending} /> :
        <div className="changes">
          <div className="review-summary">
            <strong>{pull.file_count} {pull.file_count === 1 ? "file" : "files"}</strong>
            <code className="positive ink">+{pull.additions}</code><code className="danger ink">−{pull.deletions}</code>
            <a href={savedLink(pull.id, "checks")} className={`inline ink ${checks.tone}`}><i className="dot" />{checks.label}</a>
            <div className="flex-spacer" /><CopyButton compact value={pull.url} label="Copy PR link" />
          </div>
          {pull.previous_head && <details className="pull-delta">
            <summary>Since <code>{pull.previous_head.slice(0, 8)}</code> · {pull.changed} new or updated · {pull.removed.length} removed</summary>
            <p>Viewed marks stay on unchanged files. Notes on earlier versions are labeled in Notes.</p>
            {pull.removed.map(file => <div key={file}>Removed <code>{file}</code></div>)}
          </details>}
          {!!pull.file_count ? <FileReview files={pull.files} viewed={pull.viewed} editable pending={action.pending}
            initialPath={route.params.get("file")} sessionId={data.user.username + "." + pull.id + "." + pull.head + "." + pull.base}
            notes={notes} update={update} filePatch={fileDiff}
            staleNote={file => pull.notes.some(n => n.path === file.path && n.fingerprint !== file.fingerprint)}
            fileHint={file => {
              const note = pull.notes.find(n => n.path === file.path);
              return <>
                {(file.previous || file.status !== "modified") &&
                  <div className="file-info">{plain(file.status)}{file.previous && <> from <code>{file.previous}</code></>}</div>}
                {file.warning && <Notice tone="warning">{file.warning} <a className="text-link" href={pull.url + "/files"}
                  target="_blank" rel="noreferrer">Open original</a></Notice>}
                {note && note.fingerprint !== file.fingerprint && <Notice tone="warning">
                  Your note belongs to an earlier version. Edit and save to attach it here.
                </Notice>}
              </>;
            }}
            treeFoot={<><span>Head <code>{pull.head.slice(0, 8)}</code></span><CopyButton compact value={pull.head} label="Copy commit SHA" /></>}>
            <small>{pull.viewed.length === pull.file_count ? "All files marked viewed · No approval sent" : "Personal progress"}</small>
          </FileReview> : <Empty title="No changed files">This revision has no files to review.</Empty>}
        </div>}
    {confirm && <Dialog title="Remove this saved PR?" close={() => { if (!action.pending) setConfirm(false); }}>
      <p>This removes your saved snapshot, viewed files and notes for {pull.repository}#{pull.number}.
        The pull request on GitHub stays unchanged.</p>
      <ErrorBox error={action.error} />
      <div className="actions end">
        <Button disabled={action.pending} onClick={() => setConfirm(false)}>Cancel</Button>
        <Button variant="danger" loading={action.pending} onClick={remove}>Remove snapshot and notes</Button>
      </div>
    </Dialog>}
  </div>;
}

function PullChecks({ pull }: { pull: PullDetail }) {
  const summary = snapshotChecks(pull);
  const priority = { danger: 0, info: 1, muted: 2, positive: 3, accent: 4, warning: 5 };
  const checks = pull.checks.map(check => ({ ...check, result: pullStatus(check.status) }))
    .sort((a, b) => priority[a.result.tone] - priority[b.result.tone]);
  return <section className="pull-checks">
    <div className="review-summary">
      <Badge tone={summary.tone}>{summary.label}</Badge>
      <code>{pull.head.slice(0, 9)}</code>
      <small>{formatDate(pull.fetched_at)}</small>
      <div className="flex-spacer" />
      <a className="text-link" href={pull.url + "/checks"} target="_blank" rel="noreferrer">View on GitHub <ExternalLink size={13} /></a>
    </div>
    <p>Results for the saved head commit only. Branch protection and merge eligibility are separate.</p>
    {pull.warnings.map(message => <Notice key={message} tone="warning">{message}</Notice>)}
    {checks.map((check, i) => <div className="pull-check" key={i}>
      <Badge dot tone={check.result.tone}>{check.result.label}</Badge><span>{check.name}</span>
      {check.run_id ? <a href={pull.url + "/checks?check_run_id=" + check.run_id}
        target="_blank" rel="noreferrer" className="inline">Check run <ExternalLink size={12} /></a> : <small>Commit status</small>}
    </div>)}
  </section>;
}

function PullNotes({ pull, clear, disabled }: { pull: PullDetail; clear: (path: string) => void; disabled: boolean }) {
  const current = currentNotes(pull);
  const [deleting, setDeleting] = useState<string | null>(null);
  const files = new Set(pull.files.map(file => file.path));
  if (!pull.notes.length) return <Empty icon={MessageSquare} title="No saved notes">
    Add a note below a file’s diff. It stays in this RepoPilot workspace.
  </Empty>;
  return <section className="pull-notes">
    <div className="spread">
      <small>Copy includes saved notes on the current files. You decide where to share them.</small>
      {!!current.length && <CopyButton label="Copy current notes" value={feedback(pull)} />}
    </div>
    {pull.notes.map(note => <article key={note.path}>
      <div className="actions">
        {files.has(note.path) ? <a className="text-link" href={savedLink(pull.id) + "&file=" + encodeURIComponent(note.path)}>
          <code>{note.path}</code><ChevronRight size={14} />
        </a> : <code>{note.path}</code>}
        {!current.includes(note) && <Badge tone="warning">Earlier version · {note.head.slice(0, 8)}</Badge>}
        <div className="flex-spacer" />
        <IconButton label={`Delete note on ${note.path}`} icon={Trash2} disabled={disabled} onClick={() => setDeleting(note.path)} />
      </div>
      <p className="pre-wrap">{note.text}</p>
    </article>)}
    {deleting && <Dialog title="Delete this review note?" close={() => setDeleting(null)}>
      <p>The saved note on <code>{deleting}</code> will be removed from RepoPilot.</p>
      <div className="actions end">
        <Button onClick={() => setDeleting(null)}>Keep note</Button>
        <Button variant="danger" disabled={disabled} onClick={() => { clear(deleting); setDeleting(null); }}>Delete note</Button>
      </div>
    </Dialog>}
  </section>;
}
