import { ArrowRight, ChevronRight, ExternalLink, GitCompareArrows, Plus, RefreshCw } from "lucide-react";
import { useState } from "react";
import type { Queue } from "../../lib/api";
import { post, publicApiBaseUrl } from "../../lib/http";
import { Badge, Button, CopyButton, Dialog, ErrorBox, Notice, Status } from "../components/ui";
import { useAction, useResource, useWorkspace } from "../data";
import {
  checkLink, checkRequest, evidenceText, fromPullHead, gaps, linkedTasks, sameChecks,
  type Check, type CheckComparison, type CheckEvidence,
} from "../lib/check-comparison";
import { copyRequest, draftKey, hasDraft, loadDraft } from "../lib/drafts";
import { checks } from "../lib/import";
import { snapshotCommand } from "../lib/handoff";
import { pullStatus, snapshotChecks, type PullDetail } from "../lib/pulls";
import { can, formatDate, go, linkToTask, queuePath, repositoryName, states, taskNumber } from "../lib/workspace";

function CheckResult({ status, time }: { status: string; time?: string | null }) {
  const result = pullStatus(status);
  return <div className="ci-verdict">
    <Badge dot tone={result.tone}>{result.label}</Badge>
    {time && <time dateTime={time} title={time}>{formatDate(time)}</time>}
  </div>;
}

export function PullChecks({ pull, disabled }: { pull: PullDetail; disabled: boolean }) {
  const { data, offline } = useWorkspace();
  const action = useAction();
  const [view, show] = useState<CheckComparison>();
  const [selected, choose] = useState<number>();
  const active = view && sameChecks(pull, view) ? view : undefined;
  const summary = snapshotChecks(pull);
  const priority = { danger: 0, info: 1, muted: 2, positive: 3, accent: 4, warning: 5 };
  const rows = pull.checks.map((check, i) => ({ check, i, tone: pullStatus(check.status).tone }))
    .sort((a, b) => priority[a.tone] - priority[b.tone]);
  const count = active?.checks.filter(c => c.match === "matched").length;
  const canDraft = data.runtime.environment === "local" && data.user.mode === "local-dev-header-auth" &&
    !data.user.github_user_id && can(data.user.role, "admin") && !data.runtime.local_blocker;
  // Reuse the workspace page. For a longer inbox, search once for the PR,
  // regardless of how many jobs GitHub reported.
  const more = data.queue.total > data.queue.items.length;
  const related = useResource<Queue>(more && rows.length ? queuePath("all", (pull.url + "/checks").slice(-120)) : null);
  function compare() {
    void action.run(async () => {
      const result = await post<CheckComparison>(`/saved-pulls/${pull.id}/compare-checks`, { version: pull.version });
      if (!sameChecks(pull, result)) throw new Error("The saved revision changed. Refresh from GitHub.");
      show(result);
    });
  }
  return <section className="pull-checks">
    <div className="review-summary">
      <Badge tone={summary.tone}>{summary.label}</Badge>
      {pull.failed > 0 && <span className="small">{pull.succeeded}/{pull.check_count} passed</span>}
      <code>{pull.head.slice(0, 9)}</code>
      <small>{formatDate(pull.fetched_at)}</small>
      <div className="flex-spacer" />
      {!!rows.length && <Button icon={GitCompareArrows} loading={action.pending}
        disabled={disabled || (offline && !active)} onClick={active ? () => show(undefined) : compare}>
        {active ? "Hide comparison" : action.pending ? "Reading checks…" : "Compare with base"}
      </Button>}
      <a className="text-link" href={pull.url + "/checks"} target="_blank" rel="noreferrer">View on GitHub <ExternalLink size={13} /></a>
    </div>
    {active ? <p role="status"><strong>{count} of {rows.length} matched.</strong>{" "}
      Check runs match by app and name. Commit statuses match by context. Dates and environments may differ.
      A different result alone cannot establish the cause.</p>
      : <p>Results apply to the saved head only. Branch protection and merge eligibility are separate.
        {!!rows.length && " Compare with base to see earlier checks and any failed steps from public GitHub Actions jobs."}</p>}
    <ErrorBox error={action.error} retry={compare} />
    {pull.warnings.map(message => <Notice key={message} tone="warning">{message}</Notice>)}
    <div className={active ? "pr-ci paired" : "pr-ci"}>
      {active && <div className="ci-row ci-legend" aria-hidden>
        <span>Check</span><span>Base · {pull.base.slice(0, 8)}</span><span>PR head · {pull.head.slice(0, 8)}</span>
      </div>}
      {rows.map(({ check, i, tone }) => {
        const pair = active?.checks[i];
        const link = checkLink(pull, check, pair?.job);
        const failed = tone === "danger";
        const matchedTasks = linkedTasks(pull, check, related.data?.items ?? data.queue.items);
        return <article key={i} className="ci-row" aria-label={check.name}>
          <div className="ci-name">
            <strong dir="auto">{check.name}</strong>
            {pair?.job && <small>{pair.job.workflow || "GitHub Actions"} · Job {check.run_id}</small>}
            {check.source === "statuses" && <small>Commit status</small>}
            {matchedTasks.slice(0, 3).map(task => <a className="text-link small ci-task-link" key={task.id}
              title={task.title} href={linkToTask(task)}>
              <code>{taskNumber(task.number)}</code> {states[task.status].action} <ArrowRight size={12} />
            </a>)}
          </div>
          {pair && <div>
            <span className="ci-label">Base · {pull.base.slice(0, 8)}</span>
            {pair.base ? <CheckResult {...pair.base} /> : <span className="small quiet">
              {pair.match !== "matched" && gaps[pair.match]}</span>}
          </div>}
          <div>
            {pair && <span className="ci-label">PR head · {pull.head.slice(0, 8)}</span>}
            <CheckResult status={check.status} time={pair?.time} />
          </div>
          <div className="actions">
            {failed && canDraft && <Button icon={Plus} onClick={() => choose(i)} disabled={disabled || action.pending}
              aria-label={`Draft task for ${check.name}`}>Draft task</Button>}
            {failed && <CopyButton label={`Copy evidence for ${check.name}`} compact value={evidenceText(pull, check, pair)} />}
            <a className="text-link" href={link} aria-label={`Open ${check.name} on GitHub`} target="_blank" rel="noreferrer">
              {pair?.job ? "Job" : check.run_id ? "Check run" : "Checks"} <ExternalLink size={12} />
            </a>
          </div>
          {!!pair?.job?.steps.length && <div className="ci-steps">
            {pair.job.steps.map((step, index) => <p key={index}><span>Failed step</span> <bdi>{step}</bdi></p>)}
          </div>}
        </article>;
      })}
    </div>
    {selected !== undefined && <CheckDraft pull={pull} check={pull.checks[selected]} evidence={active?.checks[selected]}
      close={() => choose(undefined)} />}
  </section>;
}

