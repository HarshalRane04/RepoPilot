import { GitHubPicker } from "./components/github-picker";
import { useState } from "react";
import { ArrowRight, Box, ChevronRight, FileCode2, FolderGit2, Github, Plus, RefreshCw, Search, SearchCode, Upload } from "lucide-react";
import type { RepositoryResponse, SourceContext, SourceFile } from "../lib/api";
import { post, publicApiBaseUrl, request } from "../lib/http";
import { draftLink } from "./lib/drafts";
import { connectedCommand } from "./lib/handoff";
import { useAction, useClock, useQueue, useResource, useWorkspace } from "./data";
import { can, canPlan, formatDate, go, linkToTask, repositoryName } from "./lib/workspace";
import { Badge, Button, CopyButton, Dialog, Empty, ErrorBox, Loading, Notice, Pager, Relative, Status, Title } from "./components/ui";
import { DownloadFile } from "./components/download";
import { SourceResults } from "./components/context";
import { latestRepositoryIndexTimestamp } from "./lib/operator-console-state";
import { editorKey, restoreEdits, sourceLink, sourceRef } from "./lib/source";
import { SnapshotEditor } from "./snapshot-editor";

function countLabel(count: number | undefined | null, name: string) {
  return (count ?? 0) + " " + name + (count === 1 ? "" : "s");
}

function SourceLabel({ repo }: { repo: RepositoryResponse }) {
  return <Badge>{repo.is_sample ? "Sample" : repo.worktree_count ? "Working copy" : repo.snapshot ? "Snapshot" : repo.acquirable ? "GitHub App" :
    repo.source_mode === "local" ? "Local" : "OAuth"}</Badge>;
}

function IndexStatus({ repo }: { repo: RepositoryResponse }) {
  return <Badge tone={canPlan(repo) ? "positive" : "warning"} dot>
    {repo.index_stale ? "Reindex" : canPlan(repo) ? "Indexed" : "No source"}
  </Badge>;
}

function ImportButton() {
  const { data, open } = useWorkspace();
  return !data.runtime.local_blocker && can(data.user.role, "admin") ?
    <Button variant="primary" icon={Upload} onClick={() => open("import")}>Import code</Button> : null;
}

export default function Repositories() {
  const { route } = useWorkspace();
  if (route.view === "repository-detail") return route.entityId ? <Repository id={route.entityId} /> :
    <Empty title="Choose a repository" action={<a href="#repositories" className="btn">Repositories</a>} />;
  return <RepositoryList />;
}

