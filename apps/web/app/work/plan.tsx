import { useState } from "react";
import { ArrowRight, Check, ChevronRight, CircleSlash, FileCode2, GitBranch, GitCompareArrows, Pencil, Play, ShieldCheck, Terminal } from "lucide-react";
import dynamic from "next/dynamic";
import { post } from "../../lib/http";
import { useAction, useResource, useWorkspace } from "../data";
import { oneEdit, proposalMatches } from "../lib/review";
import { can, eventTone, formatDate, go, linkToTask, plain, repositoryFor } from "../lib/workspace";
import { Badge, Button, CopyButton, Dialog, ErrorBox, Loading, Notice } from "../components/ui";
import { SourceResults } from "../components/context";
import type { SourceRef } from "../lib/source";
import { ReuseRequest } from "./reuse-request";
import { OriginalCheck } from "./original-check";
import { CheckContext, RecordFinding } from "./check-finding";
import { PackageScripts, ReviewChecks } from "../components/review-checks";
import { pullFromInput } from "../lib/pulls";
import { checkWarnings, validChecks } from "../lib/import";
import { useDesk } from "./desk";

const EditTask = dynamic(() => import("../snapshot-editor").then(module => module.EditTask), { loading: () => <Loading /> });

export function ImportRange() {
  const { issue } = useDesk();
  const plan = issue.plan?.plan;
  const base = plan?.source?.commit_sha;
  const { data } = useWorkspace();
  const repo = repositoryFor(data.repositories, issue.repository_id);
  const revision = plan?.proposal?.revised_from;
  const { head_sha: head, excluded_changes: skipped, checkout, untracked_paths, omitted_untracked, omitted_manifests } =
    revision ?? plan?.proposal ?? {};
  const pinned = repo?.last_indexed_sha === base && repo?.snapshot ? repo : null;
  const helpers = Object.entries(pinned?.git_links ?? {});
  const local = pinned?.worktree_count;
  const omitted = omitted_manifests ?? pinned?.omitted_config_count;
  if (!skipped && !head && !checkout && !omitted && !helpers.length && !local) return null;
  const git = pinned?.base_sha ?? base;
  return <div className="inline import-range">
    {!!local && <><GitCompareArrows size={14} />Working copy · <code title={git}>{git?.slice(0, 10)}</code>
      + {local} local {local === 1 ? "edit" : "edits"}</>}
    {!!helpers.length && <details>
      <summary>{helpers.length} read-only Git {helpers.length === 1 ? "helper" : "helpers"}</summary>
      {helpers.map(([file, target]) => <p key={file}><code>{file} ← {target}</code></p>)}
    </details>}
    {revision && <strong>Revised from</strong>}
    {checkout && git && <>
      <GitCompareArrows size={14} />{checkout === "staged" ? "Staged export" : "Working tree export"} against <code title={git}>{git.slice(0, 10)}</code>
      {!!untracked_paths?.length && <span title={untracked_paths.join(", ")}>· {untracked_paths.length} untracked in export</span>}
    </>}
    {head && git && <>
      <GitBranch size={14} />Exported range <code title={git}>{git.slice(0, 10)}</code>
      <ArrowRight size={13} /><code title={head}>{head.slice(0, 10)}</code>
      <CopyButton compact value={head} label="Copy exported head SHA" />
    </>}
    {!!omitted && <span className="warning ink">{omitted} config {omitted === 1 ? "file" : "files"} omitted · test selection may differ</span>}
    {!!omitted_untracked && <span className="warning ink">{omitted_untracked} untracked {omitted_untracked === 1 ? "file" : "files"} omitted</span>}
    {!!skipped && <span className="warning ink">Partial review · {skipped} changed {skipped === 1 ? "path" : "paths"} excluded</span>}
  </div>;
}

