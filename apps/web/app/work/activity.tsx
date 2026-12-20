import { useState } from "react";
import { Activity, ChevronRight, Cpu, FileClock, Search } from "lucide-react";
import type { RunEvent, Timeline } from "../../lib/api";
import { useClock, useResource } from "../data";
import { eventLabel, eventStatus, eventTime, groupEvents, hasCost, reportedCost, tokenCounts } from "../lib/activity";
import { duration, eventTone, formatDate, isActive, plain } from "../lib/workspace";
import { awaitingUsage, laneFor, type Lane } from "../lib/agents";
import { attemptSummary } from "../lib/attempts";
import { RunTiming } from "../components/run-timing";
import { formatUsd } from "../lib/operator-console-state";
import { Badge, Button, CopyButton, Empty, ErrorBox, Loading, Notice } from "../components/ui";
import { DownloadFile } from "../components/download";
import { useDesk } from "./desk";

export function ActivityLog({ timeline }: { timeline: Timeline }) {
  const { link, task, history, issue } = useDesk();
  const [query, setQuery] = useState("");
  const [category, setCategory] = useState(() =>
    task.status === "blocked" && task.failure_stage === "edits" && timeline.events.some(e => eventTone(eventStatus(e)) === "danger")
      ? "errors" : "all");
  const [lane, setLane] = useState<Lane>();
  const active = isActive(task);
  const stopped = task.status === "cancelled";
  const revised = stopped && task.approval_status === "revised";
  const now = useClock(active ? 1000 : 60_000);
  const events = timeline.events.filter(event => {
    if (lane && laneFor(event) !== lane) return false;
    if (category === "errors" && eventTone(eventStatus(event)) !== "danger") return false;
    if (category === "tools" && !event.name.startsWith("TOOL_CALL:")) return false;
    return [event.name, eventLabel(event, revised), event.command, event.file, event.reason, eventStatus(event, stopped)].filter(Boolean).join(" ")
      .toLowerCase().includes(query.trim().toLowerCase());
  });
  const groups = groupEvents(events);
  const firstFailure = events.find(event => eventTone(eventStatus(event)) === "danger" && event.reason);
  const max = Math.max(1, ...timeline.events.map(e => eventTime(e) || 0));
  const count = timeline.events.length;
  const coverage = reportedCost(timeline.models);
  return <div className="split-detail activity-layout">
    <article className="activity">
      <RunTiming timeline={timeline} now={now} active={active} focus={lane} choose={setLane} />
      <header className="filter-line">
        <div className="segments" role="group" aria-label="Activity filter">
          {["all", "tools", "errors"].map(type => <button key={type} aria-pressed={category === type}
            onClick={() => setCategory(type)}>{type === "all" ? "All events" : plain(type)}</button>)}
        </div>
        <label className="input-icon"><Search size={14} /><input type="search" placeholder="Find a step…" aria-label="Find a step"
          value={query} onChange={e => setQuery(e.target.value)} /></label>
      </header>
      {stopped && awaitingUsage(timeline) && <Notice>
        Run stopped. Waiting for the final model record. Usage may still change.
      </Notice>}
      {lane && <button className="scope-pill" onClick={() => setLane(undefined)}>{lane} · Clear stage</button>}
      {timeline.truncated && <Notice>Showing the latest 200 events. Open Trace for the full record.</Notice>}
      <span className="sr-only" aria-live="polite">{count} events · {revised ? "Superseded" : plain(task.state)}</span>
      {!events.length && <Empty icon={Activity} title={count ? "No matching events" : "Waiting for the first event"} />}
      {groups.map(({ title, events: items }) => <section className="event-group" key={items[0].id}>
        <h3><span>{title}</span><small>{items.length}</small></h3>
        <ol>{items.map(event => <EventLine key={event.id} event={event} max={max} stopped={stopped} revised={revised} firstFailure={event === firstFailure} />)}</ol>
      </section>)}
    </article>
    <aside className="plan-side">
      <section>
        <h3><FileClock size={15} />Run details</h3>
        <dl className="details-list">
          <div><dt>Run</dt><dd><code>{timeline.id.slice(0, 10)}</code><CopyButton value={timeline.id} label="Copy run ID" compact /></dd></div>
          <div><dt>Created</dt><dd>{formatDate(timeline.started_at)}</dd></div>
          {timeline.completed_at && <div><dt>Ended</dt><dd>{formatDate(timeline.completed_at)}</dd></div>}
          <div><dt>Events</dt><dd>{count}{timeline.truncated && "+"}</dd></div>
          <div><dt>Tokens</dt><dd>{timeline.total_tokens.toLocaleString()}</dd></div>
          {coverage !== "no_calls" && <div><dt>Reported cost</dt><dd>{coverage === "unknown" ? "Not reported" :
            formatUsd(timeline.total_cost) + (coverage === "partial" ? " · partial" : "")}</dd></div>}
        </dl>
        {["unknown", "partial"].includes(coverage) && <p className="small quiet">
          Some calls have no price. Check your provider’s usage page for billed amounts.
        </p>}
        <a href={link("trace")} className="text-link">Full trace <ChevronRight size={14} /></a>
      </section>
      <section>
        <h3><Cpu size={15} />Model calls</h3>
        {issue.plan?.plan.submitted_via === "mcp" && <p className="quiet">Check your coding tool account for external usage. It is excluded from these totals.</p>}
        {!timeline.models.length && <p className="quiet">{timeline.model?.startsWith("mock") ?
          "Local planner · No RepoPilot model calls." : "No RepoPilot model calls recorded for this attempt."}</p>}
        {timeline.models.map(model => <div key={model.id} className="model-call">
          <div className="spread"><strong>{plain(model.agent_name)}</strong><Badge>{model.mode}</Badge></div>
          <code>{model.provider}/{model.model}</code>
          <small>{tokenCounts(model)} · {model.mode === "live" &&
            (hasCost(model) ? formatUsd(model.cost) + " · " : "Cost unavailable · ")}{duration(model.latency_ms)}</small>
        </div>)}
      </section>
      {history.length > 1 && <section><h3>Attempts</h3>
        {history.map(run => <a className="attempt" key={run.id} aria-current={timeline.id === run.id ? "page" : undefined}
          href={`#runs/${run.id}?tab=activity`}><code>{run.id.slice(0, 8)}</code>
          <span>{attemptSummary(run)}</span></a>)}
      </section>}
    </aside>
  </div>;
}

