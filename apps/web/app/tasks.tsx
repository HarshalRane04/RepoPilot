import { Activity, ArrowRight, Bookmark, CheckCheck, Circle, Filter, Inbox as InboxIcon, List, PanelsTopLeft, Plus, Search, X } from "lucide-react";
import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { SessionList, useCodingSessions } from "./components/coding-sessions";
import type { QueueView, Task } from "../lib/api";
import { useClock, useDebounced, useQueue, useWorkspace } from "./data";
import { can, duration, filters, isActive, latestEvent, linkToTask, QUEUE_VIEWS, repositoryFor, repositoryLabel, repositoryName, states, taskNumber } from "./lib/workspace";
import { allowCharacterKey } from "./lib/shortcuts";
import { reportSource } from "./lib/reports";
import { editSource } from "./lib/agents";
import { workerTime } from "./lib/stages";
import { Button, Empty, ErrorBox, Loading, Pager, Relative, Status, Title } from "./components/ui";
import { useSavedViews } from "./use-saved-views";
import { ViewButton, openView } from "./saved-views";
import { sameFilters, type ListState, type SavedView } from "./lib/views";
import { RunFocus } from "./run-focus";
import { Stages } from "./components/stages";

export function Inbox() { return <TaskList />; }
export function Agents() { return <TaskList agents />; }

const groups: Array<{ title: string; statuses: Task["status"][] }> = [
  { title: "Needs you", statuses: ["blocked", "approval", "needs_plan", "ready", "needs_info", "needs_edits", "investigating"] },
  { title: "In progress", statuses: ["running", "queued", "ci"] },
  { title: "Ready for review", statuses: ["publish", "local_review", "ready_for_review"] },
  { title: "Done", statuses: ["reviewed", "investigated", "cancelled", "closed", "rejected"] },
];

// Resolve a saved filter before mounting the queue. An unavailable saved
// repository must never turn a narrow request into an all-repositories query.
function TaskList({ agents = false }: { agents?: boolean }) {
  const { data, scope, setScope, route } = useWorkspace();
  const { views } = useSavedViews();
  const id = route.params.get("saved");
  const saved = views.find(v => v.id === id && v.agents === agents);
  const owner = JSON.stringify([data.user.username, route.hash, agents]);
  const [initial] = useState<{ repository: string | null; list: ListState }>(() => {
    const prior = window.history.state?.repoPilotQueue;
    if (prior?.owner === owner) return { repository: prior.scope ?? null, list: prior.state };
    if (saved) return { repository: saved.repository, list: listFrom(saved) };
    return { repository: scope?.id || null,
      list: { view: QUEUE_VIEWS.find(x => x === route.params.get("view")) || "all", query: "", offset: 0, compare: false } };
  });
  const repo = repositoryFor(data.repositories, initial.repository);
  const invalid = id !== null && !saved;
  const missing = (!!saved?.repository && !repositoryFor(data.repositories, saved.repository)) || (!!initial.repository && !repo);
  const [ready, setReady] = useState(!missing && !invalid && scope?.id === repo?.id);
  useLayoutEffect(() => {
    if (invalid || missing) setReady(false);
    else if (!ready) {
      setScope(repo?.id || null);
      setReady(true);
    }
  }, [repo?.id, ready, invalid, missing, setScope]);
  if (invalid || missing) return <div className="page">
    <Title title={agents ? "Agents" : "Inbox"} actions={<ViewButton />} />
    <Empty icon={Bookmark} title={invalid ? "Saved view unavailable" : "Repository unavailable"}
      action={<a className="btn" href={agents ? "#agent-runs" : "#issues"}>Open {agents ? "Agents" : "Inbox"}</a>}>
      {invalid ? "This view was removed or belongs to a different browser or account." : "Choose another view or check your repository access."}
    </Empty>
  </div>;
  return ready ? <TaskQueue agents={agents} owner={owner} initial={initial.list} saved={saved} /> : <Loading />;
}

function listFrom({ view, query, offset, compare, selected }: SavedView) {
  return { view, query, offset, compare, selected };
}

