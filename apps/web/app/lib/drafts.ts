import { readValue, storeValue } from "./workspace.ts";
import { reportCandidate, reportSource } from "./reports.ts";
import { pullFromInput } from "./pulls.ts";

export type Draft = { title: string; prompt: string; requestId: string; referenceUrl?: string };
export const emptyDraft = (): Draft => ({ title: "", prompt: "", requestId: crypto.randomUUID() });
export const hasDraft = (draft: Draft) => !!(draft.title || draft.prompt || draft.referenceUrl);
export function draftLink(repositoryId: string): string {
  return "#new-task?repo=" + encodeURIComponent(repositoryId);
}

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


export function copyRequest(key: string, request: { title: string; body_text?: string | null; reference_url?: string | null }) {
  if (hasDraft(loadDraft(key))) return { ok: false, reason: "There is already a draft for this snapshot." } as const;
  const prompt = request.body_text?.trim();
  if (!prompt || prompt.length > 8000 || request.title.length > 180 || pullFromInput(prompt) || reportCandidate(prompt)) {
    return { ok: false, reason: "Select the request text you need and paste it into a new task." } as const;
  }
  const draft = { ...emptyDraft(), title: request.title, prompt,
    ...(request.reference_url && reportSource(request.reference_url) ? { referenceUrl: request.reference_url } : {}) };
  if (!saveDraft(key, draft) || loadDraft(key).requestId !== draft.requestId) {
    return { ok: false, reason: "Draft storage is unavailable in this tab. The original request is unchanged." } as const;
  }
  return { ok: true } as const;
}
