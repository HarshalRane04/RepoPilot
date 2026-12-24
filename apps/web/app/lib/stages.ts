import type { Task } from "../../lib/api.ts";
import { isActive, type TaskTab } from "./workspace.ts";

export const phases = [
  { label: "Plan", tab: "plan", events: ["TRIAGE_ISSUE", "IMPORT_CHANGE", "GENERATE_PLAN", "POLICY_REVIEW_PLAN"] },
  { label: "Approval", tab: "plan", events: [] },
  { label: "Edits", tab: "activity", events: ["CREATE_BRANCH", "IMPLEMENT_PATCH", "GENERATE_TESTS"] },
  { label: "Checks", tab: "checks", events: ["RUN_LOCAL_VALIDATION", "VALIDATION_COMPLETE", "RUN_SECURITY_CHECKS"] },
  { label: "Review", tab: "changes", events: ["PUBLISH_REVIEW", "OPEN_DRAFT_PR", "LOCAL_REVIEW", "WAIT_FOR_CI", "READY_FOR_REVIEW", "LOCAL_REVIEWED"] },
] satisfies { label: string; tab: TaskTab; events: string[] }[];

export type StageState = "observed" | "active" | "failed" | "waiting" | "stopped" | "superseded" | "complete" | "unknown";

export function stageStates(task: Task, approvedAt?: string | null): StageState[] {
  const stages = task.stages ?? [];
  const result: StageState[] = phases.map(p => p.events.some(e => stages.includes(e)) ? "observed" : "unknown");
  if (task.plan_id) result[0] = "complete";
  // Revising a failed plan supersedes its approval for future execution.
  // Its timestamp is still evidence for the earlier attempt.
  const approved = task.approval_status === "approved" || (task.approval_status === "revised" && !!approvedAt);
  if (approved) result[1] = "complete";
  // A transition into a phase is not evidence of its completion. Require the
  // recorded work and the following gate in the same attempt, in that order.
  const edits = stages.indexOf("IMPLEMENT_PATCH");
  const validation = stages.indexOf("RUN_LOCAL_VALIDATION");
  const passed = stages.indexOf("VALIDATION_COMPLETE");
  const scan = stages.indexOf("RUN_SECURITY_CHECKS");
  if (edits >= 0 && validation > edits) result[2] = "complete";
  if (passed > edits && passed >= 0 && scan > passed && stages.slice(scan + 1).some(e => phases[4].events.includes(e))) {
    result[3] = "complete";
  }
  if (["needs_info", "needs_plan", "needs_edits", "investigating"].includes(task.status)) result[0] = "waiting";
  if (task.status === "approval") result[1] = "waiting";
  if (task.status === "ready") result[2] = "waiting";
  if (task.status === "rejected") result[task.plan_id ? 1 : 0] = "stopped";
  if (["reviewed", "closed"].includes(task.status)) result[4] = "complete";
  if (["local_review", "ready_for_review", "publish", "ci"].includes(task.status)) result[4] = "waiting";
  const last = phases.findIndex(p => p.events.includes(stages.at(-1) ?? ""));
  const phase = approved ? Math.max(2, last) : Math.max(0, last);
  if (task.status === "blocked") {
    const failure = task.failure_stage === "checks" ? 3 : task.failure_stage === "ci" ? 4 :
      task.failure_stage === "edits" ? 2 : phase;
    // A retry can re-enter implementation after a failed check. Prefer the
    // worker's recorded outcome over the last transition in that case.
    if (failure === 3 && edits >= 0 && validation >= 0) result[2] = "complete";
    result[failure] = "failed";
  }
  if (task.status === "cancelled") {
    result[phase] = task.approval_status === "revised" ? "superseded" : "stopped";
  }
  if (isActive(task)) result[phase] = "active";
  return result;
}

export function workerTime(task: Task, now: number) {
  if (!task.queued_at) return null;
  const ended = isActive(task) ? now : task.dispatched_at ? Date.parse(task.dispatched_at) : NaN;
  const ms = ended - Date.parse(task.queued_at);
  return ms > 0 ? ms : null;
}
