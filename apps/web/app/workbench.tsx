import dynamic from "next/dynamic";
import { useCallback, useEffect, useState, type KeyboardEvent } from "react";
import {
  Activity, ArrowUpRight, ChevronRight, FileDiff, FileText, GitBranch, History, ListChecks, Plug, RotateCw, ScrollText,
} from "lucide-react";
import type { PullRequestSummary, Review, TaskDetail, Timeline } from "../lib/api";
import { post } from "../lib/http";
import { useAction, useClock, useResource, useWorkspace } from "./data";
import { clients } from "./lib/handoff";
import { CodingSessions } from "./components/coding-sessions";
import { ReportLink } from "./components/report-link";
import { can, duration, failureReason, formatDate, go, isActive, latestEvent, linkToTask, repositoryName, safeGitHubLink, states, taskNumber, TASK_TABS, type TaskTab } from "./lib/workspace";
import { checkCount } from "./lib/review";
import { attemptLabel, superseded } from "./lib/attempts";
import { workerTime } from "./lib/stages";
import { Badge, Button, Empty, ErrorBox, Loading, Notice, Status } from "./components/ui";
import { Stages } from "./components/stages";
import { StopRun } from "./components/stop-run";
import { useTimeline } from "./use-timeline";
import { DeskContext, useDesk, type Desk } from "./work/desk";
import { Plan, PlanActions } from "./work/plan";
import { Changes } from "./work/changes";
import { Checks } from "./work/checks";
import { InvestigationEvidence } from "./work/check-finding";
import { ActivityLog, Trace } from "./work/activity";

const AgentHandoff = dynamic(() => import("./agent-handoff"));

type Target = { issueId?: string | null; runId?: string | null; prId?: string | null };
export default function Workbench({ issueId, runId, prId }: Target) {
  const pr = useResource<PullRequestSummary>(prId ? `/prs/${encodeURIComponent(prId)}/summary` : null);
  const attempt = runId || pr.data?.run_id;
  const run = useResource<Timeline>(attempt && !pr.data?.issue ? `/workspace/runs/${encodeURIComponent(attempt)}` : null);
  const id = issueId || pr.data?.issue?.id || run.data?.issue_id;
  const path = id ? `/workspace/tasks/${encodeURIComponent(id)}${attempt ? "?run_id=" + encodeURIComponent(attempt) : ""}` : null;
  const task = useResource<TaskDetail>(path, {
    refreshInterval: detail => isActive(detail?.task) ? 2300 : detail?.task.status === "ci" ? 15000 : 60000,
  });
  const error = pr.error || run.error || task.error;
  if (error && !task.data) return <div className="page"><ErrorBox error={error}
    retry={() => pr.error ? pr.mutate() : run.error ? run.mutate() : task.mutate()} /><a className="btn" href="#issues">Go to inbox</a></div>;
  if (run.data && !run.data.issue_id) return <div className="page"><Trace runId={run.data.id} /></div>;
  if (!issueId && !prId && !runId) return <Empty title="This link is missing an identifier" action={<a href="#issues" className="btn">Go to inbox</a>} />;
  if (!task.data || !path) return <Loading>Opening task…</Loading>;
  return <TaskPanel detail={task.data} path={path} error={error} prId={prId} attempt={attempt} />;
}

