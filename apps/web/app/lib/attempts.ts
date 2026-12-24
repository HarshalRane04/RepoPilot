import type { AttemptComparison, TaskDetail } from "../../lib/api.ts";
import { clients } from "./handoff.ts";
import { eventName } from "./workspace.ts";

export type Attempt = TaskDetail["history"][number];

export function superseded(run?: Attempt) {
  return run?.state === "CANCELLED" && run.revised === true;
}

export function attemptSummary(run: Attempt) {
  const status = superseded(run) ? (run.captured_hash ? "Superseded patch" : "Superseded plan") : eventName(run.state);
  return [run.version && "v" + run.version, run.coding_client && clients[run.coding_client], status]
    .filter(Boolean).join(" · ");
}

export function attemptLabel(run: Attempt) {
  return attemptSummary(run) + " · " + run.id.slice(0, 8);
}

export function comparisonLink(run: string, earlier: string) {
  return `#runs/${encodeURIComponent(run)}?tab=changes&since=${encodeURIComponent(earlier)}`;
}

export function priorCaptures(history: Attempt[], current: string) {
  const index = history.findIndex(run => run.id === current);
  return index < 0 ? [] : history.slice(index + 1).filter(run => /^[a-f0-9]{64}$/.test(run.captured_hash || ""));
}

export function matchesAttempts(data: AttemptComparison, earlier: Attempt, current: string, hash: string) {
  return data.earlier_run_id === earlier.id && data.earlier_hash === earlier.captured_hash &&
    data.run_id === current && data.patch_hash === hash;
}
