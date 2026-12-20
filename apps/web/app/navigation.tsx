"use client";

import dynamic from "next/dynamic";
import { useEffect, useRef, useState, type KeyboardEvent } from "react";
import {
  Activity, ArrowUpRight, Bookmark, Boxes, Check, ChevronDown, ChevronRight, FileClock, FlaskConical,
  FolderGit2, GitPullRequest, Inbox, Keyboard, Layers, Menu, PanelLeft, PanelLeftOpen, Plus, Plug, Radio, RefreshCw,
  Search, Settings2, ShieldCheck, SquarePen, X, type LucideIcon,
} from "lucide-react";
import type { Health } from "../lib/api";
import { useAction, useDebounced, useQueue, useResource, useWorkspace, type TaskHeaderInfo } from "./data";
import { openView } from "./saved-views";
import { useSavedViews } from "./use-saved-views";
import { viewLink } from "./lib/views";
import { pullFromInput, savedLink, type ReadingList } from "./lib/pulls";
import { can, go, hasTaskFilter, repositoryLabel, isActive, linkToTask, plain, repositoryFor, repositoryName, states, taskNumber } from "./lib/workspace";
import { Badge, Dialog, ErrorBox, IconButton, Kbd, Loading } from "./components/ui";
import type { View } from "./lib/operator-console-state";

const OpenPR = dynamic(() => import("./saved-pulls").then(m => m.OpenPR), { loading: () => <Loading>Opening review…</Loading> });
const ImportDialog = dynamic(() => import("./import-dialog"), { loading: () => <Loading>Opening import…</Loading> });

type Destination = { title: string; path: View; icon: LucideIcon; children?: View[] };
const primary: Destination[] = [
  { title: "Inbox", path: "dashboard", icon: Inbox, children: ["issues", "issue-detail", "landing"] },
  { title: "Agents", path: "agent-runs", icon: Activity, children: ["run-trace"] },
  { title: "Reviews", path: "pull-requests", icon: GitPullRequest, children: ["pull-request-detail"] },
  { title: "Repositories", path: "repositories", icon: FolderGit2, children: ["repository-detail"] },
];
const secondary: Destination[] = [
  { title: "Integrations", path: "integrations", icon: Plug },
  { title: "Security", path: "security", icon: ShieldCheck, children: ["security-detail"] },
  { title: "Evaluations", path: "evaluations", icon: FlaskConical },
  { title: "Audit log", path: "audit-logs", icon: FileClock },
];
const destinations: Destination[] = [
  { title: "New task", path: "new-task", icon: SquarePen }, ...primary, ...secondary,
  { title: "Settings", path: "settings", icon: Settings2, children: ["connect", "setup"] },
  { title: "Account", path: "profile", icon: Boxes },
];

export function Brand() {
  return <a className="brand" href="#dashboard" aria-label="RepoPilot home">
    <img src="/pilot.svg" width="26" height="26" alt="" /><span>RepoPilot</span>
  </a>;
}

function NavItem({ entry, count }: { entry: Destination; count?: number }) {
  const { route, open, data } = useWorkspace();
  const first = !data.queue.total && can(data.user.role, "write") && route.view === "dashboard";
  const active = !first && (route.view === entry.path || entry.children?.includes(route.view));
  const Icon = entry.icon;
  return <a href={entry.path === "dashboard" && !data.queue.total ? "#issues" : "#" + entry.path} className="nav-item" title={entry.title} aria-label={entry.title}
    aria-current={active ? "page" : undefined} onClick={() => open(null)}>
    <Icon size={16} /><span>{entry.title}</span>
    {!!count && <span className="nav-count">{count}</span>}
  </a>;
}