function TaskQueue({ agents, owner, initial, saved }: {
  agents: boolean; owner: string; initial: ListState; saved?: SavedView;
}) {
  const { data, scope, setScope, route, characterKeys } = useWorkspace();
  const [state, set] = useState(initial);
  const { view, query, offset, compare, selected } = state;
  const search = useDebounced(query);
  const filter = (next: Partial<ListState>) => set(prev => ({ ...prev, offset: 0, selected: undefined, ...next }));
  const focus = agents && !compare;
  const previous = useRef(scope?.id);
  const list = useRef<HTMLDivElement>(null);
  const settings = { ...state, repository: scope?.id || null, agents };
  useEffect(() => {
    if (!saved) return;
    function restore() {
      if (!saved) return;
      const repo = repositoryFor(data.repositories, saved.repository);
      if (saved.repository && !repo) return;
      previous.current = repo?.id;
      setScope(repo?.id || null);
      set(listFrom(saved));
      document.getElementById("main")?.scrollTo(0, 0);
    }
    window.addEventListener("pilot:restore-view", restore);
    return () => window.removeEventListener("pilot:restore-view", restore);
  }, [saved, setScope, data.repositories]);
  const { data: queue, error, mutate } = useQueue(view, search, scope, offset, 40, agents);
  const active = queue?.counts.active ?? data.queue.counts.active;
  const showSessions = agents && !query && offset === 0 && (view === "all" || view === "active");
  const feed = useCodingSessions({ repository: scope ? [scope.id, ...(scope.alias_ids || [])] : undefined }, showSessions);
  const cli = (showSessions && !feed.error && feed.data?.sessions.filter(s => s.status === "running").length) || 0;
  const live = [
    cli && `${cli} CLI ${cli === 1 ? "session" : "sessions"}`,
    active && `${active} worker ${active === 1 ? "run" : "runs"}`,
  ].filter(Boolean).join(" · ");
  const now = useClock(agents && active ? 1000 : 30_000);
  useEffect(() => {
    if (previous.current !== scope?.id) {
      previous.current = scope?.id;
      filter({});
    }
  }, [scope?.id]);
  useEffect(() => {
    if (window.location.hash !== route.hash || search !== query) return;
    try {
      window.history.replaceState({ ...window.history.state, repoPilotQueue: { owner, scope: scope?.id, state } }, "");
    } catch { /* Restricted history should not prevent a developer from using the queue. */ }
  }, [state, owner, query, search, scope?.id, route.hash]);
  useEffect(() => {
    if (queue && queue.offset > 0 && queue.offset >= queue.total) {
      filter({ offset: Math.max(0, Math.floor((queue.total - 1) / queue.limit) * queue.limit) });
    }
  }, [queue]);
  useEffect(() => {
    if (!characterKeys) return;
    function move(e: KeyboardEvent) {
      if (!["j", "k"].includes(e.key) || !allowCharacterKey(e)) return;
      const rows = Array.from(list.current?.querySelectorAll<HTMLElement>(".row-link") || []);
      if (rows.length === 0) return;
      e.preventDefault();
      let focused = rows.findIndex(row => row === document.activeElement);
      if (focused < 0) focused = rows.findIndex(row => row.getAttribute("aria-pressed") === "true");
      const next = rows[Math.min(rows.length - 1, Math.max(0, focused + (e.key === "j" ? 1 : -1)))];
      next.focus();
      if (next.dataset.id) next.click();
    }
    window.addEventListener("keydown", move);
    return () => window.removeEventListener("keydown", move);
  }, [characterKeys]);
  const counts = queue?.counts;
  const controls: QueueView[] = agents ? ["all", "active", "blocked", "review", "done"] : ["all", "attention", "active", "review", "waiting", "done"];
  if (!controls.includes(view)) controls.push(view);
  const items = queue?.items ?? [];
  const newTask = can(data.user.role, "write") && <a className="btn primary" href="#new-task"><Plus size={15} />New task</a>;
  const render = (task: Task) => agents ? <AgentRow key={task.id} task={task} now={now} /> : <TaskRow key={task.id} task={task} now={now} />;
  const reset = () => { setScope(null); filter({ query: "", view: "all" }); };
  const layouts = agents && <div className="segments" role="group" aria-label="Agent layout">
    <button aria-pressed={focus} onClick={() => set(prev => ({ ...prev, compare: false }))}><PanelsTopLeft size={14} />Focus</button>
    <button aria-pressed={compare} onClick={() => set(prev => ({ ...prev, compare: true }))}><List size={14} />Compare</button>
  </div>;
  return <div className={`page task-list${agents ? " wide agents" : ""}`}>
    <Title title={agents ? "Agents" : "Inbox"} actions={<>{layouts}{newTask}</>}
      description={agents ? <span className="inline"><i className={live ? "dot info pulse" : "dot"} />
        {live ? live + " in progress" : showSessions && !feed.error ? "No active runs" : "No worker runs in progress"}
        {scope && ` in ${scope.name}`}</span> : undefined} />
    {showSessions && <SessionList view={view === "active" ? "active" : "agents"} feed={feed} />}
    <div className="filter-line">
      <div className="filters" role="group" aria-label="Task status">
        {controls.map(v => <button key={v} aria-pressed={v === view} onClick={() => filter({ view: v })}>
          {agents && v === "all" ? "Latest runs" : filters[v]}
          {counts && <span>{counts[v] + (v === "active" ? cli : 0)}</span>}
        </button>)}
      </div>
      <div className="filter-actions">
        <label className="input-icon"><Search size={14} /><input type="search" value={query} maxLength={120} aria-label="Filter tasks"
          placeholder="Filter tasks…" title="Search tasks, repositories, linked issues, run IDs and base revisions" onChange={e => filter({ query: e.target.value })} /></label>
        <label className="compact-select" title={scope ? repositoryName(scope) : "Filter tasks by repository"}>
          <Filter size={15} /><select value={scope?.id || ""} aria-label="Filter tasks by repository"
            onChange={e => setScope(e.target.value || null)}>
            <option value="">All repositories</option>
            {data.repositories.map(repo => <option key={repo.id} value={repo.id}>{repositoryName(repo)} · {repo.last_indexed_sha?.slice(0, 7) || "Unindexed"}</option>)}
          </select>
        </label>
        <ViewButton settings={settings} />
      </div>
    </div>
    {(saved || scope) && <div className="queue-scope">
      {saved && <span className="saved-title"><Bookmark size={13} />{saved.name}
        {!sameFilters(saved, settings) && <button onClick={() => openView(saved)}>Restore filters</button>}
      </span>}
      {scope && <button className="scope-pill" onClick={() => setScope(null)}>{repositoryLabel(scope, data.repositories)} <X size={13} /></button>}
    </div>}
    <ErrorBox error={error} retry={() => mutate()} />
    {!queue && !error && <Loading />}
    {queue && !items.length && !(view === "active" && cli) && <Empty icon={agents ? Activity : view === "attention" ? CheckCheck : InboxIcon}
      title={!data.queue.total ? "No tasks yet" : view === "attention" ? "Nothing needs attention" :
        agents && view === "active" && !query ? "No active runs" : "No matching tasks"}
      action={data.queue.total ? agents && view === "active" && !query ?
        <Button onClick={() => filter({ view: "all" })}>Show latest runs</Button> : <Button onClick={reset}>Show all tasks</Button> : newTask}>
      {!data.queue.total ? "Start a task from a repository or import a change to run its checks." :
        agents && view === "active" && !query ? "Open Latest runs to see submitted proposals and finished checks." : "Change the filter or start a new task."}
    </Empty>}
    <div ref={list} className="queue">
      {focus && !!items.length && <RunFocus items={items} now={now} stale={!!error} selected={selected}
        select={selection => set(prev => ({ ...prev, selected: selection }))} />}
      {agents && compare && !!items.length && <div className="agent-heading">
        <span>Task</span><span>Last recorded step</span><span>Run stages</span><span>Worker time</span>
      </div>}
      {agents ? compare && items.map(render) : view === "all" ? groups.map(group => {
        const subset = items.filter(t => group.statuses.includes(t.status));
        return subset.length ? <section key={group.title} className="task-group"><h2>{group.title}<span>{subset.length}</span></h2>
          {subset.map(render)}</section> : null;
      }) : items.map(render)}
    </div>
    {queue && <Pager {...queue} change={page => {
      filter({ offset: page });
      document.getElementById("main")?.scrollTo(0, 0);
    }} />}
    {agents && compare && !!items.length && <p className="legend quiet"><span><Circle size={11} /> No event</span>
      <span><i className="dot info" /> Recorded</span><span><i className="dot warning" /> Waiting</span>
      <span><i className="dot danger" /> Blocked</span>Latest attempt per task. Open a run for history.</p>}
  </div>;
}

