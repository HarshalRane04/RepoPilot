import dynamic from "next/dynamic";
import { useState } from "react";
import { CheckCircle2, ChevronRight, CircleX, FileCode2, FileTerminal, GitPullRequest, Plug, RefreshCw, ShieldCheck, Terminal } from "lucide-react";
import type { Review } from "../../lib/api";
import { post } from "../../lib/http";
import { useAction, useResource, useWorkspace } from "../data";
import { can, duration, eventTone, formatDate, plain, repositoryFor, safeGitHubLink } from "../lib/workspace";
import { checkReferences, type SourceRef } from "../lib/source";
import { checkWarnings } from "../lib/import";
import { commandSummary, countSummary } from "../lib/checks";
import { CheckOutput } from "../components/check-output";
import { pullStatus } from "../lib/pulls";
import { ImportRange } from "./plan";
import { checkCount, evidenceFor } from "../lib/review";
import { ciAnalysisConclusion } from "../lib/operator-console-state";
import { Badge, Button, CopyButton, Dialog, Empty, ErrorBox, Loading, Notice } from "../components/ui";
import { DownloadFile } from "../components/download";
import { ShareUpdate } from "./share-update";
import { Comparison } from "./comparison";
import { useDesk } from "./desk";

const AgentHandoff = dynamic(() => import("../agent-handoff"));
const EditTask = dynamic(() => import("../snapshot-editor").then(module => module.EditTask), { loading: () => <Loading /> });

export function Checks({ review }: { review: Review }) {
  const { issue, task, link, writable } = useDesk();
  const { data } = useWorkspace();
  const [connect, setConnect] = useState(false);
  const [fix, setFix] = useState<{ check: Review["checks"][number]; references: SourceRef[] }>();
  const repo = repositoryFor(data.repositories, task.repository_id);
  const patch = review.patch;
  const canFix = writable && task.status === "blocked" && !task.pr_id && task.run_id === review.run_id &&
    ["failed", "blocked"].includes(task.dispatch || "") && repo?.snapshot && repo.index_id &&
    !data.runtime.local_blocker && can(data.user.role, "admin") && issue.plan && patch?.origin === "captured" &&
    patch.verified && patch.changed_files.length <= 5 && patch.changed_files.every(file => ["create", "modify"].includes(file.change_type));
  const compare = !!(writable && can(data.user.role, "admin") && !data.runtime.local_blocker && repo?.snapshot &&
    data.runtime.queue_enabled && patch?.verified && patch.origin === "captured" && issue.plan?.approval_status === "approved" &&
    !["queued", "running", "cancelled"].includes(task.status));
  if (fix && canFix && repo && patch) return <div className="repair">
    <EditTask repo={repo} close={() => setFix(undefined)} repair={{
      run: review.run_id, hash: patch.patch_hash, command: fix.check.command, references: fix.references,
    }} context={<CheckRow check={fix.check} runId={review.run_id} digest={patch.patch_hash} collapsed />} />
  </div>;
  const repairable = canFix && task.state === "FAILED" && task.dispatch === "failed" &&
    data.user.role === "owner" && data.user.mode === "local-dev-header-auth" && !data.user.github_user_id &&
    review.checks.find(check => check.current && check.status === "failed" && check.backend === "remote" && !!check.artifact_id);
  const { validation, scan, findings } = review;
  // The API lists recent results first. Read this patch in execution order.
  const checks = review.checks.filter(c => c.current).reverse().concat(review.checks.filter(c => !c.current));
  const planned = issue.plan?.plan.commands_to_run || [];
  const pending = review.pending_commands;
  const evidence = evidenceFor(review);
  return <div className="split-detail checks-page">
    <article className="plan-content">
      {connect && repairable && <AgentHandoff task={task} close={() => setConnect(false)} />}
      <header><h2>Validation</h2><Badge tone={eventTone(evidence.validation.state)} dot>{evidence.validation.label}</Badge></header>
      {review.patch && <p className="quiet small">Evidence for <a className="text-link mono" href={link("changes")}>{review.patch.patch_hash.slice(0, 12)}</a>
        {" · "}{validation.passed} of {checkCount(review)} {checkCount(review) === 1 ? "check" : "checks"} passed
        {pending.length > 0 && ` · ${pending.length} without a result`}</p>}
      <ImportRange />
      {checkWarnings(patch?.changed_files.map(item => item.path) || [], planned).map(message =>
        <Notice tone="warning" key={message}>{message}</Notice>)}
      {validation.reason && <p className="quiet small">{validation.reason}</p>}
      {!planned.length && !checks.length && <Empty icon={Terminal} title="No checks recorded" action={<a href={link("plan")} className="btn">Inspect plan</a>} />}
      <div className="check-list">
        {checks.map(check => <CheckRow key={check.id} check={check} runId={review.run_id}
          digest={check.current ? patch?.patch_hash : undefined}
          tests={check.current ? check.regression_tests : undefined}
          single={validation.total === 1}
          connect={repairable && check.id === repairable.id ? () => setConnect(true) : undefined}
          compare={compare && check.backend === "remote" && !!check.artifact_id}
          repair={canFix && check.current && ["failed", "blocked"].includes(check.status) ? references => setFix({ check, references }) : undefined} />)}
        {pending.map((name, i) => <div className="pending-check" key={i}><Terminal size={15} /><code>{name}</code>
          <Badge>{task.status === "running" ? "Awaiting result" : "Not run"}</Badge></div>)}
      </div>
      <section>
        <header><h2>Security scan</h2><Badge tone={eventTone(evidence.scan.state)} dot>{evidence.scan.label}</Badge></header>
        <p className="quiet">{scan.completed ?
          `${scan.scanned_files ?? "Unknown"} files scanned · ${scan.finding_count} findings · ${formatDate(scan.completed_at)}` :
          "No completed scan recorded for this patch."}</p>
        {findings.map(f => <a className="finding" href={"#security/" + f.id} key={f.id}>
          <Badge tone={eventTone(f.severity)}>{plain(f.severity)}</Badge> <strong>{f.tool}</strong> · {plain(f.status)}
          <p>{f.description}</p><code>{f.path}</code>
        </a>)}
      </section>
    </article>
    <aside className="plan-side">
      <section>
        <h3><GitPullRequest size={15} />{review.pr?.local ? "External checks" : "GitHub Actions"}</h3>
        {review.pr ? <CI pr={review.pr} /> : <p>No linked pull request. Sandbox checks run separately.</p>}
      </section>
      <section>
        <h3><ShieldCheck size={15} />Review requirements</h3>
        <dl className="details-list">
          <div><dt>Captured patch</dt><dd>{review.patch?.origin === "captured" && review.patch.verified ? "Verified" : "Pending"}</dd></div>
          <div><dt>Checks</dt><dd>{evidence.validation.label}</dd></div>
          <div><dt>Scan</dt><dd>{evidence.scan.label}</dd></div>
          <div><dt>Viewed files</dt><dd>{review.progress.viewed.length}/{review.patch?.changed_files.length ?? 0}</dd></div>
        </dl>
        <a href={link("changes")} className="btn">Inspect changes</a>
        {patch && <ShareUpdate issue={issue} review={review} />}
      </section>
    </aside>
  </div>;
}