export function Plan() {
  const { task, issue, link, writable, review } = useDesk();
  const { data } = useWorkspace();
  const record = issue.plan;
  const plan = record?.plan;
  const repo = repositoryFor(data.repositories, task.repository_id);
  const [editing, setEditing] = useState<SourceRef[] | null>(null);
  const source = plan?.source;
  const model = plan?.execution_model;
  const modelChanged = model && (model.provider !== data.runtime.provider || model.model !== data.runtime.model);
  const changed = source && repo && repo.last_indexed_sha && source.commit_sha !== repo.last_indexed_sha;
  const files = Array.from(new Set([...(plan?.files_to_modify || []), ...(plan?.tests_to_add || [])]));
  const decision = plan?.approval_policy_decision || plan?.policy_decision;
  const excerpt = plan?.proposal && task.run_id && proposalMatches(review, task.run_id, plan.proposal.patch_hash) &&
    review?.patch ? oneEdit(review.patch) : null;
  if (!record || !plan) return <Unplanned />;
  const canEdit = repo?.snapshot && writable && !changed && !data.runtime.local_blocker && can(data.user.role, "admin");
  if (editing && canEdit) return <EditTask repo={repo} references={editing} close={() => setEditing(null)} />;
  const investigation = task.status === "investigating" || task.status === "investigated";
  const finding = task.status === "investigated" ? plan.check_finding : undefined;
  const investigate = investigation || (canEdit && task.status === "needs_edits" && !!plan.execution_blocker && !plan.proposal);
  const noCheck = !plan.commands_to_run?.length;
  const revision = typeof plan.revision_instructions === "string" ? plan.revision_instructions : "";
  const rejection = typeof plan.rejection_reason === "string" ? plan.rejection_reason : "";
  return <div className="split-detail plan-layout">
    <article className="plan-content">
      <header><h2>{finding ? "Reviewer finding" : investigation ? "Investigate the GitHub check" : investigate ? "Investigate the issue" : plan.proposal?.kind === "exact" ? "Exact edit" : plan.proposal?.kind === "connected" ? "Review checkout against GitHub" : plan.proposal ? "Review supplied edits" : "Implementation plan"}</h2>
        {!finding && record.approval_status !== "waiting" && <Badge tone={eventTone(record.approval_status)}>{plain(record.approval_status)}</Badge>}</header>
      {investigation && issue.reference_url && source && <CheckContext reference={issue.reference_url}
        snapshot={source.commit_sha} finding={finding} />}
      {!investigation && decision?.decision === "escalate" && <Notice tone="warning">
        The worker can only run low-risk plans. Narrow this change or complete the high-risk work manually.
      </Notice>}
      {task.run_id && ["revised", "rejected"].includes(record.approval_status) && repo?.snapshot &&
        !plan.proposal && plan.execution_blocker && plan.commands_to_run?.length === 1 &&
        <OriginalCheck key={task.run_id} id={record.id} recordedRun={task.run_id} />}
      {!investigation && !["revised", "rejected"].includes(record.approval_status) && plan.execution_blocker && (investigate && !noCheck ?
        <OriginalCheck key={record.id} id={record.id} edit={setEditing} blocker={plan.execution_blocker}
          noTests={repo?.test_file_count === 0} /> :
        <Notice tone="warning" action={canEdit && task.status === "needs_edits" &&
          <Button icon={Pencil} onClick={() => setEditing([])}>Edit files</Button>}>{plan.execution_blocker}</Notice>)}
      {excerpt && plan.proposal ? <a className="plan-preview" href={link("changes")} aria-label={`Review the full patch for ${excerpt.path}`}>
        <header><FileCode2 size={15} /><code>{excerpt.path}</code><span className="flex-spacer" />
          <span>Full diff</span><ArrowRight size={14} /></header>
        {excerpt.change.map((line, index) => <code key={index} className={line.startsWith("+") ? "positive" : "danger"}>
          <span>{line[0]}</span>{line.slice(1) || "\u00a0"}</code>)}
      </a> : !investigate && <p>{plan.summary}</p>}
      <ImportRange />
      {checkWarnings(files, plan.commands_to_run || []).map(message =>
        <Notice tone="warning" key={message}>{message}</Notice>)}
      {revision && <Notice tone="info"><strong>Revision request</strong><p className="pre-wrap">{revision}</p></Notice>}
      {rejection && <Notice tone="danger">{rejection}</Notice>}
      {changed && <Notice tone="warning" action={<a href={"#repositories/" + task.repository_id} className="btn">Inspect source</a>}>
        The repository now points at a different revision. Refresh the plan against current source before execution.
      </Notice>}
      {modelChanged && ["ready", "approval"].includes(task.status) && <Notice tone="warning">
        The active model changed. Revise this plan or restore the model in <a className="text-link" href="#settings/models">Settings</a>.
      </Notice>}
      {investigation && !finding && <Notice tone="info" action={canEdit &&
        <Button icon={Pencil} onClick={() => setEditing([])}>Edit files</Button>}>
        The offline sandbox cannot run GitHub Actions. Use Revise to select a local check if it covers the failure.
      </Notice>}
      {!finding && <section className="scope-table">
        <h3><FileCode2 size={15} />{investigate ? "Suggested files" : "Write scope"} <span className="count">{files.length}</span></h3>
        {files.map(name => <div key={name}><code>{name}</code>
          {plan.proposal?.changed_files.some(file => file.path === name && file.change_type === "create") && <Badge tone="positive">New file</Badge>}
          {plan.tests_to_add?.includes(name) && <Badge>Test</Badge>}<CopyButton value={name} compact label="Copy file name" /></div>)}
        {!files.length && !investigation && <p className="warning ink">Revise this plan to specify the files to change.</p>}
        <h3><Terminal size={15} />{investigation ? "Local checks" : "Checks to run"}</h3>
        {plan.working_directory && <div className="check-directory">Working directory
          <code>{plan.working_directory === "." ? "Repository root" : plan.working_directory}</code></div>}
        {plan.commands_to_run?.map((command, i) => <div key={i}><code>{command}</code><CopyButton value={command} compact label="Copy command" /></div>)}
        {noCheck && <p className="warning ink">{investigate ? "No local check selected. " : "No validation command specified."}
          {repo?.test_file_count === 0 && "No test files detected in this selection."}</p>}
      </section>}
      {review?.patch?.origin === "proposed" && review.patch.verified && plan.proposal?.patch_hash === review.patch.patch_hash &&
        <PackageScripts info={review.patch.package} commands={plan.commands_to_run || []} />}
      {!excerpt && plan.proposal && <a className="callout-link" href={link("changes")}>
        <GitCompareArrows size={17} />Inspect the patch <code>{plan.proposal.patch_hash.slice(0, 9)}</code><ArrowRight size={15} />
      </a>}
    </article>
    <aside className="plan-side">
      <section className="decision">
        {investigation ? <>
          <h3><ShieldCheck size={15} />{finding ? "Investigation complete" : "Review decision"}</h3>
          <p>{finding ? "This finding is stored with the selected attempt. GitHub retains its own result."
            : "Record a finding to finish without a patch, or revise the plan to verify a change."}</p>
        </> : <>
          <h3><ShieldCheck size={15} />Policy {decision && <Badge tone={eventTone(decision.decision)}>{plain(decision.decision)}</Badge>}</h3>
          <p>{decision?.reason || "No recorded policy decision."}</p>
        </>}
        {!!decision?.blocked_patterns?.length && <p className="danger ink">{decision.blocked_patterns.join(", ")}</p>}
        {source && <a href={"#repositories/" + task.repository_id} className="source-pin" title={source.commit_sha}>
          <GitBranch size={14} />{repo?.snapshot ? "Snapshot" : "Revision"} <code>{source.commit_sha.slice(0, 10)}</code>
        </a>}
        {record.approved_at && <p className="small quiet">Approved {formatDate(record.approved_at)}</p>}
        {model && <p className="small quiet">Selected source and tool output may be sent to <code>{model.provider}/{model.model}</code>.</p>}
        {record.approval_status === "waiting" && !plan.execution_blocker && <p className="small quiet">
          {plan.proposal ? "Replay only these edits and run checks on an isolated copy." : "Approve the files and commands above. Execution uses an isolated copy."}
          {data.runtime.github_writes ? " Publishing requires a separate action." : " No GitHub writes."}
        </p>}
        {plan.proposal && review?.patch?.warning && <Notice tone="danger">{review.patch.warning}</Notice>}
        {writable && !finding && <PlanActions disableApprove={!!changed || !files.length || (!!plan.proposal && !review?.patch?.verified)}
          edit={canEdit && !plan.execution_blocker ? () => setEditing([]) : undefined} />}
      </section>
    </aside>
    <article className="plan-content plan-rationale">
      {!investigation && <>
        <List title="Intended changes" items={plan.intended_changes} />
        <List title="Validation" items={plan.validation_strategy} />
        <List title="Risks" items={plan.risk_notes} />
        <List title="Assumptions" items={plan.assumptions} />
        {plan.rollback_plan && <section><h3>Rollback</h3><p>{plan.rollback_plan}</p></section>}
      </>}
      {!!plan.context?.chunks?.length && <section>
        <h3>Retrieved source</h3>
        <SourceResults context={plan.context} snapshot={!changed && repo?.snapshot ? repo.id : undefined} />
      </section>}
      {!!plan.context_citations?.length && <List title="Cited lines" items={plan.context_citations} />}
    </article>
    <aside className="plan-side plan-origin">
      <section>
        <h3>Original request</h3>
        <p className="pre-wrap">{issue.body_text || "No description recorded."}</p>
        {repo?.snapshot && <ReuseRequest />}
      </section>
      {!investigation && <List title="Acceptance criteria" items={issue.triage?.acceptance_criteria} />}
      <details className="disclosure">
        <summary><ChevronRight size={14} />Plan details</summary>
        <div>
          <p>Task risk · {issue.risk_score}/100</p>
          <p>Plan ID</p><code>{record.id}</code>
          {plan.approved_plan_hash && <><p>Approved digest</p><code>{plan.approved_plan_hash}</code></>}
          {source && <><p>Index fingerprint</p><code>{source.content_fingerprint}</code></>}
          <List title="Read scope" items={plan.files_to_inspect} />
        </div>
      </details>
    </aside>
  </div>;
}

