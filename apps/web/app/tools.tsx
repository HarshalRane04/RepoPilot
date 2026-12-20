import { useState } from "react";
import { ArrowUpRight, ChevronRight, FlaskConical, LogOut, Search, ShieldCheck } from "lucide-react";
import type {
  ActivitySummaryResponse, AuditLogItem, AuditLogPage, EvalReport, RunSummary, SecurityFindingResponse,
} from "../lib/api";
import { post, request } from "../lib/http";
import { useAction, useDebounced, useResource, useWorkspace } from "./data";
import { can, eventTone, formatDate, plain, repositoryName } from "./lib/workspace";
import { evaluationEvidenceModel, formatUsd } from "./lib/operator-console-state";
import { Badge, Button, CopyButton, Empty, ErrorBox, Loading, Notice, Pager, Title } from "./components/ui";
import { ServiceList } from "./navigation";

export default function Tools() {
  const { route } = useWorkspace();
  switch (route.view) {
    case "security": return <Security />;
    case "security-detail": return <Finding key={route.entityId} id={route.entityId} />;
    case "evaluations": return <Evaluations />;
    case "audit-logs": return <Audit />;
    default: return <Profile />;
  }
}

function Profile() {
  const { data } = useWorkspace();
  const { user, runtime } = data;
  const summary = useResource<ActivitySummaryResponse>("/activity/summary");
  const logout = useAction();
  return <div className="page">
    <Title title="Account" actions={<a href="#settings/display" className="btn">Appearance</a>} />
    <div className="split-detail">
      <article className="plan-content">
        <section>
          <h2>{user.username}</h2><p>{user.email}</p>
          <dl className="details-list">
            <div><dt>Role</dt><dd>{plain(user.role)}</dd></div>
            <div><dt>Authentication</dt><dd>{user.mode === "github-oauth" ? "GitHub OAuth" : "Local development"}</dd></div>
            <div><dt>Environment</dt><dd>{runtime.environment}</dd></div>
            <div><dt>Model</dt><dd>{runtime.provider} / {runtime.model}</dd></div>
            <div><dt>GitHub writes</dt><dd>{runtime.github_writes ? "Enabled" : "Disabled"}</dd></div>
          </dl>
          {user.mode === "github-oauth" ? <Button icon={LogOut} loading={logout.pending} onClick={() => logout.run(async () => {
            await post("/auth/logout");
            Object.keys(sessionStorage).filter(key => key.startsWith("pilot.") || key.startsWith("repopilot.scope."))
              .forEach(key => sessionStorage.removeItem(key));
            location.replace("/");
          })}>Sign out</Button> : <Notice>Development access is set by the local server. Keep this instance private.</Notice>}
          <ErrorBox error={logout.error} />
        </section>
        <section>
          <h2>Workspace history</h2>
          <ErrorBox error={summary.error} retry={() => summary.mutate()} />
          <dl className="details-list">{Object.entries(summary.data || {}).map(([key, count]) =>
            <div key={key}><dt>{plain(key)}</dt><dd>{count}</dd></div>)}</dl>
          <a className="text-link" href="#audit-logs">Audit log <ChevronRight size={14} /></a>
        </section>
      </article>
      <aside className="plan-side"><section><h3>Services</h3><ServiceList /></section></aside>
    </div>
  </div>;
}

function auditLink(item: AuditLogItem) {
  const id = item.entity_id ? encodeURIComponent(item.entity_id) : null;
  const route: Record<string, string> = { agent_run: "runs", issue: "issues", repository: "repositories",
    pull_request: "pull-requests", security_finding: "security" };
  if (id && route[item.entity_type]) return "#" + route[item.entity_type] + "/" + id;
  if (typeof item.metadata.run_id === "string") return "#runs/" + encodeURIComponent(item.metadata.run_id);
  return null;
}