export function Sidebar() {
  const { data, scope, setScope, open, route, characterKeys } = useWorkspace();
  const { views } = useSavedViews();
  const scoped = useQueue("all", "", scope);
  const counts = scoped.data?.counts;
  const recent = scoped.data?.items.slice(0, 6) || [];
  // The title can repeat across imports, and a local task number is unique
  // only inside its snapshot. Show a second line whenever the sidebar's
  // short title alone would be ambiguous.
  const recentRows = recent.map(task => {
    const repo = repositoryFor(data.repositories, task.repository_id);
    const title = task.title.trim().toLowerCase().slice(0, 22);
    const similar = recent.filter(other => other.title.trim().toLowerCase().slice(0, 22) === title);
    const reference = task.source_ref?.slice(0, 7) || task.id.slice(0, 7);
    const number = taskNumber(task.number);
    const identifier = [number, reference, repo?.name].filter(Boolean).join(" · ");
    return { task, identifier, duplicate: similar.length > 1,
      label: [task.title, repositoryName(repo), number, reference, states[task.status]?.label].join(" · ") };
  });
  const badges: Partial<Record<View, number>> = {
    dashboard: counts?.attention, "agent-runs": counts?.active,
    "pull-requests": counts?.review, security: scope ? undefined : data.open_findings,
  };
  const render = (item: Destination) => <NavItem key={item.path} entry={item} count={badges[item.path]} />;
  return <nav className="sidebar" aria-label="Workspace">
    <div className="sidebar-top"><Brand /><IconButton label="Search workspace" icon={Search} onClick={() => open("search")} /></div>
    {can(data.user.role, "write") && <a className="create-link nav-item" href="#new-task" aria-label="New task" title="New task"
      aria-current={route.view === "new-task" || (!data.queue.total && route.view === "dashboard") ? "page" : undefined}
      onClick={() => open(null)}>
      <SquarePen size={16} /><span>New task</span>{characterKeys && <Kbd>N</Kbd>}
    </a>}
    <div className="side-scroll">
      {scope && !hasTaskFilter(route) && <div className="nav-scope">
        <button onClick={() => open("scope")} title={"Filter tasks by repository · " + repositoryLabel(scope, data.repositories)}>
          <FolderGit2 size={14} />
          <span><small>Task filter</small>{repositoryLabel(scope, data.repositories, true)}</span>
        </button>
        <IconButton label="Clear task repository filter" icon={X} onClick={() => setScope(null)} />
      </div>}
      <div className="nav-group">{primary.map(render)}</div>
      <div className="nav-group more-group">{secondary.map(render)}</div>
      {!!views.length && <div className="recent">
        <p className="caption">Saved views</p>
        {views.slice(0, 4).map(item => <a key={item.id} href={viewLink(item)}
          className="recent-link" title={item.name} aria-current={route.hash === viewLink(item) ? "page" : undefined}
          onClick={e => {
            if (e.ctrlKey || e.metaKey || e.shiftKey || e.altKey || e.button !== 0) return;
            e.preventDefault();
            open(null);
            openView(item);
          }}>
          <Bookmark size={13} /><span>{item.name}</span>
        </a>)}
        {views.length > 4 && <button className="recent-link" onClick={() => open("search")}>Find more views…</button>}
      </div>}
      <div className="recent">
        <p className="caption">Recent tasks</p>
        {recentRows.length ? recentRows.map(({ task: t, identifier, duplicate, label }) =>
          <a key={t.id} href={linkToTask(t)} title={label} aria-label={label}
          className={`recent-link ${states[t.status]?.tone}`} aria-current={t.id === route.entityId ? "page" : undefined}
          onClick={() => open(null)}>
          <i className={`dot${isActive(t) ? " pulse" : ""}`} />
          <span>{t.title}{duplicate && <small>{identifier}</small>}</span>
        </a>) : <span className="quiet small">Your tasks will appear here.</span>}
      </div>
    </div>
    <div className="sidebar-bottom">
      <button className="nav-item" title="Keyboard shortcuts" aria-label="Keyboard shortcuts" onClick={() => open("shortcuts")}>
        <Keyboard size={16} /><span>Shortcuts</span>{characterKeys && <Kbd>?</Kbd>}
      </button>
      <NavItem entry={destinations[destinations.length - 2]} />
      <a href="#profile" className="account-link" title={data.user.username} aria-label="Account" onClick={() => open(null)}>
        <span className="avatar">{data.user.username[0]?.toUpperCase()}</span>
        <span><strong>{data.user.username}</strong><small>{plain(data.user.role)} · {plain(data.runtime.environment)}</small></span>
        <ChevronRight size={14} />
      </a>
    </div>
  </nav>;
}

