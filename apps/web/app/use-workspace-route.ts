"use client";

import { useMemo, useSyncExternalStore } from "react";
import { currentRoute } from "./lib/workspace";

function subscribeRoute(change: () => void) {
  const events = ["hashchange", "popstate", "pageshow", "focus"];
  for (const event of events) window.addEventListener(event, change);
  document.addEventListener("visibilitychange", change);
  return () => {
    for (const event of events) window.removeEventListener(event, change);
    document.removeEventListener("visibilitychange", change);
  };
}

// Fragments aren't sent to the server. Re-read the actual URL after restoring
// a page or replacing a client component, even when no hashchange was delivered.
export function useWorkspaceRoute() {
  const hash = useSyncExternalStore(subscribeRoute, () => window.location.hash, () => "");
  return useMemo(() => currentRoute(hash), [hash]);
}
