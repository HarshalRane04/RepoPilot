import type { RunEvent, Task, Timeline } from "../../lib/api.ts";
import { eventGroup, eventStatus } from "./activity.ts";
import { eventTone, isActive } from "./workspace.ts";

export const lanes = ["Queue", "Edits", "Checks", "Review"] as const;
export type Lane = typeof lanes[number];
export type RunSpan = { lane: Lane; start: number; end: number };
export type Timing = {
  spans: RunSpan[];
  elapsed: number;
  totals: Partial<Record<Lane, number>>;
  current?: Lane;
};

export function laneFor(event: RunEvent): Lane | undefined {
  switch (eventGroup(event)) {
    case "Dispatch": return "Queue";
    case "Implementation": return "Edits";
    case "Checks": return "Checks";
    case "Review": return "Review";
  }
}

// Use transition times from this attempt only. Model and tool operations may
// overlap. Adding their reported latencies would double-count wall time.
export function runTiming(events: RunEvent[], now: number, active: boolean): Timing | null {
  const queue = events.findIndex(e => e.name === "ORCHESTRATE_RUN" && e.status === "queued");
  if (queue < 0) return null;
  const origin = Date.parse(events[queue].created_at);
  if (!Number.isFinite(origin)) return null;
  const spans: RunSpan[] = [];
  const totals: Timing["totals"] = {};
  let lane: Lane = "Queue";
  let start = 0;
  let finished = false;
  function close(end: number) {
    if (end > start) {
      spans.push({ lane, start, end });
      totals[lane] = (totals[lane] || 0) + end - start;
      start = end;
    }
  }
  for (const event of events.slice(queue + 1)) {
    const t = Date.parse(event.created_at) - origin;
    if (!Number.isFinite(t) || t < start) return null;
    if (event.name === "ORCHESTRATE_RUN") {
      if (event.status === "queued") return null;
      close(t);
      if (event.status !== "running") { finished = true; break; }
      lane = "Edits";
    } else if (event.transition) {
      const next = laneFor(event);
      if (next && next !== lane) { close(t); lane = next; }
    }
  }
  if (!finished && !active) return null;
  if (!finished) close(now - origin);
  return start > 0 ? { spans, totals, elapsed: start, current: finished ? undefined : lane } : null;
}

export function currentActivity(timeline: Timeline, lane?: Lane) {
  const events = timeline.events.filter((event, index, all) => {
    if (lane && laneFor(event) !== lane) return false;
    if (["FAILED", "CANCELLED"].includes(event.name) && all[index + 1]?.name === "ORCHESTRATE_RUN") return false;
    if (event.name === "IMPLEMENT_PATCH" && event.reason && all[index - 1]?.reason === event.reason) return false;
    if (eventTone(eventStatus(event)) === "danger") return true;
    if (event.name.startsWith("MODEL:") || event.name.startsWith("TOOL_CALL:")) return true;
    if (event.name === "ORCHESTRATE_RUN") return event.status !== "succeeded";
    if (event.name === "VALIDATION_STARTED") return true;
    if (event.transition && !["LOCAL_REVIEW", "PUBLISH_REVIEW", "WAIT_FOR_CI", "READY_FOR_REVIEW", "INVESTIGATED"].includes(event.name)) return false;
    return !["IMPLEMENTATION_EXPLORE", "IMPLEMENT_PATCH"].includes(event.name);
  });
  return events.reverse();
}

export function awaitingUsage(timeline?: Timeline) {
  return timeline?.events.some(e => e.name.startsWith("MODEL:") && e.status === "running");
}

export function watchRefresh(task: Task, timeline?: Timeline, now = Date.now()) {
  if (isActive(task)) return 1800;
  // The operator may have stopped the run during provider I/O. A final response
  // can still complete its usage record without authorizing another step.
  if (task.status === "cancelled" && timeline?.events.some(e =>
    e.name.startsWith("MODEL:") && e.status === "running" && now - Date.parse(e.created_at) < 90_000
  )) return 3200;
  return 0;
}

export function preferredTask(tasks: Task[], selected?: string) {
  return tasks.find(task => task.id === selected) || tasks.find(isActive) ||
    tasks.find(task => !["cancelled", "rejected", "reviewed", "closed", "investigated"].includes(task.status)) || tasks[0];
}


const origins = {
  mcp: "MCP proposal", revision: "Revised patch", staged: "Staged changes", worktree: "Working tree",
  branch: "Branch comparison", exact: "Exact edit", supplied: "Supplied edits",
} as const;

export function editSource(task: Task) {
  return task.edit_origin ? origins[task.edit_origin] || "" : "";
}

// A base can appear in several repositories or several attempts. Use the
// recorded run identity if two rows would otherwise look identical.
export function distinctRefs(tasks: Task[]) {
  const keys = new Map<Task, string>();
  const seen = new Map<string, number>();
  for (const task of tasks) {
    const key = JSON.stringify([task.title, task.number, task.source_ref?.slice(0, 7)]);
    keys.set(task, key);
    seen.set(key, (seen.get(key) || 0) + 1);
  }
  return new Map(tasks.map(task => {
    const shared = (seen.get(keys.get(task)!) ?? 0) > 1;
    const source = !shared && task.source_ref && /^[a-f0-9]{7,64}$/i.test(task.source_ref);
    const value = source ? task.source_ref! : task.run_id || task.id;
    const title = source ? "Base" : task.run_id ? "Run" : "Task";
    return [task.id, { title: title + " · " + value, short: value.slice(0, 7) }];
  }));
}