function TaskPanel({ detail, path, error, prId, attempt }: {
  detail: TaskDetail; path: string; error?: unknown; prId?: string | null; attempt?: string;
}) {
  const { route, data, refresh, notify, offline, setTaskHeader } = useWorkspace();
  const { task, history, issue } = detail;
  const action = useAction();
  const requested = route.taskTab ?? (prId ? "changes" : attempt ? "activity" : states[task.status]?.tab ?? "plan");
  const [selection, setSelection] = useState({ hash: route.hash, tab: requested });
  if (selection.hash !== route.hash) setSelection({ hash: route.hash, tab: requested });
  const tab = selection.hash === route.hash ? selection.tab : requested;
  const historical = !!attempt && history[0]?.id !== attempt;
  const runId = task.run_id;
  const live = isActive(task);
  const timelinePath = runId ? `/workspace/runs/${runId}` : null;
  const reviewPath = runId ? `/runs/${runId}/review` : null;
  const needsEvents = tab === "activity" || live || task.status === "blocked";
  const investigation = ["investigating", "investigated"].includes(task.status);
  const needsReview = !investigation && (tab === "changes" || tab === "checks" || !!task.pr_id || task.status === "publish" ||
    !!issue.plan?.plan.proposal);
  const events = useTimeline(task, needsEvents);
  const review = useResource<Review>(needsReview ? reviewPath : null, {
    refreshInterval: result => result?.checks.some(c =>
      [c.comparison, c.regression].some(item => item?.status === "queued" || item?.status === "running")) ?
      1600 : live ? 3500 : task.status === "ci" ? 15000 : 0,
  });
  const reload = useCallback(async () => {
    await refresh(...[path, timelinePath, reviewPath, prId && `/prs/${prId}/summary`, "/prs"].filter((p): p is string => !!p));
  }, [refresh, path, timelinePath, reviewPath, prId]);
  const page = route.hash.split("?")[0];
  useEffect(() => {
    setTaskHeader({ route: page, number: taskNumber(task.number), title: task.title, reload });
    return () => setTaskHeader();
  }, [page, setTaskHeader, task.number, task.title, reload]);

  useEffect(() => {
    if (!live && runId && needsReview && review.data && review.data.state !== task.state) void review.mutate();
  }, [task.state, live, runId, needsReview, review.data?.state]);

  const link = (to: TaskTab) => prId ? `#pull-requests/${prId}?tab=${to}` :
    attempt ? `#runs/${attempt}?tab=${to}` : linkToTask(task, to);
  const act: Desk["act"] = (job, options) => action.run(async () => {
    const start = location.hash;
    try {
      await job();
    } catch (error) {
      if (location.hash === start) document.getElementById("main")?.scrollTo(0, 0);
      throw error;
    } finally {
      await reload();
    }
    if (start !== location.hash) return;
    if (options?.message) notify(options.message);
    if (options?.to) {
      // The result, status and stop button sit above the tab strip on small screens.
      document.getElementById("main")?.scrollTo(0, 0);
      go(options.latest ? linkToTask(task, options.to) : link(options.to));
    }
  });
  const validPr = !prId || review.data?.pr?.id === prId;
  const value: Desk = {
    ...detail, historical, runId, tab, link, review: validPr ? review.data : undefined, events: events.data,
    writable: !historical && !error && !offline && validPr && can(data.user.role, "write"),
    pending: action.pending, act, reload,
  };
  return <DeskContext.Provider value={value}>
    <div className="page workbench wide">
      <TaskHeader />
      {historical && <Notice tone="warning" action={<a href={linkToTask(task, tab)} className="btn">Latest attempt</a>}>
        Earlier attempt. This view shows its own plan and evidence alongside the current task description.
      </Notice>}
      <ErrorBox error={error || action.error} retry={() => { action.clear(); void reload(); }} />
      <RunBar />
      <Tabs />
      <section className="task-content" role="tabpanel" id="task-panel" aria-labelledby={`tab-${tab}`} tabIndex={0}>
        {needsEvents && <ErrorBox error={events.error} retry={() => events.mutate()} />}
        {needsReview && <ErrorBox error={review.error} retry={() => review.mutate()} />}
        {review.data && !validPr && <Notice tone="danger">The linked PR is no longer the current record for this run.</Notice>}
        {tab === "plan" && <Plan key={issue.plan?.id || issue.id} />}
        {tab === "activity" && (events.data ? <ActivityLog key={events.data.id} timeline={events.data} /> :
          !runId ? <Empty title="No activity yet" /> : !events.error && <Loading />)}
        {tab === "trace" && (runId ? <Trace runId={runId} /> : <Empty title="No trace yet" />)}
        {["changes", "checks"].includes(tab) && (
          investigation ? <InvestigationEvidence /> :
          !runId ? <Empty title="Create a plan to start a run" /> :
          !review.data ? !review.error && <Loading>Loading evidence…</Loading> :
          validPr && (tab === "changes" ? <Changes key={review.data.patch?.patch_hash} review={review.data} />
            : <Checks key={review.data.run_id + review.data.patch?.patch_hash} review={review.data} />)
        )}
      </section>
    </div>
  </DeskContext.Provider>;
}