export function Topbar({ toggle, collapsed, task }: { toggle: () => void; collapsed: boolean; task?: TaskHeaderInfo }) {
  const { data, route, offline, scope, open, refresh } = useWorkspace();
  const action = useAction();
  const dest = destinations.find(d => d.path === route.view || d.children?.includes(route.view));
  const title = !data.queue.total && can(data.user.role, "write") && route.view === "dashboard" ? "New task" : dest?.title;
  const canScope = hasTaskFilter(route);
  const repo = route.view === "repository-detail" ? repositoryFor(data.repositories, route.entityId) : null;
  const context = task ? task.number + " · " + task.title : repo ? repositoryName(repo) : null;
  const pageTitle = context || title || "Workspace";
  useEffect(() => { document.title = `${pageTitle} · RepoPilot`; }, [pageTitle]);
  return <header className="topbar">
    <IconButton className="desktop-only" icon={collapsed ? PanelLeftOpen : PanelLeft}
      label={collapsed ? "Expand sidebar" : "Collapse sidebar"} onClick={toggle} />
    <IconButton className="mobile-only" icon={Menu} label="Open navigation" onClick={toggle} />
    <div className="breadcrumbs">
      <a href={"#" + dest?.path}>{title}</a>
      {context && <><ChevronRight size={13} /><span className="current-page" title={context}>{context}</span></>}
      {canScope && data.repositories.length > 0 && <>
        <span className="divider">/</span>
        <button className="scope" onClick={() => open("scope")} title={scope ? repositoryLabel(scope, data.repositories) : "All repositories"}>
          <span>{scope ? repositoryLabel(scope, data.repositories, true) : "All repositories"}</span><ChevronDown size={13} />
        </button>
      </>}
    </div>
    <div className="topbar-actions">
      <button className="search-trigger" onClick={() => open("search")} aria-label="Find tasks and commands">
        <Search size={14} /><span>Search</span><Kbd>⌘ K</Kbd>
      </button>
      <button className={`mode-btn ${offline ? "danger" : ""}`} onClick={() => open("status")} title="Check services and permissions">
        <Radio size={14} /><span>{offline ? "Offline" : data.runtime.github_writes ? "GitHub writes on" : "Local records"}</span>
      </button>
      <IconButton icon={RefreshCw} label={task ? "Refresh task and workspace" : "Refresh workspace"} disabled={action.pending} className={action.pending ? "rotating" : ""}
        onClick={() => action.run(task?.reload ?? (() => refresh()))} />
    </div>
  </header>;
}

export function Dialogs() {
  const { modal, open, characterKeys, setCharacterKeys } = useWorkspace();
  const close = () => open(null);
  if (modal && typeof modal === "object") return <OpenPR initial={modal.pull} onOpened={modal.onOpened} close={close} />;
  switch (modal) {
    case "import": return <ImportDialog />;
    case "search": case "scope": return <Picker scopeOnly={modal === "scope"} />;
    case "status": return <Services />;
    case "menu": return <Dialog title="Navigation" className="drawer" close={close}><Sidebar /></Dialog>;
    case "shortcuts": return <Dialog title="Keyboard shortcuts" close={close}>
      <label className="check">
        <input type="checkbox" checked={characterKeys} onChange={e => setCharacterKeys(e.target.checked)} />
        Enable single-key shortcuts in this browser
      </label>
      <dl className="details-list">
        {[
          ["Search tasks, reviews and commands", "⌘ / Ctrl K"], ["Submit task", "⌘ / Ctrl ↵"],
          ["Open focused task", "Enter"], ["Close dialog", "Esc"],
          ...(characterKeys ? [
            ["Quick search", "/"], ["Start a task", "N"], ["Move through tasks", "J / K"],
            ["Next or previous file in review", "J / K"], ["Next or previous diff section", "] / ["],
            ["Toggle file viewed", "V"], ["Show shortcuts", "?"],
          ] : []),
        ].map(([title, keys]) => <div key={title}><dt>{title}</dt><dd><Kbd>{keys}</Kbd></dd></div>)}
      </dl>
    </Dialog>;
    default: return null;
  }
}

type Choice = { title: string; hint?: string; icon: LucideIcon; select: () => void };