function CheckRow({ check, runId, digest, repair, connect, compare, tests, collapsed, single }: {
  connect?: () => void;
  check: Review["checks"][number]; runId: string; digest?: string; repair?: (refs: SourceRef[]) => void; compare?: boolean; tests?: string[]; collapsed?: boolean; single?: boolean;
}) {
  const [open, setOpen] = useState(!collapsed && check.current && (single || check.status === "failed" || check.status === "blocked" || !!check.comparison || !!check.regression || !!tests?.length));
  const path = check.artifact_id ? `/runs/${runId}/artifacts/${check.artifact_id}` : null;
  const log = useResource<{
    command?: string; status?: string; working_directory?: string; stdout?: string; stderr?: string; patch_hash?: string;
  }>(open ? path : null, { revalidateOnFocus: false });
  const Icon = check.status === "passed" ? CheckCircle2 : check.status === "failed" ? CircleX : FileTerminal;
  const output = [log.data?.stdout, log.data?.stderr].filter(Boolean).join("\n");
  const stale = !!(log.data && ((digest && log.data.patch_hash !== digest) ||
    log.data.command !== check.command || log.data.status !== check.status));
  const directory = !stale && log.data?.working_directory;
  const failed = check.status === "failed";
  const count = log.data && !stale && check.status === "passed" ? countSummary(check.command, log.data.stdout, log.data.stderr) : null;
  const evidence = log.data && !stale &&
    <CheckOutput output={output} digest={digest} command={check.command} failed={failed} />;
  return <section className="check-row">
    <button onClick={() => setOpen(!open)} aria-expanded={open}>
      <ChevronRight size={14} className={open ? "turn" : ""} />
      <Icon size={16} className={`ink ${eventTone(check.status)}`} /><code>{check.command}</code>
      <span className="flex-spacer" />{!check.current && <Badge tone="warning">Earlier patch</Badge>}
      <span className="quiet mono">{duration(check.duration_ms)}</span>
      <Badge tone={eventTone(check.status)}>{plain(check.status)}</Badge>
    </button>
    {open && <div className="log-view">
      <div className="spread">
        <p>{check.backend === "remote" ? "Sandbox runner" : check.backend || "Unknown backend"}
          {check.summary && " · " + commandSummary(check.summary)}
          {count && " · " + count}
          {directory && directory !== "." && <> · <code title="Check directory">{directory}/</code></>}</p>
        <div className="actions">{connect && !stale && <Button icon={Plug} onClick={connect}>Repair with agent</Button>}
        {repair && !stale && <Button icon={FileCode2} onClick={() => repair(checkReferences(output, directory || undefined))}>{failed ? "Fix this patch" : "Edit patch & checks"}</Button>}</div>
      </div>
      {log.isLoading && <Loading>Fetching command output…</Loading>}
      <ErrorBox error={log.error} retry={() => log.mutate()} />
      {stale && <Notice tone="warning">This log does not match the recorded patch, command or result. Inspect the downloaded record before using it.</Notice>}
      {failed && evidence}
      {!collapsed && digest && !stale && ["failed", "passed"].includes(check.status) &&
        <Comparison check={check} runId={runId} digest={digest} output={output} tests={tests} enabled={!!compare && !!log.data && !log.error} />}
      {!failed && evidence}
      <div className="actions">
        {output && !stale && <CopyButton value={output} label="Copy output" />}
        {path && <DownloadFile path={path} label="Download log" filename={`check-${check.id.slice(0, 8)}.json`} />}
      </div>
    </div>}
  </section>;
}