function TaskHeader() {
  const { issue, task, history, runId, review, link, historical, tab, reload } = useDesk();
  const client = issue.plan?.plan.coding_client;
  const [connect, setConnect] = useState(false);
  const { data } = useWorkspace();
  const local = data.runtime.environment === "local" && data.user.role === "owner" && !data.user.github_user_id;
  const gh = safeGitHubLink(review?.pr?.url);
  return <>
    <div className="task-path">
      <a className="task-repo" title={repositoryName(issue.repository)} href={"#repositories/" + issue.repository_id}><GitBranch size={14} /><span>{repositoryName(issue.repository)}</span></a>
      <ChevronRight size={13} /><code>{taskNumber(task.number)}</code>
      <ReportLink url={issue.reference_url} />
      {task.version && <Badge>Plan v{task.version}</Badge>}
      {issue.plan?.plan.submitted_via === "mcp" && <Badge><Plug size={12} />{client ? clients[client] + " via MCP" : "Submitted via MCP"}</Badge>}
      {issue.plan?.plan.agent_repair && <a className="text-link small" href={`#runs/${issue.plan.plan.agent_repair.run}?tab=checks`}>
        Repair of {issue.plan.plan.agent_repair.run.slice(0, 8)}</a>}
      {task.pr_number && (task.local ? <Badge>Local L-{task.pr_number}</Badge> : gh ?
        <a className="text-link" href={gh} target="_blank" rel="noreferrer">PR #{task.pr_number}<ArrowUpRight size={13} /></a> : <Badge>PR #{task.pr_number}</Badge>)}
      <div className="flex-spacer" />
      {local && !historical && <Button className="agent-link" title="Connect a coding tool" aria-label="Connect a coding tool"
        icon={Plug} variant="ghost" onClick={() => setConnect(true)}><span>Connect agent</span></Button>}
      {history.length > 1 && <label className="repo-picker history"><History size={14} /><span>Attempts</span> ({history.length})
        <select aria-label="View run attempt" value={runId || ""} onChange={e => go(
          e.target.value === history[0].id ? linkToTask(task, tab) : `runs/${e.target.value}?tab=${tab}`)}>
          {history.map((run, index) => <option key={run.id} value={run.id}>
            {index === 0 ? "Latest · " : ""}{attemptLabel(run)} · {formatDate(run.started_at)}
          </option>)}
        </select>
      </label>}
    </div>
    {connect && <AgentHandoff task={task} close={() => setConnect(false)} />}
    <div className="work-title"><h1>{task.title}</h1>
      {historical && superseded(history.find(attempt => attempt.id === runId))
        ? <Badge>Superseded</Badge> : <Status status={task.status} />}
    </div>
    {!["investigating", "investigated"].includes(task.status) &&
      <Stages task={task} link={link} approvedAt={issue.plan?.approved_at} />}
    {local && !historical && !connect && <CodingSessions view={tab === "activity" ? "history" : "task"}
      task={task.id} plan={task.plan_id} onReview={async () => {
        await reload();
        go(linkToTask(task, "changes"));
      }} />}
  </>;
}

function RunBar() {
  const { writable, task, events, act, pending, runId, link, tab, review } = useDesk();
  const { open } = useWorkspace();
  const now = useClock(isActive(task) ? 1000 : 30000);
  const blocked = task.status === "blocked";
  if (!runId) return null;
  if (isActive(task) || (blocked && ["running", "queued"].includes(task.dispatch || ""))) {
    return <div className="runbar" role="status">
      <Activity size={17} className="info ink" />
      <strong>{blocked ? "Worker has not reported progress" : latestEvent(task)}</strong>
      <code aria-live="off">{duration(workerTime(task, now))}</code><div className="flex-spacer" />
      <button className="text-link" onClick={() => open("status")}>Services</button>
      {writable && <StopRun key={runId} pending={pending} onStop={() => {
        void act(() => post(`/runs/${runId}/stop`), { message: "Run cancelled.", to: "activity" });
      }} />}
    </div>;
  }
  if (blocked && !task.pr_id) {
    const retryable = writable && task.approval_status === "approved" && ["failed", "blocked"].includes(task.dispatch || "");
    const failure = task.blocker || failureReason(events?.events);
    const message = tab === "checks" && task.failure_stage === "checks" && failure?.match(/^Check failed\. Inspect (.+) in Checks\.$/);
    return <div className="blocked-actions"><Notice tone="danger" action={<div className="actions">
      {!task.failure_stage && <button className="text-link" onClick={() => open("status")}>Services</button>}
      {tab !== "checks" && task.failure_stage === "checks" && <a href={link("checks")} className="btn">Inspect checks</a>}
      {tab !== "activity" && task.failure_stage === "edits" && <a href={link("activity")} className="btn">Inspect edits</a>}
      {tab !== "plan" && writable && <a href={link("plan")} className="btn">Review plan</a>}
      {retryable && <Button icon={RotateCw} loading={pending} onClick={() => act(() =>
        post(`/runs/${runId}/${task.state === "WAIT_FOR_APPROVAL" ? "execute" : "retry"}`),
        { to: "activity", latest: true })}>Retry run</Button>}
    </div>}>{message ? <>Run stopped when <code>{message[1]}</code> failed.</> :
      failure || `Run blocked at ${latestEvent(task)}. Inspect the activity log.`}</Notice></div>;
  }
  if (tab !== "plan" && task.status === "ready") return <PlanActions />;
  if (["activity", "plan"].includes(tab) && ["local_review", "ready_for_review", "publish", "reviewed", "ci"].includes(task.status)) {
    return <div className="runbar" role="status">
      <FileDiff size={16} /><span>{task.local ? "Local patch" : "Changes"}
        {review?.patch ? ` · ${review.patch.changed_files.length} ${review.patch.changed_files.length === 1 ? "file" : "files"}` : ""}
        {review?.validation && (review.validation.status === "incomplete"
          ? " · Incomplete checks"
          : review.validation.total ? ` · ${review.validation.passed}/${checkCount(review)} checks passed` : " · No checks")}</span>
      <div className="flex-spacer" /><a href={link("changes")} className="btn primary">{states[task.status].action === "View checks" ? "View changes" : states[task.status].action}</a>
    </div>;
  }
  return null;
}

const tabMeta = { plan: ["Plan", FileText], changes: ["Changes", FileDiff], checks: ["Checks", ListChecks],
  activity: ["Activity", Activity], trace: ["Trace", ScrollText] } as const;
function Tabs() {
  const { tab, link, review } = useDesk();
  function arrows(e: KeyboardEvent) {
    if (!["ArrowLeft", "ArrowRight", "Home", "End"].includes(e.key)) return;
    e.preventDefault();
    const n = TASK_TABS.length;
    const index = e.key === "Home" ? 0 : e.key === "End" ? n - 1 : (TASK_TABS.indexOf(tab) + (e.key === "ArrowRight" ? 1 : -1) + n) % n;
    document.getElementById("tab-" + TASK_TABS[index])?.focus();
    go(link(TASK_TABS[index]));
  }
  return <div className="tabs" role="tablist" aria-label="Task views" onKeyDown={arrows}>
    {TASK_TABS.map(key => {
      const [label, Icon] = tabMeta[key];
      return <a role="tab" id={"tab-" + key} key={key} href={link(key)} aria-selected={tab === key}
        aria-controls="task-panel" tabIndex={tab === key ? 0 : -1}>
        <Icon size={15} />{label}
        {key === "changes" && review?.patch && <span>{review.patch.changed_files.length}</span>}
        {key === "checks" && !!review?.validation.total && <span className={review.validation.failed ? "danger ink" : ""}>
          {review.validation.passed}/{checkCount(review)}</span>}
      </a>;
    })}
  </div>;
}
