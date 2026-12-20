import { ArrowUpRight, ChevronRight, Terminal } from "lucide-react";
import { useResource, useWorkspace } from "../data";
import { sessionHint, sessionLabel, sessionPoll, sessionTools, type Session } from "../lib/coding-sessions";
import { clients } from "../lib/handoff";
import { duration, formatDate } from "../lib/workspace";
import { Badge, Button } from "./ui";

type Props = {
  view: "agents" | "active" | "dialog" | "task" | "history";
  task?: string;
  plan?: string | null;
  repository?: string[];
  onReview?: () => void;
};

export function useCodingSessions({ task, repository, view }: Partial<Props>, enabled = true) {
  const { data: workspace } = useWorkspace();
  const owner = workspace.runtime.environment === "local" && workspace.user.mode === "local-dev-header-auth" &&
    workspace.user.role === "owner" && !workspace.user.github_user_id;
  const path = "/integrations/sessions" + (task ? "?task=" + encodeURIComponent(task) :
    repository?.length ? "?" + repository.map(id => "repository=" + encodeURIComponent(id)).join("&") : "");
  return useResource<{ sessions: Session[] }>(enabled && owner ? path : null, {
    refreshInterval: result => sessionPoll(result?.sessions, view === "dialog"), shouldRetryOnError: false,
  });
}

export function CodingSessions(props: Props) {
  const feed = useCodingSessions(props);
  return <SessionList {...props} feed={feed} />;
}

export function SessionList({ view, task, plan, onReview, feed }: Props & { feed: ReturnType<typeof useCodingSessions> }) {
  const { data, error } = feed;
  if (error) return view === "dialog" || data?.sessions.some(s => s.status === "running") ?
    <p className="quiet" role="status">CLI updates unavailable. Check your terminal.</p> : null;
  const entries = data?.sessions || [];
  const inDialog = view === "dialog";
  const summary = view === "task" || inDialog;
  const visible = entries.filter(row => {
    if (view === "active") return row.status === "running";
    if (summary) return row.plan === plan && (row.status === "running" || !!row.proposal);
    return true;
  });
  if (!visible.length) return null;
  const running = visible.filter(s => s.status === "running").length;
  const max = summary ? 1 : view === "agents" ? Math.min(3, Math.max(1, running)) : 3;
  const display = (row: Session) => {
    const live = row.status === "running";
    const hint = sessionHint(row);
    const canOpen = row.proposal && plan === row.plan && onReview;
    const tools = sessionTools(row);
    const cli = clients[row.client];
    const elapsed = Date.parse(row.updated_at) - Date.parse(row.started_at);
    return <div key={row.session} className="cli-session">
      <div className="cli-meta">
        {live && <i className="dot pulse info" aria-label="Running" />}
        <strong>{cli}</strong>
        {row.version && <code>v{row.version}</code>}
        <span>{row.proposing ? "Proposal" : "Read only"}</span>
        <Badge tone={row.status === "failed" ? "danger" : live ? "info" : hint ? "warning" : row.proposal ? "positive" : "muted"}>
          {sessionLabel(row)}
        </Badge>
        <small title={formatDate(row.updated_at)}>{live ? "Live" : row.status === "quiet" ?
          "Last seen " + formatDate(row.updated_at) : duration(Math.max(0, elapsed))}</small>
        {canOpen && <Button onClick={onReview}>View latest plan</Button>}
      </div>
      {(!task || (view === "history" && row.proposal_run)) && <a href={row.proposal_run ?
        `#runs/${row.proposal_run}?tab=changes` : `#issues/${row.task}?tab=activity`}>
        <span>{task ? `View v${row.proposal_version} changes` : `${row.repository} · ${row.title}`}</span><ArrowUpRight size={14} />
      </a>}
      {!!tools.length && <ol aria-label={cli + " tool activity"}>{tools.map(tool =>
        <li key={tool}><ChevronRight size={12} />{tool}</li>)}</ol>}
      {hint && <small>{hint}</small>}
    </div>;
  };
  const ordered = visible.slice().sort((a, b) => Number(b.status === "running") - Number(a.status === "running"));
  return <section className="cli-sessions" aria-label="Coding sessions">
    {!summary && <h3><Terminal size={15} />Coding sessions <small>Local CLI · active first</small></h3>}
    <div aria-live="polite">{ordered.slice(0, max).map(display)}</div>
    {ordered.length > max && <details><summary>{ordered.length - max} more {ordered.length - max === 1 ? "session" : "sessions"}</summary>
      {ordered.slice(max).map(display)}
    </details>}
    {view === "history" && <p>Activity comes from the local launcher. Your CLI account tracks its own usage.</p>}
  </section>;
}