function Picker({ scopeOnly }: { scopeOnly: boolean }) {
  const { data, open, setScope, scope } = useWorkspace();
  const [query, setQuery] = useState("");
  const [index, setIndex] = useState(0);
  const box = useRef<HTMLDivElement>(null);
  const search = useDebounced(query.trim());
  const { views } = useSavedViews();
  const pull = pullFromInput(query);
  const list = useResource<ReadingList>(scopeOnly ? null : "/saved-pulls");
  const remote = useQueue("all", scopeOnly || pullFromInput(search) ? "" : search);
  const searching = search !== query.trim() || remote.isLoading;
  const matches = (text: string) => text.toLowerCase().includes(query.trim().toLowerCase());
  const navigate = (hash: string) => { open(null); go(hash); };
  const selectScope = (id: string | null) => { setScope(id); open(null); };
  const repos: Choice[] = data.repositories.filter(r => matches([repositoryName(r), r.base_sha, r.last_indexed_sha].join(" "))).map(r => ({
    title: repositoryName(r), icon: scopeOnly && scope?.id === r.id ? Check : FolderGit2,
    hint: (r.base_sha || r.last_indexed_sha || "Unindexed").slice(0, 9),
    select: () => scopeOnly ? selectScope(r.id) : navigate("repositories/" + r.id),
  }));
  const items: Choice[] = scopeOnly ? [
    ...(matches("All repositories") ? [{ title: "All repositories", icon: scope ? Layers : Check, select: () => selectScope(null) }] : []), ...repos,
  ] : [
    ...(pull || matches("Open GitHub PR") ? [{
      title: "Open GitHub PR", icon: GitPullRequest, hint: pull || "Read only", select: () => open({ pull }),
    }] : []),
    ...views.filter(view => matches(view.name)).map(view => ({
      icon: Bookmark, title: view.name, hint: view.agents ? "Agents" : "Inbox", select: () => { open(null); openView(view); },
    })),
    ...(list.data?.items || []).filter(p => matches(`${p.repository} #${p.number} ${p.title} ${p.author}`))
      .slice(0, search ? 8 : 3).map(p => ({
        title: p.title, icon: GitPullRequest, hint: `${p.repository} #${p.number}`, select: () => navigate(savedLink(p.id)),
      })),
    ...destinations.filter(d => matches(d.title) && (d.path !== "new-task" || can(data.user.role, "write"))).map(d => ({ title: d.title, icon: d.icon, select: () => navigate(d.path) })),
    ...(matches("Saved GitHub PRs") ? [{ title: "Saved GitHub PRs", icon: GitPullRequest, select: () => navigate("pull-requests?list=saved") }] : []),
    ...(!data.runtime.local_blocker && can(data.user.role, "admin") && matches("Import files") ?
      [{ title: "Import files", icon: Plus, select: () => open("import") }] : []),
    ...(searching || pull ? [] : remote.data?.items || []).slice(0, 12).map(t => ({
      title: t.title, icon: t.pr_id ? GitPullRequest : SquarePen, select: () => navigate(linkToTask(t)),
      hint: [repositoryFor(data.repositories, t.repository_id)?.name, taskNumber(t.number), t.source_ref?.slice(0, 7),
        t.pr_number && (t.local ? "L-" : "#") + t.pr_number].filter(Boolean).join(" · "),
    })),
    ...repos.slice(0, 12),
  ];
  const current = Math.max(0, Math.min(index, items.length - 1));
  useEffect(() => {
    box.current?.children[current]?.scrollIntoView({ block: "nearest" });
  }, [current]);

  function keyboard(e: KeyboardEvent<HTMLInputElement>) {
    if (!items.length || e.nativeEvent.isComposing) return;
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault();
      setIndex((current + (e.key === "ArrowUp" ? -1 : 1) + items.length) % items.length);
    }
    if (e.key === "Enter") { e.preventDefault(); items[current].select(); }
  }
  return <Dialog close={() => open(null)} title={scopeOnly ? "Filter by repository" : "Search workspace"} className="palette">
    <label className="palette-input"><Search size={17} /><input value={query} data-autofocus maxLength={120}
      role="combobox" aria-autocomplete="list" aria-expanded aria-controls="results" aria-label="Search"
      aria-activedescendant={items.length ? "option-" + current : undefined} onKeyDown={keyboard}
      placeholder={scopeOnly ? "Find a repository…" : "Task, repository, PR number or command…"}
      onChange={e => { setIndex(0); setQuery(e.target.value); }} /></label>
    <div className="choices" role="listbox" id="results" ref={box}>
      {items.map(({ icon: Icon, title, select, hint }, i) =>
        <button type="button" key={i} id={"option-" + i} role="option" tabIndex={-1} aria-selected={current === i}
          onMouseMove={() => setIndex(i)} onClick={select}>
          <Icon size={16} /><span>{title}</span>{hint && <small>{hint}</small>}
        </button>)}
    </div>
    {!scopeOnly && <ErrorBox error={remote.error} />}
    {!items.length && <p className="quiet" role="status">{!scopeOnly && searching ? "Searching…" : "No matches"}</p>}
    <footer><Kbd>↑ ↓</Kbd> Navigate <Kbd>↵</Kbd> Open <Kbd>Esc</Kbd> Close</footer>
  </Dialog>;
}

export function ServiceList() {
  const ready = useResource<Health>("/ready", { refreshInterval: 15000, shouldRetryOnError: false });
  const health = (ready.error?.body as Health | undefined) ?? (!ready.error ? ready.data : undefined);
  if (!health?.checks) return ready.error ? <ErrorBox error={ready.error} retry={() => ready.mutate()} /> : <Loading />;
  return <dl className="details-list">
    {Object.entries(health.checks).map(([key, value]) => <div key={key}>
      <dt>{plain(key)}</dt><dd><Badge tone={value === "ok" ? "positive" : "danger"} dot>{value === "ok" ? "Available" : value}</Badge></dd>
    </div>)}
  </dl>;
}

function Services() {
  const { data: { runtime }, open } = useWorkspace();
  return <Dialog title="Workspace status" close={() => open(null)}>
    <ServiceList />
    <p className="quiet">{runtime.provider === "mock" ? "Deterministic local model" : runtime.model}
      {" · "}{runtime.github_writes ? "Publishing a draft requires confirmation." : "GitHub writes are disabled."}</p>
    <a className="text-link" href="#settings" onClick={() => open(null)}>Configuration <ArrowUpRight size={14} /></a>
  </Dialog>;
}
