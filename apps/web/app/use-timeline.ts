import { useEffect, useRef } from "react";
import type { Task, Timeline } from "../lib/api";
import { useResource } from "./data";
import { isActive } from "./lib/workspace";
import { watchRefresh } from "./lib/agents";

// A queue poll and a timeline poll can straddle a worker commit. A run can
// finish dispatch without changing state (e.g. LOCAL_REVIEW). Refresh on
// the last dispatch change even in that case.
export function useTimeline(task: Task, enabled = true) {
  const path = enabled && task.run_id ? "/workspace/runs/" + task.run_id : null;
  const resource = useResource<Timeline>(path, { refreshInterval: data => watchRefresh(task, data) });
  const { mutate, data } = resource;
  const stamp = path && [path, task.state, task.dispatch, task.dispatched_at].join("|");
  const last = useRef(stamp);
  useEffect(() => {
    const changed = stamp && last.current && last.current !== stamp;
    last.current = stamp;
    if (stamp && data && !isActive(task) && (changed || data.state !== task.state)) void mutate();
  }, [stamp, mutate, task.status, task.state, data?.state]);
  return resource;
}
