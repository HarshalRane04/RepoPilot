import type { QueueView, RepositoryResponse, RunEvent, Task, TaskStatus } from "../../lib/api.ts";
import { boundedSearchQuery, consoleHash, parseConsoleHash, repositoryMatchesId } from "./operator-console-state.ts";

export type Tone = "muted" | "info" | "positive" | "warning" | "danger" | "accent";
export type TaskTab = "plan" | "changes" | "checks" | "activity" | "trace";
export const TASK_TABS = ["plan", "changes", "checks", "activity", "trace"] as const;
export const QUEUE_VIEWS: QueueView[] = ["all", "attention", "active", "review", "waiting", "done", "blocked"];
export const filters: Record<QueueView, string> = {
  all: "All tasks", attention: "Needs you", active: "Running", review: "Review", waiting: "Waiting for CI",
  done: "Done", blocked: "Blocked",
};

export const states: Record<TaskStatus, { label: string; action: string; tone: Tone; tab: TaskTab }> = {
  approval: { label: "Needs approval", action: "Review plan", tone: "warning", tab: "plan" },
  ready: { label: "Approved", action: "Run plan", tone: "positive", tab: "plan" },
  needs_info: { label: "Needs details", action: "Add details", tone: "warning", tab: "plan" },
  needs_plan: { label: "Unplanned", action: "Create plan", tone: "muted", tab: "plan" },
  investigating: { label: "Needs investigation", action: "Inspect check", tone: "warning", tab: "plan" },
  investigated: { label: "Investigated", action: "Read finding", tone: "info", tab: "plan" },
  needs_edits: { label: "Needs edits", action: "Update plan", tone: "warning", tab: "plan" },
  running: { label: "Running", action: "View run", tone: "info", tab: "activity" },
  queued: { label: "Queued", action: "View queue", tone: "info", tab: "activity" },
  blocked: { label: "Blocked", action: "Inspect failure", tone: "danger", tab: "checks" },
  local_review: { label: "Local review", action: "Review patch", tone: "accent", tab: "changes" },
  ready_for_review: { label: "Ready for review", action: "Review PR", tone: "positive", tab: "changes" },
  publish: { label: "Ready to publish", action: "Review patch", tone: "accent", tab: "changes" },
  ci: { label: "Waiting for CI", action: "View checks", tone: "info", tab: "checks" },
  reviewed: { label: "Reviewed", action: "View patch", tone: "positive", tab: "changes" },
  cancelled: { label: "Cancelled", action: "View run", tone: "muted", tab: "activity" },
  rejected: { label: "Rejected", action: "View plan", tone: "muted", tab: "plan" },
  closed: { label: "Closed", action: "View PR", tone: "muted", tab: "changes" },
};

export function currentRoute(hash: string) {
  const route = parseConsoleHash(hash);
  const params = new URLSearchParams(hash.split("?")[1] || "");
  const tab = params.get("tab");
  const taskTab = TASK_TABS.find(t => t === tab) || (route.view === "run-trace" ? "trace" : null);
  return { ...route, taskTab, params, hash };
}

export function linkToTask(task: Pick<Task, "id" | "status" | "failure_stage">, tab?: TaskTab) {
  const preferred = task.status === "blocked" && task.failure_stage === "edits" ? "activity" : states[task.status]?.tab;
  return `#${consoleHash("issue-detail", { entityId: task.id })}?tab=${tab ?? preferred ?? "plan"}`;
}

export function taskNumber(number: number) {
  return number < 0 ? `T-${-number}` : `#${number}`;
}

export function repositoryName(repo?: Pick<RepositoryResponse, "owner" | "name"> | null) {
  return repo ? `${repo.owner}/${repo.name}` : "Unknown repository";
}