function List({ title, items }: { title: string; items?: string[] }) {
  return items?.length ? <section><h3>{title}</h3>
    <ul className="bullets">{items.map((item, i) => <li key={i}>{item}</li>)}</ul>
  </section> : null;
}

function Unplanned() {
  const { issue, task, act, pending, writable } = useDesk();
  const { data } = useWorkspace();
  const missing = task.status === "needs_info";
  const [editing, edit] = useState(missing);
  const [body, setBody] = useState(issue.body_text || "");
  const save = () => act(async () => {
    await post(`/issues/${issue.id}/triage`, { body });
    edit(false);
  }, { message: "Updated task and triage." });
  return <div className="split-detail">
    <article className="plan-content">
      <h2>{missing ? "Add details before planning" : "Task description"}</h2>
      {issue.triage?.missing_information?.map(item => <Notice tone="warning" key={item}>{item}</Notice>)}
      {editing && writable ? <textarea className="editor" rows={9} maxLength={8000} aria-label="Update description"
        value={body} onChange={e => setBody(e.target.value)} /> : <p className="pre-wrap">{issue.body_text}</p>}
      {writable && (missing || task.status === "needs_plan") && <div className="actions">
        {editing ? <>
          <Button variant="primary" loading={pending} disabled={body.trim().length < 8} onClick={save}>Save & triage</Button>
          <Button variant="ghost" onClick={() => { setBody(issue.body_text || ""); edit(false); }}>Cancel</Button>
        </> : <>
          {!missing && <Button variant="primary" icon={ArrowRight} loading={pending}
            onClick={() => act(() => post(`/issues/${issue.id}/plan`), { to: "plan", latest: true })}>Create plan</Button>}
          <Button icon={Pencil} onClick={() => edit(true)}>Edit description</Button>
        </>}
      </div>}
      {data.runtime.provider !== "mock" && <p className="small quiet">Triage and planning may send this request to {data.runtime.provider}.</p>}
    </article>
    <aside className="plan-side">
      <h3>Triage</h3><p>{issue.triage?.evidence?.reasoning_summary || "Awaiting classification."}</p>
      <List title="Acceptance criteria" items={issue.triage?.acceptance_criteria} />
    </aside>
  </div>;
}

