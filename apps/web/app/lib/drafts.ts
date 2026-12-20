import { readValue, storeValue } from "./workspace.ts";
import { reportCandidate, reportSource } from "./reports.ts";
import { pullFromInput } from "./pulls.ts";

export type Draft = { title: string; prompt: string; requestId: string; referenceUrl?: string };
export const emptyDraft = (): Draft => ({ title: "", prompt: "", requestId: crypto.randomUUID() });
export const hasDraft = (draft: Draft) => !!(draft.title || draft.prompt || draft.referenceUrl);
export function draftKey(username: string, repo: string) {
  return `pilot.draft.${encodeURIComponent(username)}.${repo || "unassigned"}`;
}

export function loadDraft(key: string): Draft {
  try {
    const draft = JSON.parse(readValue(key, true) || "null");
    if (draft && typeof draft.title === "string" && typeof draft.prompt === "string" &&
        typeof draft.requestId === "string") {
      if (typeof draft.referenceUrl !== "string" || !reportSource(draft.referenceUrl)) delete draft.referenceUrl;
      return draft;
    }
  } catch { /* A corrupt draft never blocks new work. */ }
  return emptyDraft();
}

export function saveDraft(key: string, draft: Draft) {
  const pull = pullFromInput(draft.prompt) || reportCandidate(draft.prompt);
  const stored = pull ? { ...draft, prompt: pull } : draft;
  return storeValue(key, hasDraft(stored) ? JSON.stringify(stored) : null, true);
}

export function clearOpenedPull(key: string, requestId: string) {
  const draft = loadDraft(key);
  if (draft.requestId === requestId && pullFromInput(draft.prompt)) {
    saveDraft(key, { ...emptyDraft(), title: draft.title, ...(draft.referenceUrl ? { referenceUrl: draft.referenceUrl } : {}) });
  }
}

export function deriveTitle(prompt: string) {
  const first = prompt.trim().split("\n")[0].trim();
  const title = first.length < 4 ? prompt.replace(/\s+/g, " ").trim() : first;
  return title.length <= 95 ? title : title.slice(0, 94).trimEnd() + "…";
}