function CheckDraft({ pull, check, evidence, close }: {
  pull: PullDetail; check: Check; evidence?: CheckEvidence; close: () => void;
}) {
  const { data, refresh, notify } = useWorkspace();
  const [repoId, select] = useState("");
  const [localCheck, change] = useState("");
  const action = useAction();
  const repos = data.repositories.filter(repo => fromPullHead(repo, pull));
  const repo = repos.find(r => r.id === repoId);
  const key = repo && draftKey(data.user.username, repo.id);
  const occupied = key && hasDraft(loadDraft(key));
  const command = snapshotCommand(pull.head, publicApiBaseUrl(), window.location.origin);
  const request = checkRequest(pull, check, evidence, localCheck);
  // Search by the end of the URL so a long repository name cannot remove
  // the check ID from the query. Only show exact matches.
  const related = useResource<Queue>(queuePath("all", request.reference_url.slice(-120)));
  const matches = related.data?.items.filter(row => row.reference_url === request.reference_url).slice(0, 5);
  function create() {
    if (!repo || !key) return;
    const copied = copyRequest(key, request);
    if (!copied.ok) return notify(copied.reason, "warning");
    close();
    go("#new-task?repo=" + encodeURIComponent(repo.id));
  }
  return <Dialog title="Draft a task from this check" close={close} className="check-task">
    <p>Review the draft in this tab before creating a task. It includes the PR link and check details.
      Your notes, code and logs stay out.</p>
    {!!matches?.length && <section className="check-related">
      <h3>{check.run_id ? "Tasks for this check" : "Tasks for this PR’s checks"}</h3>
      {matches.map(task => <a key={task.id} href={linkToTask(task)}>
        <code>{taskNumber(task.number)}</code>
        <span>{task.title}</span>
        {task.source_ref !== pull.head && <small>Other snapshot</small>}
        <Status status={task.status} />
      </a>)}
    </section>}
    {related.error && <p className="warning ink">Could not check for existing tasks.</p>}
    <details><summary><ChevronRight size={14} />Preview request</summary><pre>{request.body_text}</pre></details>
    <div className="spread">
      <h3>Snapshots at {pull.head.slice(0, 9)}</h3>
      <Button icon={RefreshCw} variant="ghost" loading={action.pending}
        onClick={() => void action.run(() => refresh())}>Refresh list</Button>
    </div>
    {repos.length ? <select aria-label="PR head snapshot" value={repo?.id ?? ""} onChange={e => { select(e.target.value); change(""); }}>
      <option value="">Choose a snapshot</option>
      {repos.map(r => <option key={r.id} value={r.id}>
        {repositoryName(r)} · {r.indexed_file_count} files · {r.test_file_count ?? 0} test files · {r.id.slice(0, 8)}
      </option>)}
    </select> : <Notice>No matching snapshot yet. Import the PR head from a trusted local clone, then refresh this list.</Notice>}
    {repo && <label className="field">Local check
      <select value={localCheck} onChange={e => change(e.target.value)}>
        <option value="">Investigate first</option>
        {checks.map(cmd => <option key={cmd}>{cmd}</option>)}
      </select>
      <small>{repo.test_file_count === 0 ? "This snapshot contains no detected tests. " : ""}
        Choose a command only if it covers this failure. Nothing runs when you open the draft.</small>
    </label>}
    {repo && !!repo.omitted_config_count && <Notice tone="warning">The selection excludes {repo.omitted_config_count} configuration files. Check the test scope.</Notice>}
    {occupied && <Notice tone="warning" action={<a className="btn" href={`#new-task?repo=${repoId}`}>Open draft</a>}>
      This tab already has a draft for that snapshot.
    </Notice>}
    <ErrorBox error={action.error} />
    {command && <details open={!repos.length}>
      <summary><ChevronRight size={14} />Import the PR revision without switching branches</summary>
      <p>From the RepoPilot root, replace the path with a local clone containing this commit. Preview the selected files first.
        Use <code>--include</code> to narrow the list. Add <code>--send</code> only after inspecting the selection.</p>
      <pre>{command}</pre>
      <CopyButton label="Copy preview command" value={command} />
    </details>}
    <div className="actions end">
      <Button onClick={close}>Cancel</Button>
      <Button variant="primary" disabled={!repo || !!occupied || action.pending} onClick={create}>
        Open new draft <ArrowRight size={14} />
      </Button>
    </div>
  </Dialog>;
}