function Audit() {
  const [query, search] = useState("");
  const [risk, setRisk] = useState("all");
  const [offset, change] = useState(0);
  const params = new URLSearchParams({ q: useDebounced(query), limit: "35", offset: String(offset), risk });
  const { data, error, mutate } = useResource<AuditLogPage>("/activity/audit?" + params);
  return <div className="page audit">
    <Title title="Audit log" description={data ? `${data.total.toLocaleString()} matching events · newest first` : "Search all recorded actions."} />
    <div className="filter-line">
      <label className="input-icon"><Search size={14} /><input aria-label="Search audit log" type="search" maxLength={120}
        placeholder="Action, actor, type or ID…" value={query} onChange={e => { search(e.target.value); change(0); }} /></label>
      <select aria-label="Filter audit records by risk" value={risk} onChange={e => { setRisk(e.target.value); change(0); }}>
        <option value="all">All risk scores</option><option value="low">0–29</option><option value="medium">30–69</option>
        <option value="high">70–100</option><option value="unknown">Unscored</option>
      </select>
    </div>
    <ErrorBox error={error} retry={() => mutate()} />
    {!data && !error && <Loading />}
    {data && <>
      {!data.items.length && <Empty title="No matching audit records" />}
      {data.items.map(item => {
        const target = auditLink(item);
        return <details className="audit-row" key={item.id}>
          <summary><ChevronRight size={14} /><code>{item.action}</code><span>{item.actor_id || item.actor_type}</span>
            <Badge tone={eventTone(item.result)}>{plain(item.result)}</Badge>
            <span>{item.risk_score == null ? "Unscored" : item.risk_score + "/100"}</span>
            <time dateTime={item.created_at}>{formatDate(item.created_at)}</time>
          </summary>
          <div>
            <div className="actions"><span>{plain(item.entity_type)}</span><code>{item.entity_id}</code>
              {target && <a className="text-link" href={target}>Open record <ArrowUpRight size={14} /></a>}
              <CopyButton value={item.id} label="Copy event ID" />
            </div>
            <pre>{JSON.stringify(item.metadata, null, 2)}</pre>
          </div>
        </details>;
      })}
      <Pager {...data} change={change} />
    </>}
  </div>;
}

const statuses = ["open", "acknowledged", "fixed", "false_positive"];
function Security() {
  const { scope } = useWorkspace();
  const [status, setStatus] = useState("open");
  const [offset, change] = useState(0);
  const params = new URLSearchParams({ status, limit: "31", offset: String(offset) });
  if (scope) for (const id of new Set([scope.id, ...scope.alias_ids || []])) params.append("repository_id", id);
  const findings = useResource<SecurityFindingResponse[]>("/security/findings?" + params, { refreshInterval: 30000 });
  const [show, toggle] = useState(false);
  const recommendation = useResource<{ enabled: boolean; summary: string; workflow_path: string; workflow_yaml: string }>(
    show ? "/security/codeql/recommendation" : null);
  return <div className="page">
    <Title title="Security" description="Review recorded findings by repository and patch. Scan completion is shown on each run."
      actions={<Button aria-expanded={show} onClick={() => toggle(!show)}>CodeQL setup</Button>} />
    {show && <section className="codeql">
      <ErrorBox error={recommendation.error} />
      {recommendation.data && <>
        <h3>{recommendation.data.workflow_path}</h3><p>{recommendation.data.summary}</p>
        <pre>{recommendation.data.workflow_yaml}</pre>
        <CopyButton value={recommendation.data.workflow_yaml} label="Copy suggested workflow" />
      </>}
    </section>}
    <div className="filters" role="group" aria-label="Finding status">
      {[...statuses, "all"].map(value => <button key={value} aria-pressed={status === value}
        onClick={() => { setStatus(value); change(0); }}>{plain(value)}</button>)}
    </div>
    <ErrorBox error={findings.error} retry={() => findings.mutate()} />
    {!findings.data && !findings.error && <Loading />}
    {findings.data && !findings.data.length && <Empty icon={ShieldCheck} title="No findings match this filter"
      action={<a href="#pull-requests" className="btn">Inspect scan evidence</a>}>
      Check individual runs for scan coverage and the patch they examined.
    </Empty>}
    {findings.data?.slice(0, 30).map(f => <a href={"#security/" + f.id} className="finding" key={f.id}>
      <Badge tone={eventTone(f.severity)}>{plain(f.severity)}</Badge> <strong>{f.tool}</strong> · {plain(f.status)}
      <p>{f.description}</p><code>{repositoryName(f.repository)} · {f.file_path}</code>
    </a>)}
    {!!findings.data && (offset > 0 || findings.data.length > 30) && <div className="pager">
      <Button disabled={!offset} onClick={() => change(offset - 30)}>Previous</Button>
      <Button disabled={findings.data.length <= 30} onClick={() => change(offset + 30)}>Next</Button>
    </div>}
  </div>;
}

