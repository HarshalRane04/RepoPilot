"use client";

import dynamic from "next/dynamic";
import { useCallback, useEffect, useRef, useState } from "react";
import { SWRConfig, useSWRConfig } from "swr";
import { AlertTriangle, Github, RefreshCw, WifiOff, X } from "lucide-react";
import type { Bootstrap, GitHubLoginResponse, Workspace } from "../lib/api";
import { ApiError, publicApiBaseUrl, request, workspacePath } from "../lib/http";
import { useWorkspaceRoute } from "./use-workspace-route";
import { WorkspaceProvider, useAction, useResource, useWorkspace, type ModalName, type TaskHeaderInfo, type Theme } from "./data";
import { allowCharacterKey, characterKeyPreference } from "./lib/shortcuts";
import { isCommandSearchShortcut } from "./lib/operator-console-state";
import { can, go, readValue, repositoryFor, safeGitHubLink, storeValue, type Tone } from "./lib/workspace";
import { Button, ErrorBox, IconButton, Loading, Notice } from "./components/ui";
import { Sidebar, Topbar, Brand, Dialogs } from "./navigation";
import { Inbox, Agents } from "./tasks";
import { Composer } from "./composer";

const Workbench = dynamic(() => import("./workbench"), { loading: () => <Loading /> });
const Reviews = dynamic(() => import("./reviews"), { loading: () => <Loading /> });
const Repositories = dynamic(() => import("./repositories"), { loading: () => <Loading /> });
const Integrations = dynamic(() => import("./integrations"), { loading: () => <Loading /> });
const Settings = dynamic(() => import("./settings-panel"), { loading: () => <Loading /> });
const Tools = dynamic(() => import("./tools"), { loading: () => <Loading /> });

export function OperatorConsole({ initial }: { initial: Bootstrap }) {
  return <SWRConfig value={{
    provider: () => new Map(),
    revalidateOnFocus: true, revalidateOnReconnect: true, focusThrottleInterval: 5000,
    dedupingInterval: 1200, errorRetryCount: 2,
    shouldRetryOnError: (e: ApiError) => !e.status || e.status >= 500,
  }}><BootstrapScreen initial={initial} /></SWRConfig>;
}

function BootstrapScreen({ initial }: { initial: Bootstrap }) {
  const workspace = useResource<Workspace>(workspacePath, {
    fallbackData: initial.data ?? undefined,
    revalidateOnMount: !initial.data,
    refreshInterval: data => data?.queue.counts.active ? 3000 : 30000,
  });
  const auth = [401, 403].includes(workspace.error?.status ?? initial.status);
  if (workspace.error?.status === 401 || workspace.error?.status === 403 || !workspace.data) {
    return <Unavailable auth={auth} message={workspace.error?.message || initial.message}
      retry={() => workspace.mutate()} retrying={workspace.isValidating} />;
  }
  return <WorkspaceShell key={workspace.data.user.username} data={workspace.data} offline={!!workspace.error} />;
}

export function SignIn() {
  const action = useAction();
  return <>
    <Button icon={Github} loading={action.pending} onClick={() => action.run(async () => {
      const response = await request<GitHubLoginResponse>("/auth/github/login");
      const target = safeGitHubLink(response.authorize_url);
      if (!target) throw new Error(response.next_step || "Configure GitHub OAuth on this installation first.");
      location.assign(target);
    })}>Sign in with GitHub</Button>
    <ErrorBox error={action.error} />
  </>;
}

function Unavailable({ auth, message, retry, retrying }: { auth: boolean; message?: string; retry: () => void; retrying: boolean }) {
  return <main className="unavailable" data-workspace-state={auth ? "signin" : "unavailable"}>
    <Brand />
    {auth ? <Github /> : <WifiOff />}
    <h1>{auth ? "Sign in to your workspace" : "Workspace unavailable"}</h1>
    <p>{auth ? "Use the GitHub account connected to this installation." : message}</p>
    {!auth && <code>{publicApiBaseUrl()}</code>}
    {auth && <SignIn />}
    <Button variant={auth ? "ghost" : "primary"} icon={RefreshCw} onClick={retry} loading={retrying}>Reconnect</Button>
  </main>;
}