function RepositoryList() {
  const { data, refresh, setScope, route } = useWorkspace();
  const [query, search] = useState("");
  const [mode, setMode] = useState("all");
  const now = useClock();
  const sample = useAction();
  const lastIndexed = latestRepositoryIndexTimestamp(data.repositories);
  const filtered = data.repositories.filter(r =>
    (mode === "all" || (mode === "local" ? r.source_mode === "local" : r.source_mode !== "local")) &&
    repositoryName(r).toLowerCase().includes(query.trim().toLowerCase()));
  const canImport = !data.runtime.local_blocker && can(data.user.role, "admin");
  return <div className="page repos">
    <Title title="Repositories" description={lastIndexed ? `Last indexed ${formatDate(lastIndexed)}` : "Select a source revision for planning, checks and review."}
      actions={<><GitHubPicker /><ImportButton /></>} />
    {route.params.get("github") === "connected" && <Notice tone="positive">Signed in. Check GitHub App access before fetching source.</Notice>}
    {data.runtime.local_blocker && <p className="quiet">{data.runtime.local_blocker}</p>}
    <div className="filter-line">
      <div className="filters" role="group" aria-label="Repository source">
        {["all", "local", "github"].map((m, i) => <button key={m} aria-pressed={m === mode}
          onClick={() => setMode(m)}>{["All", "Local", "GitHub"][i]}</button>)}
      </div>
      <label className="input-icon"><Search size={14} /><input type="search" value={query} placeholder="Find repository…"
        aria-label="Find repository" onChange={e => search(e.target.value)} /></label>
    </div>
    {!filtered.length && <Empty title={data.repositories.length ? "No matching repositories" : "Start with a codebase"} icon={FolderGit2}>
      {data.repositories.length ? "Try a different filter." : "Import trusted source or connect a GitHub App to fetch a repository."}
    </Empty>}
    {filtered.map(repo => <article key={repo.id} className="repo-row">
      <a className="repo-primary" href={"#repositories/" + repo.id}>
        {repo.source_mode === "local" ? <FolderGit2 size={18} /> : <Github size={18} />}
        <span className="identity"><strong>{repositoryName(repo)}</strong>
          <small><span>{repo.language || repo.default_branch}</span><code>{repo.last_indexed_sha?.slice(0, 9)}</code>
            {repo.indexed_at && <Relative now={now} date={repo.indexed_at} />}</small>
        </span>
      </a>
      <SourceLabel repo={repo} /><IndexStatus repo={repo} />
      <span className="quiet">{countLabel(repo.indexed_file_count, "file")}</span>
      <a className="text-link" href="#issues" onClick={() => setScope(repo.id)}>{countLabel(repo.issue_count, "task")}</a>
      <a className="btn ghost" href={"#repositories/" + repo.id}>Open <ChevronRight size={14} /></a>
    </article>)}
    {canImport && <Button variant="ghost" icon={Box} loading={sample.pending} onClick={() => sample.run(async () => {
      const result = await post<{ repository_id: string }>("/local/sample");
      await refresh();
      go("repositories/" + result.repository_id);
    })}>Open Python sample</Button>}
    <ErrorBox error={sample.error} />
  </div>;
}

