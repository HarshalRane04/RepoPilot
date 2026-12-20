import { useState } from "react";
import { ArrowRight, Check, ChevronRight, CircleSlash, FileCode2, GitBranch, GitCompareArrows, Pencil, Play, ShieldCheck, Terminal } from "lucide-react";
import dynamic from "next/dynamic";
import { post } from "../../lib/http";
import { useAction, useWorkspace } from "../data";
import { oneEdit, proposalMatches } from "../lib/review";
import { can, eventTone, formatDate, go, linkToTask, plain, repositoryFor } from "../lib/workspace";
import { Badge, Button, CopyButton, Dialog, ErrorBox, Loading, Notice } from "../components/ui";
import { SourceResults } from "../components/context";
import type { SourceRef } from "../lib/source";
import { OriginalCheck } from "./original-check";
import { PackageScripts } from "../components/review-checks";
import { checkWarnings } from "../lib/import";
import { useDesk } from "./desk";

const EditTask = dynamic(() => import("../snapshot-editor").then(module => module.EditTask), { loading: () => <Loading /> });

export function ImportRange() {
  const { issue } = useDesk();
  const plan = issue.plan?.plan;
  const base = plan?.source?.commit_sha;
  const revision = plan?.proposal?.revised_from;
  const { head_sha: head, excluded_changes: skipped, checkout, untracked_paths, omitted_untracked, omitted_manifests } =
    revision ?? plan?.proposal ?? {};
  if (!skipped && !head && !checkout && !omitted_manifests) return null;
  return <div className="inline import-range">
    {revision && <strong>Revised from</strong>}
    {checkout && base && <>
      <GitCompareArrows size={14} />{checkout === "staged" ? "Staged export" : "Working tree export"} against <code title={base}>{base.slice(0, 10)}</code>
      {!!untracked_paths?.length && <span title={untracked_paths.join(", ")}>· {untracked_paths.length} untracked in export</span>}
    </>}
    {head && base && <>
      <GitBranch size={14} />Exported range <code title={base}>{base.slice(0, 10)}</code>
      <ArrowRight size={13} /><code title={head}>{head.slice(0, 10)}</code>
      <CopyButton compact value={head} label="Copy exported head SHA" />
    </>}
    {!!omitted_manifests && <span className="warning ink">{omitted_manifests} config {omitted_manifests === 1 ? "file" : "files"} omitted · test selection may differ</span>}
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
  const investigate = canEdit && task.status === "needs_edits" && !!plan.execution_blocker && !plan.proposal;
  const revision = typeof plan.revision_instructions === "string" ? plan.revision_instructions : "";
  const rejection = typeof plan.rejection_reason === "string" ? plan.rejection_reason : "";
  return <div className="split-detail plan-layout">
    <article className="plan-content">
      <header><h2>{investigate ? "Investigate the issue" : plan.proposal?.kind === "exact" ? "Exact edit" : plan.proposal ? "Review supplied edits" : "Implementation plan"}</h2>
        {record.approval_status !== "waiting" && <Badge tone={eventTone(record.approval_status)}>{plain(record.approval_status)}</Badge>}</header>
      {decision?.decision === "escalate" && <Notice tone="warning">
        The worker can only run low-risk plans. Narrow this change or complete the high-risk work manually.
      </Notice>}
      {plan.execution_blocker && (investigate ?
        <OriginalCheck key={record.id} id={record.id} edit={setEditing} blocker={plan.execution_blocker} /> :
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
      <section className="scope-table">
        <h3><FileCode2 size={15} />{investigate ? "Suggested files" : "Write scope"} <span className="count">{files.length}</span></h3>
        {files.map(name => <div key={name}><code>{name}</code>
          {plan.proposal?.changed_files.some(file => file.path === name && file.change_type === "create") && <Badge tone="positive">New file</Badge>}
          {plan.tests_to_add?.includes(name) && <Badge>Test</Badge>}<CopyButton value={name} compact label="Copy file name" /></div>)}
        {!files.length && <p className="warning ink">Revise this plan to specify the files to change.</p>}
        <h3><Terminal size={15} />Checks to run</h3>
        {plan.working_directory && <div className="check-directory">Working directory
          <code>{plan.working_directory === "." ? "Repository root" : plan.working_directory}</code></div>}
        {plan.commands_to_run?.map((command, i) => <div key={i}><code>{command}</code><CopyButton value={command} compact label="Copy command" /></div>)}
        {!plan.commands_to_run?.length && <p className="warning ink">No validation command specified.</p>}
      </section>
      {review?.patch?.origin === "proposed" && review.patch.verified && plan.proposal?.patch_hash === review.patch.patch_hash &&
        <PackageScripts info={review.patch.package} commands={plan.commands_to_run || []} />}
      {!excerpt && plan.proposal && <a className="callout-link" href={link("changes")}>
        <GitCompareArrows size={17} />Inspect the patch <code>{plan.proposal.patch_hash.slice(0, 9)}</code><ArrowRight size={15} />
      </a>}
    </article>
    <aside className="plan-side">
      <section className="decision">
        <h3><ShieldCheck size={15} />Policy {decision && <Badge tone={eventTone(decision.decision)}>{plain(decision.decision)}</Badge>}</h3>
        <p>{decision?.reason || "No recorded policy decision."}</p>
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
        {writable && <PlanActions disableApprove={!!changed || !files.length || (!!plan.proposal && !review?.patch?.verified)}
          edit={canEdit && !plan.execution_blocker ? () => setEditing([]) : undefined} />}
      </section>
    </aside>
    <article className="plan-content plan-rationale">
      <List title="Intended changes" items={plan.intended_changes} />
      <List title="Validation" items={plan.validation_strategy} />
      <List title="Risks" items={plan.risk_notes} />
      <List title="Assumptions" items={plan.assumptions} />
      {plan.rollback_plan && <section><h3>Rollback</h3><p>{plan.rollback_plan}</p></section>}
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
      </section>
      <List title="Acceptance criteria" items={issue.triage?.acceptance_criteria} />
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
  const [text, setText] = useState("");
  const record = issue.plan;
  if (!writable || !record || !runId) return null;
  const path = "/plans/" + record.id;
  const proposal = !!record.plan.proposal;
  const waiting = task.status === "approval";
  const ready = task.status === "ready";
  const needsEdits = task.status === "needs_edits";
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
  function submitDecision() {
    if (!kind) return;
    void decision.run(async () => {
      await post(path + "/" + kind, kind === "revise" ? { instructions: text } : { reason: text });
      await reload();
      go(linkToTask(task, "plan"));
      notify(kind === "revise" ? "New plan ready for review." : "Plan rejected.");
      decide(null);
    });
  }
  return <div className="actions plan-actions">
    {(waiting || ready) && <Button variant="primary" icon={Play} loading={pending} disabled={!canRun} onClick={execute}>
      {waiting ? "Approve & run" : "Run approved plan"}</Button>}
    {waiting && <Button icon={Check} disabled={pending || !canApprove} onClick={() =>
      act(() => post(path + "/approve"), { message: "Plan approved. No execution queued." })}>Approve only</Button>}
    {edit && changeable && <Button icon={FileCode2} disabled={pending} onClick={edit}>Edit files</Button>}
    {canRevise && <Button icon={Pencil} disabled={pending} onClick={() => { decision.clear(); decide("revise"); setText(""); }}>Revise</Button>}
    {(waiting || needsEdits) && <Button variant="ghost" icon={CircleSlash} disabled={pending}
      onClick={() => { decision.clear(); decide("reject"); setText(""); }}>Reject</Button>}
    {proposal && !edit && ["cancelled", "blocked", "rejected"].includes(task.status) && !data.runtime.local_blocker &&
      <Button onClick={() => open("import")}>Import revised edits</Button>}
    {unverified && (waiting || ready) && <Notice tone="warning">
      {review ? "This patch does not match the plan. Reload the task before approval." : "Waiting for the verified patch."}
    </Notice>}
    {denied && changeable && <Notice tone="warning">Narrow the scope before execution. The worker only runs plans allowed by policy.</Notice>}
    {!data.runtime.queue_enabled && (waiting || ready) && <Notice tone="warning">Enable the run queue to execute a plan.</Notice>}
    {kind && <Dialog title={kind === "revise" ? "Request a revised plan" : "Reject this plan?"} close={() => !decision.pending && decide(null)}>
      <p>{kind === "revise" ? "Describe which files or checks to change. The new version requires approval." :
        "This decision ends the current plan. The reason is stored with the task."}</p>
      {kind === "revise" && data.runtime.provider === "mock" && <pre>{"Modify `file.py` only. Replace `old text` with `new text` in `file.py`.\nValidate with pytest"}</pre>}
      <textarea data-autofocus disabled={decision.pending} aria-label={kind === "revise" ? "Revision instructions" : "Rejection reason"}
        rows={5} value={text} onChange={e => setText(e.target.value)} maxLength={kind === "revise" ? 4000 : 2000} />
      <ErrorBox error={decision.error} />
      <div className="actions end">
        <Button disabled={decision.pending} onClick={() => decide(null)}>Cancel</Button>
        <Button variant={kind === "revise" ? "primary" : "danger"} onClick={submitDecision} loading={decision.pending} disabled={text.trim().length < 3}>
          {kind === "revise" ? "Create revision" : "Reject plan"}
        </Button>
      </div>
    </Dialog>}
  </div>;
}