function Finding({ id }: { id: string | null }) {
  const { data, refresh, notify } = useWorkspace();
  const path = "/security/findings/" + encodeURIComponent(id || "");
  const finding = useResource<SecurityFindingResponse>(id ? path : null);
  const f = finding.data;
  const [status, change] = useState("");
  const [reason, setReason] = useState("");
  const action = useAction();
  if (!id) return <Empty title="Missing finding ID" />;
  if (!f) return finding.error ? <div className="page"><ErrorBox error={finding.error} retry={() => finding.mutate()} /></div> : <Loading />;
  const different = status && status !== f.status;
  const required = status === "acknowledged" || status === "false_positive";
  return <div className="page">
    <Title title={f.tool} description={repositoryName(f.repository)} actions={<a href={`#runs/${f.run_id}?tab=checks`} className="btn">Inspect checks</a>} />
    <div className="split-detail">
      <article className="plan-content">
        <div className="actions"><Badge tone={eventTone(f.severity)}>{plain(f.severity)}</Badge><Badge>{plain(f.status)}</Badge></div>
        <p>{f.description}</p><code>{f.file_path}</code>
        {f.status_actor && <p>{f.status_actor} · {formatDate(f.status_changed_at)} · {f.status_reason}</p>}
      </article>
      {can(data.user.role, "write") && <aside className="plan-side">
        <label className="field">Status<select value={status || f.status} onChange={e => change(e.target.value)}>
          {statuses.map(value => <option key={value} value={value}>{plain(value)}</option>)}
        </select></label>
        <label className="field">Reason{required && " (required)"}<textarea rows={4} value={reason} maxLength={2000} onChange={e => setReason(e.target.value)} /></label>
        <Button variant="primary" loading={action.pending} disabled={!different || (required && !reason.trim())} onClick={() => action.run(async () => {
          await request(path + "/status", { method: "PATCH", body: { status, reason: reason.trim() || null } });
          await refresh(path, `/runs/${f.run_id}/review`);
          change(""); setReason("");
          notify("Finding updated.");
        })}>Save decision</Button>
        <ErrorBox error={action.error} />
      </aside>}
    </div>
  </div>;
}

function Evaluations() {
  const { data } = useWorkspace();
  const api = useResource<{ reports: EvalReport[] }>("/evals/reports");
  const runs = useResource<RunSummary[]>("/runs?limit=100");
  const [selection, select] = useState("");
  const [count, setCount] = useState(30);
  const action = useAction();
  const reports = api.data?.reports || [];
  const report = reports.find(r => r.id === selection) || reports[0];
  const { historical, live } = evaluationEvidenceModel(report, data.repositories.length, runs.data || []);
  const rate = (key: string) => {
    const n = report?.metrics[key];
    return typeof n === "number" ? Math.round(n * 1000) / 10 + "%" : "—";
  };
  return <div className="page">
    <Title title="Evaluations" description="Run the bundled fixture checks and compare them with recorded workspace activity." />
    <div className="split-detail">
      <article className="plan-content">
        {can(data.user.role, "admin") && <section>
          <h2>Local benchmark</h2>
          <p>Check fixture definitions and file coverage. This run does not exercise a live model.</p>
          <div className="actions">
            <label className="inline">Tasks<input type="number" min={1} max={31} value={count || ""} onChange={e => setCount(Number(e.target.value))} /></label>
            <Button variant="primary" icon={FlaskConical} loading={action.pending} disabled={count < 1 || count > 31 || !Number.isInteger(count)}
              onClick={() => action.run(async () => {
                await post("/evals/run", { benchmark_version: "v1-local", task_count: count });
                await api.mutate();
                select("");
              })}>Run evaluation</Button>
          </div>
          <ErrorBox error={action.error} />
        </section>}
        <ErrorBox error={api.error} retry={() => api.mutate()} />
        {api.isLoading && <Loading />}
        {report ? <section>
          <header><h2>Fixture results</h2>
            <select aria-label="Evaluation report" value={report.id} onChange={e => select(e.target.value)}>
              {reports.map(r => <option key={r.id} value={r.id}>{formatDate(r.created_at)} · {r.id.slice(0, 6)}</option>)}
            </select></header>
          <p>{historical.benchmarkVersion} · {historical.benchmarkTaskCount} tasks · {historical.fixtureRepositoryCount} fixture repositories</p>
          <dl className="details-list">
            <div><dt>Schema pass rate</dt><dd>{rate("fixture_schema_pass_rate")}</dd></div>
            <div><dt>File coverage</dt><dd>{rate("fixture_file_coverage_rate")}</dd></div>
            <div><dt>Fixture repository checks</dt><dd>{rate("fixture_repository_pass_rate")}</dd></div>
          </dl>
          <details className="disclosure"><summary><ChevronRight size={14} />Report JSON</summary>
            <pre>{JSON.stringify(report.metrics, null, 2)}</pre>
          </details>
        </section> : !api.isLoading && <Empty icon={FlaskConical} title="No reports yet" />}
      </article>
      <aside className="plan-side">
        <h3>Workspace activity</h3>
        <ErrorBox error={runs.error} retry={() => runs.mutate()} />
        {runs.data && <>
          <p>Latest {runs.data.length} runs. Averages include completed attempts with valid timestamps, including approval time. Mean cost excludes attempts without complete provider pricing.</p>
          <dl className="details-list">
            <div><dt>Repositories</dt><dd>{live.connectedRepositoryCount}</dd></div>
            <div><dt>Completed</dt><dd>{live.completedCount}</dd></div>
            <div><dt>Excluded</dt><dd>{live.excludedCount}</dd></div>
            <div><dt>Mean elapsed</dt><dd>{live.averageRuntimeLabel}</dd></div>
            <div><dt>Mean reported cost</dt><dd>{live.averageCost == null ? "—" : formatUsd(live.averageCost)}</dd></div>
          </dl>
        </>}
      </aside>
    </div>
  </div>;
}