function Repository({ id }: { id: string }) {
  const api = useResource<RepositoryResponse>(`/repos/${encodeURIComponent(id)}`);
  const { data, refresh, notify, setScope, route } = useWorkspace();
  const repo = api.data;
  const [query, search] = useState("");
  const [context, show] = useState<SourceContext>();
  const [fetching, confirm] = useState(false);
  const [checkout, review] = useState(false);
  const acquisition = useAction();
  const [ref, changeRef] = useState("");
  const [offset, change] = useState(0);
  const tab = route.params.get("tab") === "files" ? "files" : "overview";
  const action = useAction();
  const results = useQueue("all", "", repo, offset, 10);
  const files = useResource<{ files: SourceFile[] }>(repo?.snapshot && tab === "files" ? `/local/${repo.id}/files` : null, { revalidateOnFocus: false });
  if (!repo) return api.error ? <div className="page"><ErrorBox error={api.error} retry={() => api.mutate()} /></div> : <Loading />;
  const ready = canPlan(repo);
  const draft = repo.snapshot && tab === "overview" && repo.index_id ? restoreEdits(editorKey(data.user.username, repo.index_id)) : null;
  const canWrite = can(data.user.role, "write");
  const acquire = () => acquisition.run(async () => {
    confirm(false);
    await request(`/repos/${repo.id}/acquire`, { method: "POST", body: { ref: ref.trim() || null }, timeout: 600_000 });
    show(undefined);
    await refresh(`/repos/${id}`);
    notify("Acquired and indexed source.");
  });
  return <div className="page repo-detail">
    <Title title={repositoryName(repo)} actions={<>
      {repo.acquirable && canWrite && <Button icon={RefreshCw} loading={acquisition.pending} onClick={() => confirm(true)}>
        {ready ? "Refresh source" : "Fetch & index"}</Button>}
      {repo.snapshot && <DownloadFile label="Original source" filename={repo.name + "-base.zip"} path={`/local/${repo.id}/source.zip`} />}
      {repo.acquirable && ready && data.runtime.environment === "local" && data.user.role === "owner" &&
        !data.user.github_user_id && <Button icon={FolderGit2} disabled={acquisition.pending}
          onClick={() => review(true)}>Review checkout</Button>}
      {ready && canWrite && <a className="btn primary" href={draftLink(repo.id)}><Plus size={15} />New task</a>}
    </>} />
    <div className="repo-info">
      <SourceLabel repo={repo} /><IndexStatus repo={repo} />
      <code>{repo.default_branch}</code>
      <code title={repo.last_indexed_sha || ""}>{repo.last_indexed_sha?.slice(0, 10)}</code>
      <span>{repo.language}</span><span>{countLabel(repo.indexed_file_count, "file")}</span><span>{countLabel(repo.test_file_count, "test file")}</span>
    </div>
    <ErrorBox error={api.error || acquisition.error || action.error} />
    {checkout && <ConnectedCheckout repo={repo} close={() => review(false)} />}
    {acquisition.pending ? <Notice tone="info"><span role="status">Downloading and indexing <strong>{ref.trim() || repo.default_branch}</strong> from GitHub.
      Larger repositories can take several minutes.</span></Notice> :
      !ready && repo.acquirable && canWrite && <Notice>Fetch <code>{repo.default_branch}</code> or select another revision to search code,
        start a task or review a change from your checkout.</Notice>}
    {!ready && !repo.acquirable && <Notice tone="warning" action={repo.source_mode === "local" ? <ImportButton /> :
      <a className="btn" href="#settings/github">GitHub settings</a>}>
      {repo.source_mode === "local" ? "This entry has no usable index. Import a fresh copy to work on code." :
        "GitHub sign-in provides discovery. Connect the GitHub App to fetch and index source."}
    </Notice>}
    {repo.snapshot && <div className="filters repository-tabs" role="group" aria-label="Repository views">
      <a aria-current={tab === "overview" ? "page" : undefined} href={"#repositories/" + repo.id}>Overview</a>
      <a aria-current={tab === "files" ? "page" : undefined} href={sourceLink(repo.id)}><FileCode2 size={14} />Files & edits</a>
    </div>}
    {draft && <Notice tone="info" action={<a className="btn" href={sourceLink(repo.id)}>Resume draft</a>}>
      <strong>{draft.title || "Saved edits"}</strong> · {countLabel(Object.keys(draft.edits).length, "file")} · Saved in this tab
    </Notice>}
    {tab === "files" && repo.snapshot ? <>
      <ErrorBox error={files.error} retry={() => files.mutate()} />
      {files.data ? <SnapshotEditor key={route.hash} repo={repo} files={files.data.files} initialRef={sourceRef(route.params)} /> : !files.error && <Loading />}
    </> : <div className="split-detail">
      <article className="plan-content">
        {ready && <section>
          <h2>Find source</h2>
          <form className="context-form" onSubmit={e => {
            e.preventDefault();
            if (!query.trim()) return;
            action.run(async () => {
              show(await post<SourceContext>(`/repos/${repo.indexed_repository_id || repo.id}/context`, { query }));
            });
          }}>
            <input maxLength={600} aria-label="Search indexed source" placeholder="File path, symbol or question…" value={query}
              onChange={e => { search(e.target.value); show(undefined); }} disabled={action.pending} />
            <Button type="submit" loading={action.pending} disabled={!query.trim()} icon={SearchCode}>Search</Button>
          </form>
          {context && <SourceResults context={context} openFirst snapshot={repo.snapshot ? repo.id : undefined} />}
        </section>}
        {repo.snapshot && <a className="callout-link" href={sourceLink(repo.id)}>
          <FileCode2 size={16} />Browse files or propose an edit <ArrowRight size={15} />
        </a>}
        <section>
          <header><h2>Repository tasks</h2>
            <a href="#issues" className="text-link" onClick={() => setScope(repo.id)}>Open inbox <ArrowRight size={14} /></a></header>
          <ErrorBox error={results.error} retry={() => results.mutate()} />
          {results.data?.items.map(t => <a key={t.id} href={linkToTask(t)} className="repo-task"><span>{t.title}</span><Status status={t.status} /></a>)}
          {results.data && !results.data.items.length && <p className="quiet">No tasks for this source yet.</p>}
          {results.data && <Pager {...results.data} change={change} />}
        </section>
      </article>
      <aside className="plan-side">
        <section><h3>Source index</h3>
          <dl className="details-list">
            <div><dt>Indexed</dt><dd>{formatDate(repo.indexed_at)}</dd></div>
            <div><dt>Chunks</dt><dd>{repo.code_chunk_count ?? 0}</dd></div>
            <div><dt>Chunker</dt><dd>{repo.chunker_version || "—"}</dd></div>
            <div><dt>Embeddings</dt><dd>{repo.embedding_model || "—"}</dd></div>
            <div><dt>Fingerprint</dt><dd><code>{repo.content_fingerprint || "—"}</code></dd></div>
          </dl>
          {repo.git_links && <details><summary>{countLabel(Object.keys(repo.git_links).length, "read-only Git helper")}</summary>
            {Object.entries(repo.git_links).map(([name, target]) => <p key={name}><code>{name} ← {target}</code></p>)}
          </details>}
          {!!repo.omitted_config_count && <p className="warning ink">{countLabel(repo.omitted_config_count, "config file")} excluded · test selection may differ</p>}
          {!!repo.worktree_count && <p>Includes {countLabel(repo.worktree_count, "local change")} on top of <code>{repo.base_sha?.slice(0, 10)}</code>.</p>}
          <p className="quiet">{repo.snapshot ? (repo.base_sha && !repo.worktree_count && !repo.git_links ? "Base commit" : "Snapshot digest") : "Indexed commit"}</p>
          <code>{repo.last_indexed_sha || "—"}</code>
        </section>
        {repo.snapshot && <p className="quiet">This is a fixed snapshot. Import a fresh copy to change the base. Local edits run on a separate copy.</p>}
      </aside>
    </div>}
    {fetching && <Dialog title="Fetch GitHub source?" close={() => confirm(false)}>
      <p>Download source from {repositoryName(repo)} with the configured GitHub App. A new index may require new plans for existing work.</p>
      <label className="field">Branch or revision<input value={ref} onChange={e => changeRef(e.target.value)} placeholder={repo.default_branch} /></label>
      <div className="actions end"><Button onClick={() => confirm(false)}>Cancel</Button>
        <Button variant="primary" onClick={acquire}>Fetch & index</Button></div>
    </Dialog>}
  </div>;
}