// Imported checkouts can have the same name at different revisions. Display
// the source next to ambiguous choices wherever a user can resume work.
export function repositoryLabel(repo: RepositoryResponse, list: RepositoryResponse[], compact = false) {
  const name = compact ? repo.name : repositoryName(repo);
  const siblings = list.filter(r => r.name === repo.name);
  if (siblings.length < 2) return name;
  if (siblings.filter(r => r.owner === repo.owner).length < 2) return repositoryName(repo);
  const ref = (r: RepositoryResponse) => (r.base_sha || r.last_indexed_sha || "").slice(0, 7);
  const sha = ref(repo);
  const shared = siblings.some(r => r.owner === repo.owner && r.id !== repo.id && ref(r) === sha);
  return [name, sha, (!sha || shared) && repo.id.slice(0, 7)].filter(Boolean).join(" · ");
}

export function hasTaskFilter(route: ReturnType<typeof currentRoute>) {
  if (route.entityId) return false;
  if (route.view === "pull-requests") return !route.params.has("saved") && route.params.get("list") !== "saved";
  return ["dashboard", "issues", "agent-runs", "security"].includes(route.view);
}

export function repositoryFor(list: RepositoryResponse[], id?: string | null) {
  return id ? list.find(r => repositoryMatchesId(r, id)) : undefined;
}

export function canPlan(repo: RepositoryResponse) {
  return !!(repo.index_id && repo.index_status === "ready" && !repo.index_stale && repo.indexed_file_count);
}

export function can(role: string, minimum: "write" | "admin" | "triage") {
  const roles = ["triage", "write", "maintainer", "admin", "owner"];
  return roles.indexOf(role) >= roles.indexOf(minimum);
}

export function queuePath(view: QueueView, query: string, scope?: RepositoryResponse, offset = 0, limit = 40, activeFirst = false) {
  const params = new URLSearchParams({ view, limit: String(limit), offset: String(Math.max(0, offset)) });
  if (activeFirst) params.set("active_first", "true");
  if (query.trim()) params.set("q", boundedSearchQuery(query.trim()));
  if (scope) for (const id of new Set([scope.id, ...(scope.alias_ids ?? [])])) params.append("repository_id", id);
  return "/workspace/queue?" + params.toString();
}

export function isActive(task?: Pick<Task, "status">) {
  return task?.status === "running" || task?.status === "queued";
}

export function plain(text?: string | null) {
  if (!text) return "Unknown";
  const label = text.replaceAll("_", " ").toLowerCase();
  return label[0].toUpperCase() + label.slice(1);
}

const eventLabels: Record<string, string> = {
  TRIAGE_ISSUE: "Triage request", IMPORT_CHANGE: "Import edits", RETRIEVE_CONTEXT: "Look up source",
  GENERATE_PLAN: "Prepare plan", POLICY_REVIEW_PLAN: "Check policy", WAIT_FOR_APPROVAL: "Plan decision",
  CREATE_BRANCH: "Prepare workspace", IMPLEMENT_PATCH: "Implement changes", GENERATE_TESTS: "Prepare tests",
  RUN_LOCAL_VALIDATION: "Run checks", RUN_SECURITY_CHECKS: "Scan for risks", OPEN_DRAFT_PR: "Create draft record",
  PUBLISH_REVIEW: "Review before publishing", WAIT_FOR_CI: "Wait for CI", LOCAL_REVIEW: "Local patch ready",
  INVESTIGATED: "Finding recorded", LOCAL_REVIEWED: "Review completed", ORCHESTRATE_RUN: "Run workflow", VALIDATION_STARTED: "Start check",
  VALIDATION_COMPLETE: "Check finished", SANDBOX_WAIT: "Waiting for sandbox",
  "MODEL:implementation_explorer": "Inspect source with model",
  "MODEL:implementation_agent": "Propose edits with model",
  "MODEL:implementation_explorer.repair": "Repair source request",
  "MODEL:implementation_agent.repair": "Repair proposed edits",
  "TOOL_CALL:workspace.create_run_copy": "Copy source", "TOOL_CALL:workspace.write_file": "Write file",
  "TOOL_CALL:workspace.read_file": "Read file", "TOOL_CALL:workspace.diff": "Capture diff",
  "TOOL_CALL:repo.read_file": "Read source", "TOOL_CALL:repo.read_files": "Read source files",
  "TOOL_CALL:workspace.replace_text": "Edit file", "TOOL_CALL:workspace.apply_patch": "Apply patch",
  IMPLEMENTATION_EXPLORE: "Inspect context", FAILED: "Run failed", CANCELLED: "Run stopped",
  "TOOL_CALL:validation.run_tests": "Run tests",
};