export function PlanActions({ disableApprove = false, edit }: { disableApprove?: boolean; edit?: () => void }) {
  const { task, issue, writable, pending, runId, act, reload, review } = useDesk();
  const { data, open, notify } = useWorkspace();
  const decision = useAction();
  const [kind, decide] = useState<"revise" | "reject" | null>(null);
  const record = issue.plan;
  if (!writable || !record || !runId) return null;
  const path = "/plans/" + record.id;
  const proposal = !!record.plan.proposal;
  const waiting = task.status === "approval";
  const ready = task.status === "ready";
  const investigating = task.status === "investigating";
  const needsEdits = task.status === "needs_edits" || investigating;
  const repo = repositoryFor(data.repositories, issue.repository_id);
  const snapshot = record.plan.source?.commit_sha;
  const changeable = waiting || ready || needsEdits || (record.approval_status === "approved" &&
    (task.status === "cancelled" || (task.status === "blocked" && ["failed", "blocked"].includes(task.dispatch || ""))));
  const canRevise = (!proposal || record.plan.proposal?.kind === "exact") && changeable;
  const policy = record.plan.policy_decision?.decision;
  const denied = policy === "deny" || policy === "escalate";
  const model = record.plan.execution_model;
  const different = !!model && (model.provider !== data.runtime.provider || model.model !== data.runtime.model);
  const unverified = !!record.plan.proposal && !proposalMatches(review, runId, record.plan.proposal.patch_hash);
  const canApprove = !disableApprove && !denied && !different && !unverified;
  const canRun = canApprove && data.runtime.queue_enabled;
  function execute() {
    void act(async () => {
      if (waiting) await post(path + "/approve");
      await post(`/runs/${runId}/execute`);
    }, { to: "activity" });
  }
  function submitDecision(fields: DecisionFields) {
    if (!kind) return;
    void decision.run(async () => {
      await post(path + "/" + kind, fields);
      await reload();
      go(linkToTask(task, "plan"));
      notify(kind === "revise" ? "New plan ready for review." : "Plan rejected.");
      decide(null);
    });
  }
  return <div className="actions plan-actions">
    {investigating && repo?.snapshot && snapshot && repo.last_indexed_sha === snapshot &&
      can(data.user.role, "admin") && !data.runtime.local_blocker &&
      <RecordFinding plan={record.id} snapshot={snapshot} run={runId} />}
    {(waiting || ready) && <Button variant="primary" icon={Play} loading={pending} disabled={!canRun} onClick={execute}>
      {waiting ? "Approve & run" : "Run approved plan"}</Button>}
    {waiting && <Button icon={Check} disabled={pending || !canApprove} onClick={() =>
      act(() => post(path + "/approve"), { message: "Plan approved. No execution queued." })}>Approve only</Button>}
    {edit && changeable && <Button icon={FileCode2} disabled={pending} onClick={edit}>Edit files</Button>}
    {canRevise && <Button icon={Pencil} disabled={pending} onClick={() => { decision.clear(); decide("revise"); }}>Revise</Button>}
    {(waiting || needsEdits) && <Button variant="ghost" icon={CircleSlash} disabled={pending}
      onClick={() => { decision.clear(); decide("reject"); }}>Reject</Button>}
    {proposal && !edit && ["cancelled", "blocked", "rejected"].includes(task.status) && !data.runtime.local_blocker &&
      <Button onClick={() => open("import")}>Import revised edits</Button>}
    {unverified && (waiting || ready) && <Notice tone="warning">
      {review ? "This patch does not match the plan. Reload the task before approval." : "Waiting for the verified patch."}
    </Notice>}
    {denied && changeable && !investigating && <Notice tone="warning">Narrow the scope before execution. The worker only runs plans allowed by policy.</Notice>}
    {!data.runtime.queue_enabled && (waiting || ready) && <Notice tone="warning">Enable the run queue to execute a plan.</Notice>}
    {kind && <DecisionDialog key={record.id + kind} revision={kind === "revise"} close={() => decide(null)}
      submit={submitDecision} decision={decision} />}
  </div>;
}