function WorkspaceShell({ data, offline }: { data: Workspace; offline: boolean }) {
  const { mutate } = useSWRConfig();
  const route = useWorkspaceRoute();
  const lastHash = useRef(route.hash);
  const [modal, open] = useState<ModalName | null>(null);
  const [scopeId, setScopeId] = useState<string | null>(null);
  const [taskHeader, setTaskHeader] = useState<TaskHeaderInfo>();
  const [characterKeys, changeCharacterKeys] = useState(false);
  const [theme, changeTheme] = useState<Theme>("dark");
  const [collapsed, setCollapsed] = useState(false);
  const [mounted, setMounted] = useState(false);
  const [toast, setToast] = useState<{ message: string; tone: Tone } | null>(null);
  const scope = repositoryFor(data.repositories, scopeId);
  const scopeKey = "repopilot.scope." + data.user.username;
  const main = useRef<HTMLElement>(null);
  const notify = useCallback((message: string, tone: Tone = "positive") => setToast({ message, tone }), []);

  const refresh = useCallback(async (...paths: string[]) => {
    await Promise.all([
      mutate(workspacePath),
      mutate((key: unknown) => typeof key === "string" && (key.startsWith("/workspace/queue?") || key.startsWith("/workspace/reviews?") || paths.includes(key))),
    ]);
  }, [mutate]);

  function setScope(id: string | null) {
    setScopeId(id);
    storeValue(scopeKey, id, true);
  }
  function setTheme(value: Theme) {
    document.documentElement.dataset.theme = value;
    storeValue("repopilot.theme", value);
    changeTheme(value);
  }
  function toggleSidebar() {
    if (window.matchMedia("(max-width: 800px)").matches) return open("menu");
    storeValue("repopilot.compact", String(!collapsed));
    setCollapsed(!collapsed);
  }

  function setCharacterKeys(enabled: boolean) {
    changeCharacterKeys(enabled);
    if (!storeValue(characterKeyPreference, String(enabled))) {
      notify("Shortcut preferences will reset when you reload.", "warning");
    }
  }

  useEffect(() => {
    const load = () => changeCharacterKeys(readValue(characterKeyPreference) !== "false");
    const changed = (event: StorageEvent) => {
      if (!event.key || event.key === characterKeyPreference) load();
    };
    load();
    window.addEventListener("storage", changed);
    return () => window.removeEventListener("storage", changed);
  }, []);

  useEffect(() => {
    setScopeId(readValue(scopeKey, true));
    setCollapsed(readValue("repopilot.compact") === "true");
    changeTheme((document.documentElement.dataset.theme as Theme) || "dark");
    setMounted(true);
  }, [scopeKey]);

  useEffect(() => {
    const previous = lastHash.current;
    if (route.hash === previous) return;
    lastHash.current = route.hash;
    open(null);
    if (route.taskTab && previous.split("?")[0] === route.hash.split("?")[0]) {
      const tab = document.getElementById("tab-" + route.taskTab);
      tab?.focus({ preventScroll: true });
      tab?.scrollIntoView({ block: "nearest", inline: "nearest" });
      return;
    }
    main.current?.scrollTo(0, 0);
    main.current?.focus({ preventScroll: true });
  }, [route]);

  useEffect(() => {
    if (!toast) return;
    const timer = setTimeout(() => setToast(null), toast.tone === "danger" ? 9500 : 4100);
    return () => clearTimeout(timer);
  }, [toast]);

  useEffect(() => {
    function shortcuts(e: KeyboardEvent) {
      if (e.defaultPrevented || e.isComposing || e.repeat || e.altKey) return;
      const key = e.key.toLowerCase();
      if (isCommandSearchShortcut(e)) {
        if (modal !== "search" && (modal || document.querySelector("dialog[open]"))) return;
        e.preventDefault();
        return open(modal ? null : "search");
      }
      if (!characterKeys || modal || !allowCharacterKey(e)) return;
      if (key === "n") go("new-task");
      if (key === "?") open("shortcuts");
      if (key === "/") { e.preventDefault(); open("search"); }
    }
    document.addEventListener("keydown", shortcuts);
    return () => document.removeEventListener("keydown", shortcuts);
  }, [modal, characterKeys]);

  return <WorkspaceProvider.Provider value={{
    characterKeys, setCharacterKeys,
    data, route, scope, setScope, theme, setTheme, open, modal, refresh, notify, offline, setTaskHeader,
  }}>
    <a className="skip" href="#main" onClick={e => { e.preventDefault(); main.current?.focus(); }}>Skip to content</a>
    <div className={`shell${collapsed ? " compact" : ""}`}>
      <aside className="desktop-nav"><Sidebar /></aside>
      <div className="pane">
        <Topbar toggle={toggleSidebar} collapsed={collapsed} task={taskHeader?.route === route.hash.split("?")[0] ? taskHeader : undefined} />
        {offline && <Notice tone="danger" action={<Button onClick={() => refresh()}>Reconnect</Button>}>
          Offline. These are the last known results. Reconnect to update the workspace.
        </Notice>}
        <main ref={main} id="main" data-workspace-state={offline ? "offline" : "loaded"} tabIndex={-1}>
          {mounted ? <Screen /> : <Loading>Opening workspace…</Loading>}
        </main>
      </div>
    </div>
    {modal && <Dialogs key={typeof modal === "string" ? modal : "pull"} />}
    {toast && <div className={`toast ${toast.tone}`} role={toast.tone === "danger" ? "alert" : "status"}>
      {toast.tone === "danger" ? <AlertTriangle size={16} /> : <i className="dot" />}
      <span>{toast.message}</span>
      <IconButton label="Dismiss" icon={X} onClick={() => setToast(null)} />
    </div>}
  </WorkspaceProvider.Provider>;
}

function Screen() {
  const { data, route } = useWorkspace();
  const id = route.entityId;
  switch (route.view) {
    case "agent-runs": return id ? <Workbench key={id} runId={id} /> : <Agents key={route.hash} />;
    case "issue-detail": return <Workbench key={id} issueId={id} />;
    case "run-trace": return <Workbench key={id} runId={id} />;
    case "pull-request-detail": return <Workbench key={id} prId={id} />;
    case "pull-requests": return <Reviews />;
    case "repositories": case "repository-detail": return <Repositories key={id} />;
    case "profile": case "audit-logs": case "security": case "security-detail": case "evaluations":
      return <Tools key={route.view} />;
    case "integrations": return <Integrations />;
    case "settings": case "connect": case "setup": return <Settings />;
    case "new-task": return <Composer key={route.params.get("repo")} />;
    case "issues": return <Inbox key={route.hash} />;
    default: return data.queue.total || !can(data.user.role, "write") ? <Inbox key={route.hash} /> : <Composer first />;
  }
}