function EventLine({ event, max, firstFailure, stopped, revised }: {
  event: RunEvent; max: number; firstFailure: boolean; stopped: boolean; revised: boolean;
}) {
  const ms = eventTime(event);
  const status = revised && event.name === "CANCELLED" ? "revised" : eventStatus(event, stopped);
  const tone = eventTone(status);
  const when = new Date(event.created_at);
  const stamp = when.toLocaleTimeString(undefined, { hour12: false }) + "." + String(when.getMilliseconds()).padStart(3, "0");
  return <li className={`event ${tone}`}>
    <details open={firstFailure || undefined}>
      <summary>
        <i className="dot" /><time title={formatDate(event.created_at)} dateTime={event.created_at}>{stamp}</time>
        <span className="event-label">{eventLabel(event, revised)}{(event.command || event.file) && <code>{event.command || event.file}</code>}</span>
        {ms != null && <span className="timing" title="Duration relative to the slowest recorded step">
          <span><i style={{ width: Math.max(1, 100 * ms / max) + "%" }} /></span>{duration(ms)}
        </span>}
        <small className="ink">{plain(status)}</small><ChevronRight size={13} />
      </summary>
      <div>{event.reason && <p className="pre-wrap">{event.reason}</p>}
        <code>{event.name}{event.phase ? " · " + event.phase : ""}</code>
        <CopyButton label="Copy event ID" compact value={event.id} />
      </div>
    </details>
  </li>;
}

type Artifact = { id: string; artifact_type: string; available: boolean; sha256: string; byte_size: number };
type TraceData = { artifacts: Artifact[] } & Record<string, unknown>;
export function Trace({ runId }: { runId: string }) {
  const trace = useResource<TraceData>(`/runs/${runId}/trace`, { revalidateOnFocus: false });
  const [selected, select] = useState<string>("run");
  if (trace.error) return <ErrorBox error={trace.error} retry={() => trace.mutate()} />;
  if (!trace.data) return <Loading>Fetching the trace…</Loading>;
  const value = trace.data[selected];
  const json = JSON.stringify(value, null, 2);
  return <div className="trace">
    <div className="spread"><h2>Run trace</h2><div className="actions">
      <CopyButton value={json} label="Copy section" /><Button loading={trace.isValidating} onClick={() => trace.mutate()}>Reload trace</Button>
    </div></div>
    <div className="filters" role="group" aria-label="Trace section">
      {Object.entries(trace.data).map(([key, v]) => <button key={key} aria-pressed={key === selected} onClick={() => select(key)}>
        {plain(key)} {Array.isArray(v) && <span>{v.length}</span>}
      </button>)}
    </div>
    {selected === "artifacts" && trace.data.artifacts.map(a => <div className="artifact" key={a.id}>
      <code>{a.artifact_type}</code><small>{a.byte_size.toLocaleString()} bytes</small>
      <CopyButton compact value={a.sha256} label="Copy SHA-256" />
      {a.available ? <DownloadFile path={`/runs/${runId}/artifacts/${a.id}`} filename={a.artifact_type} label="Download" />
        : <Badge>Unavailable</Badge>}
    </div>)}
    <pre tabIndex={0}>{json}</pre>
  </div>;
}