type DecisionFields = { instructions: string; paths?: string[]; checks?: string[]; investigate_only?: boolean } | { reason: string };

function DecisionDialog({ revision, close, submit, decision }: {
  revision: boolean; close: () => void; decision: ReturnType<typeof useAction>;
  submit: (fields: DecisionFields) => void;
}) {
  const { issue, task } = useDesk();
  const { data } = useWorkspace();
  const record = issue.plan!;
  const { plan } = record;
  const repo = repositoryFor(data.repositories, task.repository_id);
  const targets = useResource<{ paths: string[]; additions: string[] }>(
    revision && repo?.snapshot ? `/plans/${record.id}/targets` : null, { revalidateOnFocus: false },
  );
  const original = [...new Set([...(plan.files_to_modify ?? []), ...(plan.tests_to_add ?? [])])];
  const [text, setText] = useState("");
  const [filter, setFilter] = useState("");
  const [paths, setPaths] = useState<string[]>();
  const [checks, setChecks] = useState<string[]>();
  const [investigation, switchMode] = useState(false);
  const switchable = revision && repo?.snapshot && plan.source && !plan.proposal && !!plan.commands_to_run?.length &&
    record.approval_status === "waiting" && !data.runtime.local_blocker && can(data.user.role, "admin") &&
    !!issue.reference_url?.includes("/checks") && !!pullFromInput(issue.reference_url);
  const options = [...(targets.data?.paths || []), ...(targets.data?.additions || [])];
  const selected = paths ?? original.filter(path => options.includes(path));
  const commands = checks ?? (validChecks(plan.commands_to_run || []) ? plan.commands_to_run! : []);
  const changed = !!paths || !!checks;
  const switching = !!switchable && investigation;
  const valid = switching || ((text.trim().length >= 3 || (!text.trim() && changed)) &&
    (!paths || (paths.length > 0 && paths.length <= 5)) && (!checks || validChecks(checks)));
  function save() {
    if (switching) {
      submit({ instructions: "Investigate the linked GitHub check without a local command.", investigate_only: true });
      return;
    }
    const instructions = text.trim() || "Keep the requested behavior and use the revised file and check selection.";
    submit(revision ? { instructions, paths, checks } : { reason: text.trim() });
  }
  return <Dialog title={revision ? "Request a revised plan" : "Reject this plan?"} close={() => !decision.pending && close()}>
    <p>{revision ? `Revising version ${record.version}. You’ll review the new plan before anything runs.` :
      "This decision ends the current plan. The reason is stored with the task."}</p>
    {switchable && <label className="inline investigation-toggle">
      <input type="checkbox" checked={switching} disabled={decision.pending} onChange={e => switchMode(e.target.checked)} />
      Investigate without a local check
    </label>}
    {switching ? <p>Keep the existing files and remove the local commands. This creates an investigation where you can record a finding.
      The previous plan remains in Attempts.</p> : <>
    <label className="field">
      {revision ? "What should change?" : "Rejection reason"}
      <textarea data-autofocus disabled={decision.pending} aria-label={revision ? "Revision instructions" : "Rejection reason"}
        rows={revision ? 3 : 5} value={text} onChange={e => setText(e.target.value)} maxLength={revision ? 4000 : 2000}
        placeholder={revision ? (data.runtime.provider === "mock" ?
          "Replace `old text` with `new text` in `file.py`." : "Keep the public API and add a regression test.") : undefined} />
    </label>
    {targets.isLoading && <Loading>Getting file names…</Loading>}
    <ErrorBox error={targets.error} retry={() => targets.mutate()} />
    {targets.data && <fieldset className="revision-files" disabled={decision.pending}>
      <legend>Files allowed to change · {selected.length}/5</legend>
      {repo?.git_links && <p className="quiet">Git helpers and their targets are read-only and excluded here.</p>}
      {options.length > 6 && <input type="search" aria-label="Filter snapshot files" placeholder="Filter files…"
        value={filter} onChange={event => setFilter(event.target.value)} />}
      <div>
        {options.filter(p => p.toLowerCase().includes(filter.trim().toLowerCase())).map(path => {
          const checked = selected.includes(path);
          return <label key={path}>
            <input type="checkbox" checked={checked} disabled={!checked && selected.length >= 5}
              onChange={() => setPaths(checked ? selected.filter(p => p !== path) : [...selected, path])} />
            <code>{path}</code>{targets.data!.additions.includes(path) && <Badge>New</Badge>}
          </label>;
        })}
        {filter && !options.some(p => p.toLowerCase().includes(filter.trim().toLowerCase())) && <p>No matching files.</p>}
      </div>
      {!paths && original.length !== selected.length && <p className="warning ink">Some prior targets are unavailable. Choose a new scope.</p>}
    </fieldset>}
    {revision && <>
      <ReviewChecks values={commands} disabled={decision.pending} change={setChecks} />
      {changed && <div className="spread">
        <p className="quiet">Your selections override instructions for {paths && checks ? "files and checks" : paths ? "files" : "checks"}.</p>
        <Button variant="ghost" disabled={decision.pending} onClick={() => { setPaths(undefined); setChecks(undefined); }}>Reset</Button>
      </div>}
    </>}
    </>}
    <ErrorBox error={decision.error} />
    <div className="actions end">
      <Button disabled={decision.pending} onClick={close}>Cancel</Button>
      <Button variant={revision ? "primary" : "danger"} onClick={save} loading={decision.pending} disabled={!valid}>
        {switching ? "Start investigation" : revision ? "Create revision" : "Reject plan"}
      </Button>
    </div>
  </Dialog>;
}
