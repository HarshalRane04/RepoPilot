import type { RunEvent } from "../../lib/api.ts";
import { eventName } from "./workspace.ts";

export function eventGroup(event: RunEvent) {
  if (event.name.startsWith("ORCHESTRATE_RUN")) return ["queued", "running"].includes(event.status) ? "Dispatch" : "Result";
  if (/^TRIAGE|^RETRIEVE|^IMPORT|^GENERATE_PLAN|^POLICY|^WAIT_FOR_APPROVAL/.test(event.name)) return "Planning";
  if (/VALIDATION|^TOOL_CALL:validation|^SANDBOX|SECURITY/.test(event.name)) return "Checks";
  if (/LOCAL_REVIEW|PUBLISH|DRAFT_PR|REVIEW|_CI|^CI_|MERGED/.test(event.name)) return "Review";
  if (/^(CANCELLED|FAILED|REJECTED)$/.test(event.name)) return "Result";
  return "Implementation";
}

export function groupEvents(events: RunEvent[]) {
  const groups: { title: string; events: RunEvent[] }[] = [];
  for (const event of events) {
    const title = eventGroup(event);
    if (groups.at(-1)?.title !== title) groups.push({ title, events: [] });
    groups[groups.length - 1].events.push(event);
  }
  return groups;
}

export function eventLabel(event: RunEvent) {
  if (event.name === "ORCHESTRATE_RUN") return ({
    queued: "Queued for a worker", running: "Worker started", failed: "Run failed",
    cancelled: "Run stopped", blocked: "Run blocked", succeeded: "Worker finished",
  } as Record<string, string>)[event.status] || "Run workflow";
  if (event.name === "VALIDATION_STARTED") return "Check started";
  if (event.name === "VALIDATION_COMPLETE") return "Checks completed";
  if (event.transition) return "Entered · " + eventName(event.transition);
  return eventName(event.name);
}

export function eventStatus(event: RunEvent, stopped = false) {
  if (stopped && event.name.startsWith("MODEL:") && event.status === "running") return "unconfirmed";
  if (["FAILED", "REJECTED", "CANCELLED"].includes(event.name)) return event.name.toLowerCase();
  if (event.outcome) return event.outcome;
  if (event.name === "VALIDATION_STARTED") return "started";
  if (event.name === "ORCHESTRATE_RUN" && event.status === "running") return "started";
  return event.transition ? "recorded" : event.status;
}

export function eventTime(event: RunEvent) {
  return event.duration_ms != null && Number.isFinite(Number(event.duration_ms)) ?
    Number(event.duration_ms) : event.latency_ms;
}
