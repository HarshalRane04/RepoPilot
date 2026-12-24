import type { QueueView } from "../../lib/api.ts";
import { QUEUE_VIEWS } from "./workspace.ts";

export type ListState = {
  view: QueueView;
  query: string;
  offset: number;
  compare: boolean;
  selected?: string;
};

export type ViewSettings = ListState & { agents: boolean; repository: string | null };
export type SavedView = ViewSettings & { id: string; name: string };
export const nameLimit = 42;

const uuid = /^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$/i;
const validId = (s: unknown) => typeof s === "string" && uuid.test(s);
const text = (s: unknown, limit: number) => typeof s === "string" && s.length <= limit && !/[\r\n\u202a-\u202e\u2066-\u2069]/.test(s);

export function viewsKey(username: string, api: string) {
  // Restrict the browser list to this API and user. A key contains no credentials.
  let origin = "";
  try { origin = new URL(api).origin; } catch { /* A relative path shares the web origin. */ }
  return "pilot.views.v1." + encodeURIComponent(JSON.stringify([origin, username]));
}

export function readViews(raw: string | null): SavedView[] {
  if (!raw) return [];
  try {
    const values = JSON.parse(raw);
    if (!Array.isArray(values)) return [];
    const seen = new Set<string>();
    return values.filter((v): v is SavedView => {
      if (!v || !validId(v.id) || seen.has(v.id) || !text(v.name, nameLimit) || !v.name.trim()
        || typeof v.agents !== "boolean" || typeof v.compare !== "boolean" || !QUEUE_VIEWS.includes(v.view)
        || !text(v.query, 120) || !(v.repository === null || validId(v.repository))
        || !Number.isSafeInteger(v.offset) || v.offset < 0 || v.offset % 40
        || !(v.selected === undefined || validId(v.selected))) return false;
      seen.add(v.id);
      return true;
    });
  } catch { return []; }
}

export function namedView(name: string, settings: ViewSettings, id = crypto.randomUUID() as string): SavedView {
  const clean = name.trim();
  if (!text(clean, nameLimit) || !clean) throw new Error("Choose a name up to " + nameLimit + " characters.");
  const pinned = settings.agents && !settings.compare ? settings.selected : undefined;
  // Start at the newest work, unless the developer explicitly picked a run.
  return {
    name: clean, id, agents: settings.agents, repository: settings.repository,
    view: settings.view, query: settings.query.trim(), compare: settings.agents && settings.compare,
    offset: pinned ? settings.offset : 0, ...(pinned ? { selected: pinned } : {}),
  };
}

export function sameFilters(left: ViewSettings, right: ViewSettings) {
  return left.agents === right.agents && left.view === right.view && left.repository === right.repository
    && left.query.trim() === right.query.trim() && left.compare === right.compare;
}

export function viewLink(item: Pick<SavedView, "id" | "agents">) {
  return "#" + (item.agents ? "agent-runs" : "issues") + "?saved=" + encodeURIComponent(item.id);
}

export function putView(list: SavedView[], item: SavedView) {
  if (list.some(entry => entry.id !== item.id && entry.name.toLowerCase() === item.name.toLowerCase())) {
    throw new Error("That name is taken. Choose a different name.");
  }
  if (list.some(entry => entry.id === item.id)) return list.map(entry => entry.id === item.id ? item : entry);
  return [item, ...list];
}
