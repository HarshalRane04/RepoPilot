import { useMemo, useSyncExternalStore } from "react";
import { publicApiBaseUrl } from "../lib/http";
import { useWorkspace } from "./data";
import { readValue, storeValue } from "./lib/workspace";
import { putView, readViews, viewsKey, type SavedView } from "./lib/views";

function subscribe(change: () => void) {
  window.addEventListener("storage", change);
  window.addEventListener("pilot:views", change);
  return () => {
    window.removeEventListener("storage", change);
    window.removeEventListener("pilot:views", change);
  };
}

export function useSavedViews() {
  const { data } = useWorkspace();
  const key = viewsKey(data.user.username, publicApiBaseUrl());
  const raw = useSyncExternalStore(subscribe, () => readValue(key), () => null);
  const views = useMemo(() => readViews(raw), [raw]);
  function persist(next: SavedView[]) {
    if (raw !== readValue(key)) throw new Error("Views changed in another tab. Reopen this dialog.");
    if (!storeValue(key, next.length ? JSON.stringify(next) : null)) {
      throw new Error("This browser couldn’t save the change. Check site storage permissions.");
    }
    window.dispatchEvent(new Event("pilot:views"));
  }
  return {
    views,
    save: (view: SavedView) => persist(putView(views, view)),
    remove: (id: string) => persist(views.filter(v => v.id !== id)),
  };
}
