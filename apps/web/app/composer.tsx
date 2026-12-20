import dynamic from "next/dynamic";
import { ArrowUp, ArrowUpRight, Box, ChevronDown, CircleHelp, FolderGit2, Github, GitPullRequest, Link2, Paperclip, SearchCode, SquarePen, Upload, X } from "lucide-react";
import { useRef, useState } from "react";
import type { PromptSubmitResponse, SnapshotResult, SourceContext } from "../lib/api";
import { post } from "../lib/http";
import { useAction, useWorkspace } from "./data";
import { can, canPlan, go, readValue, repositoryFor, repositoryName, repositoryLabel, storeValue } from "./lib/workspace";
import { pullFromInput } from "./lib/pulls";
import { clearOpenedPull, deriveTitle, draftKey, emptyDraft, hasDraft, loadDraft, saveDraft, type Draft } from "./lib/drafts";
import { mergeReport, reportCandidate, type Report } from "./lib/reports";
import { ReportLink } from "./components/report-link";
import { Badge, Button, Empty, ErrorBox, IconButton, Loading, Notice } from "./components/ui";
import { SourceResults } from "./components/context";

const ReportDialog = dynamic(() => import("./report-dialog"), { loading: () => <Loading>Opening source…</Loading> });

export function Composer({ first = false }: { first?: boolean }) {
  const { data, route, scope, open, notify, refresh, offline } = useWorkspace();
  const { repositories, runtime, user } = data;
  const lastKey = "pilot.composer." + encodeURIComponent(user.username);
  const ready = repositories.filter(canPlan);
  const unassigned = draftKey(user.username, "");
  const [repoId, setRepo] = useState(() => {
    if (!route.params.has("repo") && hasDraft(loadDraft(unassigned))) return "";
    const candidate = route.params.get("repo") ?? scope?.id ?? readValue(lastKey, true);
    return repositoryFor(repositories, candidate)?.id ?? (ready.length === 1 && !candidate ? ready[0].id : "");
  });
  const repo = repositoryFor(repositories, repoId);
  const key = draftKey(user.username, repoId);
  const [draft, setDraft] = useState(() => loadDraft(key));
  const [saved, setSaved] = useState(true);
  const [previous, setPrevious] = useState<{ draft: Draft; name: string } | null>(() => {
    if (!repoId || hasDraft(draft)) return null;
    const floating = loadDraft(unassigned);
    return hasDraft(floating) ? { draft: floating, name: "before repository selection" } : null;
  });
  const [context, setContext] = useState<SourceContext | null>(null);
  const hint = route.params.get("attach");
  const [attaching, setAttaching] = useState(!!hint && !draft.referenceUrl);
  const [showHelp, setShowHelp] = useState(false);
  const [autoPlan, setAutoPlan] = useState(true);
  const text = useRef<HTMLTextAreaElement>(null);
  const action = useAction();
  const preview = useAction();
  const sample = useAction();
  const canImport = !runtime.local_blocker && can(user.role, "admin");
  const pull = pullFromInput(draft.prompt);
  const candidate = reportCandidate(draft.prompt);
  const attached = draft.referenceUrl;
  const title = draft.title.trim() || deriveTitle(draft.prompt);
  const valid = !pull && !candidate && repo && canPlan(repo) && draft.prompt.trim().length >= 8 && title.length >= 4;
  const pending = action.pending || sample.pending;
  const localModel = runtime.provider === "mock";

  function edit(changes: Partial<Draft>) {
    const next = { ...draft, ...changes, requestId: crypto.randomUUID() };
    setContext(null);
    action.clear();
    preview.clear();
    setPrevious(null);
    setDraft(next);
    setSaved(saveDraft(key, next));
  }

  function choose(id: string, seed?: SnapshotResult) {
    if (id === repoId && !seed) return;
    const nextKey = draftKey(user.username, id);
    let next = loadDraft(nextKey);
    if (hasDraft(next) && seed) notify("Restored your existing draft for this sample.");
    else if (seed) next = { ...emptyDraft(), title: seed.title || "", prompt: seed.prompt || "" };
    else if (!repoId && !hasDraft(next) && hasDraft(draft)) {
      next = draft;
      if (saveDraft(nextKey, next)) storeValue(key, null, true);
    }
    setPrevious(repoId && repo && hasDraft(draft) && !hasDraft(next)
      ? { draft, name: "from " + repositoryName(repo) } : null);
    setSaved(saveDraft(nextKey, next));
    storeValue(lastKey, id, true);
    setRepo(id);
    setDraft(next);
    setContext(null);
    action.clear();
    preview.clear();
    text.current?.focus();
  }

  function loadSample() {
    sample.run(async () => {
      const result = await post<SnapshotResult>("/local/sample");
      await refresh();
      choose(result.repository_id, result);
      setAutoPlan(true);
    });
  }

  const requestContext = () => preview.run(async () => {
    if (!repo) return;
    const query = [draft.title, draft.prompt].join("\n").trim();
    const snap = await post<SourceContext>(`/repos/${repo.indexed_repository_id || repo.id}/context`, { query, limit: 5 });
    if (text.current?.value === draft.prompt && loadDraft(key).requestId === draft.requestId) setContext(snap);
  });

  function closeSource() {
    if (hint) {
      try {
        const url = new URL(location.href);
        const params = new URLSearchParams(route.params);
        params.delete("attach");
        url.hash = "new-task" + (params.size ? "?" + params : "");
        window.history.replaceState(window.history.state, "", url);
        window.dispatchEvent(new Event("hashchange"));
      }
      catch { /* Closing a dialog does not require history access. */ }
    }
    setAttaching(false);
  }

  function attach(url: string, excerpt?: Pick<Report, "text" | "title">) {
    edit(mergeReport(candidate ? { ...draft, prompt: "" } : draft, url, excerpt));
    closeSource();
    text.current?.focus();
  }

  function submit() {
    if (candidate && !pending && !offline) return setAttaching(true);
    if (pull && !pending && !offline) return open({ pull, onOpened: () => clearOpenedPull(key, draft.requestId) });
    if (!valid || pending || offline || !repo) return;
    action.run(async () => {
      const result = await post<PromptSubmitResponse>("/prompts", {
        request_id: draft.requestId, repository_id: repo.indexed_repository_id || repo.id,
        title, prompt: draft.prompt.trim(), auto_plan: autoPlan, reference_url: attached,
      });
      if (loadDraft(key).requestId === draft.requestId) storeValue(key, null, true);
      if (result.plan_error) notify(`Task saved. ${result.plan_error}`, "danger");
      go(`issues/${result.issue.id}?tab=plan`);
      void refresh();
    });
  }

  if (!can(user.role, "write")) return <Empty icon={SquarePen} title="Write access required"
    action={<a href="#issues" className="btn">Browse tasks</a>}>Your current role can inspect existing work.</Empty>;

  return <div className={`compose-page${first ? " welcome" : ""}`}>
    <section className="compose" aria-labelledby="compose-heading">
      <div className="compose-intro">
        <h1 id="compose-heading">{first ? "What should we work on?" : "New task"}</h1>
        <p>{first ? "Plan a change, test an existing edit or review a GitHub pull request." : "Name the files, expected behavior and checks that matter."}</p>
      </div>
      {previous && <Notice action={<Button onClick={() => edit(previous.draft)}>Use a copy</Button>}>
        A draft {previous.name} is available in this tab.
      </Notice>}
      <form className="composer" onSubmit={e => { e.preventDefault(); submit(); }}
        onKeyDown={e => { if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) { e.preventDefault(); submit(); } }}>
        <div className="composer-title">
        <input className="draft-title" value={draft.title} aria-label="Task title" placeholder="Task title (optional)"
          disabled={pending} maxLength={180} onChange={e => edit({ title: e.target.value })} />
        {!pull && !attached && <Button variant="ghost" className="source-trigger" disabled={pending || offline}
          icon={Paperclip} onClick={() => setAttaching(true)} aria-label="Attach source" title="Attach a Linear issue, Slack message or bug report">Attach source</Button>}
        </div>
        {!pull && attached && <div className="draft-source">
          <ReportLink url={attached} />
          <IconButton label="Remove source link" icon={X} onClick={() => edit({ referenceUrl: undefined })} disabled={pending} />
        </div>}
        <textarea ref={text} aria-label="Task description" disabled={pending}
          placeholder="Describe the problem and expected behavior, or paste an issue, message or PR link."
          value={draft.prompt} maxLength={8000} onChange={e => edit({ prompt: e.target.value })} rows={6} />
        <div className="compose-footer">
          <div className="repo-picker">
            <FolderGit2 size={15} />
            <span>{repo ? repositoryLabel(repo, repositories) : "Select repository"}</span><ChevronDown size={13} />
            <select aria-label="Task repository" disabled={pending || preview.pending} value={repoId}
              onChange={e => {
                const id = e.target.value;
                if (id === "import") open("import");
                else if (id === "sample") loadSample();
                else if (id === "github") go("settings/github");
                else choose(id);
              }}>
              <option value="">Select repository</option>
              {repositories.map(r => <option key={r.id} value={r.id}>
                {repositoryName(r)} · {canPlan(r) ? r.last_indexed_sha?.slice(0, 7) : "Needs index"}
              </option>)}
              {canImport && <option value="import">Import files…</option>}
              {canImport && <option value="sample">Try the Python sample</option>}
              <option value="github">Connect GitHub…</option>
            </select>
          </div>
          {!pull && !candidate && <button className="preview-trigger" type="button" title="Preview source context"
            disabled={!repo || !canPlan(repo) || !(draft.title + draft.prompt).trim() || pending || preview.pending || offline}
            onClick={requestContext}><SearchCode size={16} /><span>{preview.pending ? "Looking up…" : "Context"}</span></button>}
          {candidate ? <Button className="submit-task" variant="primary" icon={Link2}
            disabled={pending || offline} onClick={submit}>Check link</Button> :
          pull ? <Button className="submit-task" variant="primary" icon={GitPullRequest} disabled={pending || offline}
            onClick={submit}>Review PR</Button> :
          <Button className="submit-task" variant="primary" type="submit" loading={action.pending} disabled={!valid || pending || offline}
            title="Submit task (⌘ or Ctrl + Enter)">{autoPlan ? "Create plan" : "Save task"}<ArrowUp size={15} /></Button>}
        </div>
      </form>
      <div className="draft-details">
        {candidate ? <span>Check the link before adding any text.</span> : pull ? <span>Read only · No GitHub approval or comments</span> : <label className="check"><input type="checkbox" checked={autoPlan} disabled={pending} onChange={e => setAutoPlan(e.target.checked)} />Plan after triage</label>}
        {!pull && repo?.last_indexed_sha && <a title="Inspect repository" href={"#repositories/" + repo.id}><code>{repo.last_indexed_sha.slice(0, 8)}</code></a>}
        <span className="draft-state" role="status">{hasDraft(draft) && (saved ? "Saved in this tab" : "Draft storage unavailable")}</span>
        {draft.prompt.length > 7400 && <code>{draft.prompt.length}/8000</code>}
      </div>
      {!pull && !candidate && !repo && hasDraft(draft) && <p className="quiet small">Choose a repository to continue. Your draft will stay here while you look.</p>}
      {!pull && repo && !canPlan(repo) && <Notice tone="warning" action={<a className="btn" href={"#repositories/" + repo.id}>Open repository</a>}>
        Index the current source before planning.
      </Notice>}
      {!pull && !candidate && repo && draft.prompt.length > 0 && (!valid && canPlan(repo)) && <p className="quiet">
        {title.length < 4 ? "Enter a title of at least four characters." : "Enter a description of at least eight characters."}
      </p>}
      {attaching && <ReportDialog initial={candidate} hint={hint} preserveTitle={!!draft.title.trim()} attach={attach}
        remaining={candidate || !draft.prompt.trimEnd() ? 8000 : Math.max(0, 7998 - draft.prompt.trimEnd().length)}
        close={closeSource} />}
      <ErrorBox error={action.error || sample.error || preview.error} />
      {repo?.is_sample && <div className="sample-note"><Box size={16} />
        <span>Python sample · Three of seven tests fail on the original source.</span>
        <a className="text-link" href={"#repositories/" + repo.id}>Source <ArrowUpRight size={14} /></a>
      </div>}
      {context && <section className="preview"><h2>Matching source <Badge>{context.chunks.length}</Badge></h2>
        <SourceResults context={context} openFirst snapshot={repo?.snapshot ? repo.id : undefined} /></section>}
      <div className="starter-actions">
        {canImport && <Button variant="ghost" icon={Box} loading={sample.pending} disabled={pending || offline}
          onClick={loadSample}>{repo?.is_sample ? "Load sample task" : "Try a sample"}</Button>}
        {canImport && <Button variant="ghost" icon={Upload} disabled={pending || offline} onClick={() => open("import")}>Import code</Button>}
        <Button variant="ghost" icon={GitPullRequest} disabled={pending || offline} onClick={() => open({ pull })}>Open GitHub PR</Button>
        {can(user.role, "admin") && <a className="btn ghost" href="#settings/github"><Github size={15} />Connect GitHub</a>}
      </div>
      {runtime.local_blocker && <p className="quiet">{runtime.local_blocker}</p>}
      {localModel ? <div className="model-help">
        <button onClick={() => setShowHelp(!showHelp)} aria-expanded={showHelp}>
          <CircleHelp size={14} /> Local mode supports exact edits and imported changes <ChevronDown size={13} />
        </button>
        {showHelp && <div>
          <p>For a single replacement, name the file, the exact text and the check.</p>
          <pre>{"Modify `pagination.py` only. Replace `old text` with `new text` in `pagination.py`.\nValidate with pytest"}</pre>
          <p>For larger changes, import an edited checkout. For model-generated edits, <a href="#settings/models">configure a provider</a>.</p>
        </div>}
      </div> : <Notice>Planning and context lookup may send the prompt or source to {runtime.provider} · {runtime.model}.
        {" "}<a className="text-link" href="#settings/models">Check settings</a></Notice>}
    </section>
  </div>;
}