function Identity({ task }: { task: Task }) {
  const { data } = useWorkspace();
  const repo = repositoryFor(data.repositories, task.repository_id);
  const reference = reportSource(task.reference_url);
  return <span className="identity">
    <strong>{task.title}</strong>
    <small><span>{repositoryName(repo)}</span><code>{taskNumber(task.number)}</code>
      {reference && <span title={reference.url}>{reference.label}</span>}
      {task.pr_number && <code>{task.local ? "L-" : "PR #"}{task.pr_number}</code>}
      {task.version && <span>v{task.version}</span>}
      {task.source_ref && <code title={"Base · " + task.source_ref}>@{task.source_ref.slice(0, 7)}</code>}
      {editSource(task) && <span>{editSource(task)}</span>}</small>
  </span>;
}

function TaskRow({ task, now }: { task: Task; now: number }) {
  return <a className="row-link task-row" href={linkToTask(task)}>
    <i className={`dot ${states[task.status]?.tone}${isActive(task) ? " pulse" : ""}`} />
    <Identity task={task} />
    <Status status={task.status} />
    <Relative date={task.updated_at} now={now} />
    <span className="row-action">{states[task.status]?.action}<ArrowRight size={13} /></span>
  </a>;
}

function AgentRow({ task, now }: { task: Task; now: number }) {
  const ms = workerTime(task, now);
  return <article className="agent-row">
    <a className="row-link agent-title" href={linkToTask(task, "activity")}>
      <Activity size={16} className={isActive(task) ? "info ink" : "quiet"} />
      <Identity task={task} />
    </a>
    <a className="agent-status" href={linkToTask(task)}>
      <Status status={task.status} /><small title={latestEvent(task)}>{latestEvent(task)}</small>
    </a>
    <Stages task={task} compact />
    <span className="elapsed">
      <code>{duration(ms)}</code>
      <Relative date={task.updated_at} now={now} />
    </span>
  </article>;
}