function ConnectedCheckout({ repo, close }: { repo: RepositoryResponse; close: () => void }) {
  const [staged, setStaged] = useState(false);
  const [focused, setFocused] = useState(false);
  const command = connectedCommand(repo.id, publicApiBaseUrl(), window.location.origin, staged, focused);
  return <Dialog title="Review changes from Git" close={close}>
    <p>Start at <strong>{repositoryName(repo)}</strong> on <code>{repo.last_indexed_sha?.slice(0, 10)}</code>. RepoPilot verifies your base and replays only the files you select on a separate copy.</p>
    <div className="segments" role="group" aria-label="Checkout source">
      <button aria-pressed={!staged} onClick={() => setStaged(false)}>Working tree</button>
      <button aria-pressed={staged} onClick={() => setStaged(true)}>Staged</button>
    </div>
    <label className="inline"><input type="checkbox" checked={focused} onChange={e => setFocused(e.target.checked)} />
      Run only changed Python tests from the repository root</label>
    {command ? <>
      <div className="spread"><strong>Preview locally</strong><CopyButton value={command} label="Copy command" /></div>
      <pre>{command}</pre>
      <p>Run this from the RepoPilot folder. Replace <code>/path/to/repo</code> with the Git root.
        {staged ? " Later unstaged edits stay out." : <> Use <code>--with-untracked PATH</code> for a new file.</>}</p>
      <p>Check for private data, then add <code>--send</code> to submit up to five files and their base hashes for approval. Running checks and publishing a draft are separate decisions.</p>
    </> : <Notice tone="warning">Open the workspace on localhost to connect a checkout.</Notice>}
  </Dialog>;
}