type Analysis = { summary: string; failure_reasons: string[]; root_cause?: string; failing_command?: string; proposed_fix_path?: string };
function CI({ pr }: { pr: NonNullable<Review["pr"]> }) {
  const { data } = useWorkspace();
  const { writable, act, issue, pending, task } = useDesk();
  const [kind, setKind] = useState<"logs" | "revision" | null>(null);
  const [content, setContent] = useState("");
  const [conclusion, setConclusion] = useState<string>(ciAnalysisConclusion(pr.ci_status));
  const [analysis, setAnalysis] = useState<Analysis>();
  const action = useAction();
  const gh = safeGitHubLink(pr.url);
  return <>
    {pr.local ? <p>Only the local sandbox ran. You can inspect a separate CI log without changing these results.</p> : <>
      <Badge tone={eventTone(pr.ci_status)}>{pr.ci_status ? plain(pr.ci_status) : "No CI update"}</Badge>
      {pr.github && <>
        <p>Published <code>{pr.github.published_head.slice(0, 9)}</code> · {formatDate(pr.github.checked_at)}</p>
        {pr.github.warnings.map(warning => <Notice tone="warning" key={warning}>{warning}</Notice>)}
        {pr.failure && <p className="danger ink">{pr.failure}</p>}
        {pr.github.checks.length > 0 && <details className="pull-delta">
          <summary>{pr.github.checks.length} GitHub results</summary>
          {pr.github.checks.map((check, index) => {
            const result = pullStatus(check.status);
            return <div key={index} className="pull-check">
              <Badge dot tone={result.tone}>{result.label}</Badge><span>{check.name}</span>
            </div>;
          })}
        </details>}
      </>}
      {writable && !["closed", "cancelled"].includes(task.status) && <Button icon={RefreshCw} loading={pending}
        onClick={() => void act(() => post(`/prs/${pr.id}/sync`))}>Refresh GitHub checks</Button>}
      {gh && <p><a href={gh + "/checks"} className="text-link" target="_blank" rel="noreferrer">Check PR #{pr.number} on GitHub</a></p>}
    </>}
    {writable && can(data.user.role, "admin") && <Button onClick={() => { setContent(""); setKind("logs"); }}>{pr.local ? "Analyze pasted logs" : "Analyze CI logs"}</Button>}
    {analysis && <div className="analysis">
      <Badge>Supplied logs</Badge>
      <p>{analysis.root_cause || analysis.summary}</p><code>{analysis.failing_command}</code>
      <p>{analysis.proposed_fix_path}</p>
      {analysis.failure_reasons.map((reason, i) => <p key={i}>{reason}</p>)}
    </div>}
    {writable && !pr.local && !issue.plan?.plan.proposal && ciAnalysisConclusion(pr.ci_status) === "failure" &&
      <Button onClick={() => { setContent(""); setKind("revision"); }}>Create revision plan</Button>}
    {kind && <Dialog title={kind === "logs" ? "Analyze CI logs" : "Plan a revision"} close={() => setKind(null)}>
      {kind === "logs" ? <>
        <Notice>Analyze pasted output locally. This records an analysis without changing GitHub, CI status or review readiness. Remove secrets first.</Notice>
        <label className="field">Reported result<select value={conclusion} onChange={e => setConclusion(e.target.value)}>
          {["unknown", "pending", "success", "failure", "skipped", "cancelled"].map(status =>
            <option key={status} value={status}>{plain(status)}</option>)}
        </select></label>
      </> : <p>Use the recorded failure to plan a replacement from the original source. The existing PR stays unchanged.</p>}
      <textarea data-autofocus value={content} rows={9} maxLength={kind === "logs" ? 50000 : 4000}
        onChange={e => setContent(e.target.value)} aria-label={kind === "logs" ? "CI output" : "Revision instructions"} />
      <ErrorBox error={action.error} />
      <Button variant="primary" loading={action.pending} disabled={!content.trim()} onClick={() => {
        if (kind === "logs") void action.run(async () => {
          const result = await post<Analysis>(`/prs/${pr.id}/ci`, { workflow_name: "github-actions", conclusion, log_text: content });
          setAnalysis(result);
          setKind(null);
          setContent("");
        });
        else {
          setKind(null);
          void act(() => post(`/prs/${pr.id}/revision-plan`, { instructions: content }), { to: "plan", latest: true });
        }
      }}>{kind === "logs" ? "Analyze evidence" : "Create revision"}</Button>
    </Dialog>}
  </>;
}
