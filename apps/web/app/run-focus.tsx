import { Activity, ArrowLeft, ArrowRight, ChevronLeft, ChevronRight, Clock3, Cpu, FileDiff, GitBranch, Terminal, X } from "lucide-react";
import { useEffect, useMemo, useRef, useState, useSyncExternalStore } from "react";
import type { RunScope, Task, Timeline } from "../lib/api";
import { post } from "../lib/http";
import { useAction, useWorkspace } from "./data";
import { ReportLink } from "./components/report-link";
import { eventLabel, eventStatus, eventTime } from "./lib/activity";
import { awaitingUsage, currentActivity, distinctRefs, editSource, preferredTask, type Lane } from "./lib/agents";
import { workerTime } from "./lib/stages";
import { can, duration, eventTone, formatDate, isActive, latestEvent, linkToTask, plain, repositoryFor, repositoryName, states, taskNumber } from "./lib/workspace";
import { CopyButton, ErrorBox, IconButton, Loading, Status } from "./components/ui";
import { Stages } from "./components/stages";
import { RunTiming } from "./components/run-timing";
import { StopRun } from "./components/stop-run";
import { useTimeline } from "./use-timeline";

const narrow = () => window.matchMedia("(max-width: 950px)");
function subscribe(change: () => void) {
  const media = narrow();
  media.addEventListener("change", change);
  return () => media.removeEventListener("change", change);
}

export function RunFocus({ items, now, selected, select, stale }: {
  items: Task[]; now: number; selected?: string; select: (id?: string) => void; stale: boolean;
}) {
  const { data } = useWorkspace();
  const mobile = useSyncExternalStore(subscribe, () => narrow().matches, () => false);
  const focus = preferredTask(items, selected);
  const refs = useMemo(() => distinctRefs(items), [items]);
  const showPanel = focus && (!mobile || selected === focus.id);
  const panel = useRef<HTMLDivElement>(null);
  const list = useRef<HTMLDivElement>(null);
  const previous = useRef(selected);
  const position = focus ? items.indexOf(focus) : -1;

  useEffect(() => {
    if (mobile && showPanel) {
      panel.current?.focus({ preventScroll: true });
      document.getElementById("main")?.scrollTo({ top: 0 });
    } else if (!mobile) {
      if (panel.current) panel.current.scrollTop = 0;
    } else if (previous.current) {
      const buttons = list.current?.querySelectorAll<HTMLButtonElement>("button");
      const back = Array.from(buttons || []).find(button => button.dataset.id === previous.current);
      back?.focus();
    }
    previous.current = selected;
  }, [selected, focus?.id, mobile, showPanel]);

  useEffect(() => {
    if (mobile || !list.current || position < 0) return;
    const button = list.current.children[position];
    if (button) button.scrollIntoView({ block: "nearest" });
  }, [mobile, position, focus?.id]);

  if (!focus) return null;
  return <div className={`run-focus${mobile && showPanel ? " isolated" : ""}`}>
    <div className="run-list" ref={list}>
      {items.map(task => {
        const ms = workerTime(task, now);
        const repo = repositoryFor(data.repositories, task.repository_id);
        const active = isActive(task);
        const reference = refs.get(task.id);
        return <button key={task.id} data-id={task.id} className="row-link run-item"
          onClick={() => select(task.id)} aria-pressed={showPanel && task.id === focus.id}
          aria-controls={showPanel && task.id === focus.id ? "focused-run" : undefined}>
          <span className="run-item-meta">
            <code>{taskNumber(task.number)}</code><span title={repositoryName(repo)}>{repositoryName(repo)}</span>
            {reference && <code className="run-base" title={reference.title}>{reference.short}</code>}
            {ms != null && <code className={active ? "ink info" : ""}><Clock3 size={12} />{duration(ms)}</code>}
          </span>
          <strong title={task.title}>{task.title}</strong>
          <span className="run-item-status"><Status status={task.status} />
            <small title={latestEvent(task)}>
              {active || task.status === "blocked" ? latestEvent(task) : editSource(task) || latestEvent(task)}
            </small></span>
        </button>;
      })}
    </div>
    {showPanel && <div className="run-inspector" ref={panel} tabIndex={mobile ? -1 : 0} id="focused-run"
      role="region" aria-label="Run details">
      {mobile && <div className="spread back-to-runs">
        <button className="text-link" onClick={() => select(undefined)}><ArrowLeft size={15} />All results</button>
        <div className="inline">
          <IconButton label="Previous task" icon={ChevronLeft} disabled={position === 0} onClick={() => select(items[position - 1].id)} />
          <span className="mono quiet">{position + 1} / {items.length}</span>
          <IconButton label="Next task" icon={ChevronRight} disabled={position + 1 === items.length} onClick={() => select(items[position + 1].id)} />
        </div>
      </div>}
      <Inspector key={focus.run_id || focus.id} task={focus} now={now} stale={stale} />
    </div>}
  </div>;
}

