"use client";

import { createContext, useContext, useEffect, useRef, useState } from "react";
import useSWR, { type SWRConfiguration } from "swr";
import type { Queue, QueueView, RepositoryResponse, Workspace } from "../lib/api";
import { ApiError, errorMessage, request } from "../lib/http";
import { currentRoute, queuePath, type Tone } from "./lib/workspace";

export type Theme = "light" | "system" | "dark";
export type ModalName = { pull: string; onOpened?: () => void } | "search" | "import" | "shortcuts" | "status" | "scope" | "menu";
export type TaskHeaderInfo = { route: string; number: string; title: string; reload: () => Promise<void> };
export type WorkspaceContext = {
  setTaskHeader: (info?: TaskHeaderInfo) => void;
  data: Workspace;
  route: ReturnType<typeof currentRoute>;
  scope?: RepositoryResponse;
  setScope: (id: string | null) => void;
  characterKeys: boolean;
  setCharacterKeys: (enabled: boolean) => void;
  theme: Theme;
  setTheme: (t: Theme) => void;
  modal: ModalName | null;
  open: (name: ModalName | null) => void;
  refresh: (...paths: string[]) => Promise<void>;
  notify: (message: string, tone?: Tone) => void;
  offline: boolean;
};
export const WorkspaceProvider = createContext<WorkspaceContext | null>(null);

export function useWorkspace() {
  const value = useContext(WorkspaceProvider);
  if (!value) throw new Error("Missing workspace context");
  return value;
}

export function useResource<T>(path: string | null, options?: SWRConfiguration<T, ApiError>) {
  return useSWR<T, ApiError>(path, async (key: string) => request<T>(key), options);
}

export function useQueue(view: QueueView, query: string, scope?: RepositoryResponse, offset = 0, limit = 40, activeFirst = false) {
  const { data } = useWorkspace();
  const useDefault = !activeFirst && view === "all" && !query.trim() && !scope && !offset && limit === 40;
  const remote = useResource<Queue>(useDefault ? null : queuePath(view, query, scope, offset, limit, activeFirst), {
    refreshInterval: current => current?.counts.active ? 3000 : activeFirst ? 7500 : 30000,
  });
  return { ...remote, data: useDefault ? data.queue : remote.data };
}

// Prevent a second click or keyboard shortcut from issuing another mutation
// before React renders disabled controls. Retain the form when a request fails.
export function useAction() {
  const running = useRef(false);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");
  async function run(action: () => Promise<unknown>) {
    if (running.current) return;
    running.current = true;
    setPending(true);
    setError("");
    try {
      await action();
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      running.current = false;
      setPending(false);
    }
  }
  return { pending, error, clear: () => setError(""), run };
}

export function useDebounced<T>(input: T, delay = 230) {
  const [value, setValue] = useState(input);
  useEffect(() => {
    const timer = window.setTimeout(() => setValue(input), delay);
    return () => clearTimeout(timer);
  }, [input, delay]);
  return value;
}

export function useClock(interval = 30_000) {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const tick = () => { if (!document.hidden) setNow(Date.now()); };
    const timer = setInterval(tick, interval);
    document.addEventListener("visibilitychange", tick);
    return () => {
      clearInterval(timer);
      document.removeEventListener("visibilitychange", tick);
    };
  }, [interval]);
  return now;
}