export function eventName(value?: string | null) {
  if (!value) return "Awaiting first event";
  return eventLabels[value] || plain(value.replace(/^TOOL_CALL:/, "").replaceAll(".", " · "));
}

export function latestEvent(task: Task) {
  if (task.status === "queued") return "Waiting for worker";
  if (task.status === "running" && task.current_command) return task.current_command;
  if (task.status === "blocked" && task.blocker) return task.blocker;
  if (task.status === "blocked") return task.stages?.length ? eventName(task.stages.at(-1)) : "Dispatch";
  if (task.latest_step === "ORCHESTRATE_RUN" && task.latest_step_status === "succeeded") return "Run completed";
  return eventName(task.latest_step === "ORCHESTRATE_RUN" ? task.state : task.latest_step || task.state);
}

export function eventTone(value?: string | null): Tone {
  switch (value?.toLowerCase()) {
    case "success": case "passed": case "succeeded": case "ok": case "completed": case "resolved":
    case "allow": case "approved": case "ready": return "positive";
    case "deny": case "blocked": case "failed": case "failure": case "error": case "critical": case "high": return "danger";
    case "waiting": case "unconfirmed": case "medium": case "escalate": case "incomplete": return "warning";
    case "queued": case "running": case "pending": case "started": return "info";
    default: return "muted";
  }
}

export function failureReason(events?: RunEvent[]) {
  return events?.findLast(event => event.reason && eventTone(event.status) === "danger")?.reason ?? null;
}

export function duration(ms?: number | null) {
  if (ms == null || ms < 0 || !Number.isFinite(ms)) return "—";
  if (ms < 1000) return Math.round(ms) + " ms";
  const seconds = Math.floor(ms / 1000);
  if (seconds < 60) return (ms / 1000).toFixed(ms < 10_000 ? 1 : 0) + "s";
  if (seconds < 3600) return `${Math.floor(seconds / 60)}m ${seconds % 60}s`;
  return `${Math.floor(seconds / 3600)}h ${Math.floor((seconds % 3600) / 60)}m`;
}

export function since(date: string, now: number) {
  const time = Date.parse(date);
  if (!Number.isFinite(time)) return "—";
  const seconds = Math.max(0, Math.floor((now - time) / 1000));
  if (seconds < 60) return "just now";
  if (seconds < 3600) return `${Math.floor(seconds / 60)}m`;
  if (seconds < 86400) return `${Math.floor(seconds / 3600)}h`;
  if (seconds < 86400 * 30) return `${Math.floor(seconds / 86400)}d`;
  return new Date(time).toISOString().slice(0, 10);
}

export function formatDate(date?: string | null) {
  return date ? new Date(date).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" }) : "—";
}

export function storeValue(key: string, value: string | null, temporary = false) {
  try {
    const store = temporary ? sessionStorage : localStorage;
    if (value === null) store.removeItem(key);
    else store.setItem(key, value);
    return true;
  } catch {
    return false;
  }
}
export function readValue(key: string, temporary = false) {
  try { return (temporary ? sessionStorage : localStorage).getItem(key); } catch { return null; }
}

export function go(hash: string) {
  window.location.hash = hash;
}

export function safeGitHubLink(value: string | null | undefined) {
  if (!value) return null;
  try {
    const url = new URL(value);
    if (url.origin === "https://github.com" && !url.username && !url.password) return url.toString();
  } catch { /* Untrusted external URLs are never rendered as links. */ }
  return null;
}