function Inspector({ task, now, stale }: { task: Task; now: number; stale: boolean }) {
  const { data, offline, refresh, notify } = useWorkspace();
  const { data: timeline, error, mutate } = useTimeline(task);
  const action = useAction();
  const [lane, setLane] = useState<Lane>();
  const live = isActive(task);
  const stoppable = live || (task.status === "blocked" && ["running", "queued"].includes(task.dispatch || ""));
  const run = task.run_id;
  const model = timeline?.models.at(-1);
  const repo = repositoryFor(data.repositories, task.repository_id);
  const inspect = task.status === "blocked" && task.failure_stage === "checks" ? "Inspect checks" :
    task.status === "blocked" && task.failure_stage === "edits" ? "Inspect edits" : states[task.status].action;

  function stop() {
    if (!run || stale || offline) return;
    void action.run(async () => {
      try {
        await post(`/runs/${run}/stop`);
        notify(`Stopped ${taskNumber(task.number)}.`);
      } finally {
        await refresh(`/workspace/runs/${run}`, `/workspace/tasks/${task.id}`);
      }
    });
  }

  return <article aria-label="Selected task">
    <div className="spread run-ref">
      <div className="inline">
        <a className="text-link" href={`#repositories/${task.repository_id}`}><GitBranch size={13} />{repositoryName(repo)}</a>
        <code>{taskNumber(task.number)}</code>
        {task.version && <code>v{task.version}</code>}
        {task.source_ref && <code title={"Base · " + task.source_ref}>@{task.source_ref.slice(0, 7)}</code>}
      </div>
      {run && <div className="inline"><code title={run}>{run.slice(0, 8)}</code><CopyButton compact value={run} label="Copy run ID" /></div>}
    </div>
    <h2><a href={linkToTask(task)}>{task.title}</a></h2>
    <ReportLink url={task.reference_url} />
    <div className="spread inspector-actions">
      <div className="inline"><Status status={task.status} />
        {editSource(task) && <span className="quiet small">{editSource(task)}</span>}
      </div>
      <div className="actions">
        {stoppable && can(data.user.role, "write") && !offline && !stale && <StopRun pending={action.pending} onStop={stop} />}
        <a className="btn primary" href={linkToTask(task)}>{inspect}<ArrowRight size={14} /></a>
      </div>
    </div>
    <ErrorBox error={action.error || error} retry={() => { action.clear(); void mutate(); }} />
    <Stages task={task} />
    {(stoppable || task.status === "blocked") && <section className={`run-outcome ${states[task.status].tone}`} role="status">
      <i className={live && !stale && !offline ? "dot pulse" : "dot"} />
      <span>{task.current_command && live ? <code>{task.current_command}</code> : latestEvent(task)}</span>
    </section>}
    {!timeline && !error && run && <Loading>Loading activity…</Loading>}
    {timeline && <>
      {timeline.scope && timeline.id === run && timeline.plan_id === task.plan_id && <RunSummary task={task} scope={timeline.scope} />}
      <RunTiming timeline={timeline} now={now} active={live && !stale && !offline} focus={lane} choose={setLane} />
      <div className="spread recent-header">
        <h3><Activity size={15} />{lane || "Recent activity"}
          {lane && <button className="text-link" onClick={() => setLane(undefined)} aria-label="Show all stages"><X size={13} /></button>}</h3>
        <a href={linkToTask(task, "activity")} className="text-link">Full activity <ChevronRight size={13} /></a>
      </div>
      {task.status === "cancelled" && awaitingUsage(timeline) && <p className="quiet small" role="status">
        Run stopped. Waiting for the final model record. Usage may still change.
      </p>}
      <RecentActivity timeline={timeline} lane={lane} stopped={task.status === "cancelled"} />
      {model && <div className="run-model"><Cpu size={14} /><code>{model.provider}/{model.model}</code>
        <span>{timeline.models.length} model {timeline.models.length === 1 ? "call" : "calls"}</span>
        <span>{timeline.total_tokens.toLocaleString()} tokens</span></div>}
    </>}
  </article>;
}

function RunSummary({ task, scope }: { task: Task; scope: RunScope }) {
  const proposed = scope.kind === "proposed";
  const planned = scope.kind === "planned";
  const others = scope.count - 1;
  const command = scope.commands[0];
  const recorded = scope.command_source === "result";
  if (!scope.count && !command) return null;
  return <div className="run-summary">
    {!!scope.count && <a href={linkToTask(task, planned ? "plan" : "changes")} title={scope.paths.join("\n")}>
      <FileDiff size={14} />
      <span>{planned ? "Planned" : proposed ? "Proposed" : "Recorded"}</span>
      <code className="run-path"><bdi dir="ltr">{scope.paths[0]}</bdi></code>
      {others > 0 && <small>+{others} more</small>}
      {scope.additions !== undefined && scope.deletions !== undefined &&
        <span className="run-delta"><code className="positive ink">+{scope.additions}</code> <code className="danger ink">−{scope.deletions}</code></span>}
      <ChevronRight size={13} />
    </a>}
    {command && <a href={linkToTask(task, recorded ? "checks" : "plan")} title={scope.commands.join("\n")}>
      <Terminal size={14} />
      <span>{recorded ? "Result" : "Planned"}</span>
      <code>{command}</code>
      {scope.command_count > 1 && <small>+{scope.command_count - 1} more</small>}
      {scope.directory && <code className="run-directory" title={scope.directory}>
        <bdi dir="ltr">{scope.directory === "." ? "Root" : scope.directory + "/"}</bdi></code>}
      <ChevronRight size={13} />
    </a>}
  </div>;
}

function RecentActivity({ timeline, lane, stopped }: { timeline: Timeline; lane?: Lane; stopped: boolean }) {
  const events = currentActivity(timeline, lane).slice(0, 5);
  if (!events.length) return <p className="quiet small">No matching events recorded.</p>;
  return <ol className="recent-activity">
    {events.map(event => {
      const status = eventStatus(event, stopped);
      const time = eventTime(event);
      const value = event.command || event.file;
      return <li key={event.id} className={eventTone(status)}>
        <time title={formatDate(event.created_at)} dateTime={event.created_at}>
          {new Date(event.created_at).toLocaleTimeString(undefined, { hour12: false })}
        </time>
        <i className="dot" />
        <div>{eventLabel(event)}{value && <code title={value}>{value}</code>}</div>
        <small className="ink" title={plain(status)}>
          {time != null && eventTone(status) === "positive" ? duration(time) : plain(status)}
        </small>
      </li>;
    })}
  </ol>;
}
