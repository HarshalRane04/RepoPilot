import { Check, Github, ChevronRight, CircleDashed, FileDiff, GitPullRequest, Minus, Search, ShieldCheck, X } from "lucide-react";
import { useState } from "react";
import { SavedPR, SavedList } from "./saved-pulls";
import type { ReadingList } from "./lib/pulls";
import type { Review } from "../lib/api";
import { useClock, useDebounced, useResource, useWorkspace } from "./data";
import { eventTone, plain, repositoryFor, repositoryName, taskNumber } from "./lib/workspace";
import { Badge, Button, Empty, ErrorBox, Loading, Pager, Relative, Title } from "./components/ui";

type Item = {
  run_id: string; state: string; issue_id: string; title: string; number: number; repository_id: string;
  pr_id: string | null; ci_status: string | null; status: string | null; pr_number: number | null;
  local: boolean | null; created_at: string; patch_hash: string | null; file_count: number; viewed: number;
  additions: number; deletions: number; validation: Review["validation"]; scan: Review["scan"]; open_findings: number;
};
type ReviewPage = { total: number; offset: number; limit: number; items: Item[] };
const modes = { all: "All", pending: "Open", github: "GitHub", local: "Local", closed: "Done" };
export default function Reviews() {
  const { route, scope } = useWorkspace();
  const id = route.params.get("saved");
  return id ? <SavedPR key={id} id={id} /> : <ReviewHome key={route.params.get("list") === "saved" ? "saved" : scope?.id} />;
}

function ReviewHome() {
  const { route, open } = useWorkspace();
  const saved = route.params.get("list") === "saved";
  const list = useResource<ReadingList>("/saved-pulls");
  return <div className="page reviews">
    <Title title="Reviews" description={saved ? "Read-only GitHub snapshots and your personal review progress." :
      "Draft PR records marked Local stay in RepoPilot. GitHub PRs link to the published draft."} actions={<Button icon={Github} onClick={() => open({ pull: "" })}>Open GitHub PR</Button>} />
    <nav aria-label="Review source" className="tabs">
      <a href="#pull-requests" aria-current={!saved ? "page" : undefined}><FileDiff size={15} />Task reviews</a>
      <a href="#pull-requests?list=saved" aria-current={saved ? "page" : undefined}><GitPullRequest size={15} />Saved PRs
        {list.data && <span>{list.data.items.length}</span>}</a>
    </nav>
    {saved ? <SavedList list={list} /> : <TaskReviews />}
  </div>;
}

function TaskReviews() {
  const { scope, data, setScope } = useWorkspace();
  const [query, setQuery] = useState("");
  const [ci, setCi] = useState("all");
  const [mode, setMode] = useState("all");
  const [offset, change] = useState(0);
  const search = useDebounced(query.trim());
  const filters = new URLSearchParams({ q: search, mode, ci, offset: String(offset) });
  if (scope) for (const id of new Set([scope.id, ...scope.alias_ids || []])) filters.append("repository_id", id);
  const { data: reviews, error, mutate } = useResource<ReviewPage>("/workspace/reviews?" + filters, {
    refreshInterval: data.queue.counts.active ? 5000 : 30000,
  });
  const now = useClock();
  const reset = () => { setQuery(""); setCi("all"); setMode("all"); setScope(null); change(0); };
  const filtering = query || ci !== "all" || mode !== "all" || scope || offset;
  return <>
    <div className="filter-line">
      <div className="filters" role="group" aria-label="Review type">
        {Object.entries(modes).map(([value, name]) => <button key={value} aria-pressed={mode === value}
          onClick={() => { setMode(value); change(0); }}>{name}</button>)}
      </div>
      <div className="filter-actions">
        <label className="input-icon"><Search size={14} /><input type="search" value={query} aria-label="Search reviews"
          onChange={e => { setQuery(e.target.value); change(0); }} placeholder="Title, repo or #…" maxLength={120} /></label>
        <select value={ci} aria-label="Filter reviews by CI status" onChange={e => { setCi(e.target.value); change(0); }}>
          <option value="all">All CI states</option><option value="success">Passing</option>
          <option value="failure">Failed or cancelled</option><option value="waiting">Waiting for CI</option>
          <option value="none">No CI result</option>
        </select>
      </div>
    </div>
    <ErrorBox error={error} retry={() => mutate()} />
    {!reviews && !error && <Loading />}
    {reviews && !reviews.items.length && <Empty title={filtering ? "No matching reviews" : "No reviews yet"} icon={GitPullRequest}
      action={filtering ? <Button onClick={reset}>Clear filters</Button> : <a className="btn" href="#new-task">Start a task</a>}>
      {filtering ? "Try a different repository or CI filter." : "Changes appear here after the agent finishes its checks."}
    </Empty>}
    {reviews && !!reviews.items.length && <>
      <div className="review-head"><span>Change</span><span>Files</span><span>Checks</span><span>Security</span><span>GitHub CI</span><span>Created</span></div>
      {reviews.items.map(row => {
        const repo = repositoryFor(data.repositories, row.repository_id);
        const { validation, scan } = row;
        const done = ["LOCAL_REVIEWED", "MERGED_OR_CLOSED"].includes(row.state);
        const base = row.pr_id ? "#pull-requests/" + row.pr_id : "#runs/" + row.run_id;
        const local = row.local || !row.pr_id;
        const recordLabel = row.pr_number ? (row.local ? "L-" : "#") + row.pr_number : "Publish pending";
        const CheckIcon = validation.status === "passed" ? Check : validation.status === "failed" ? X : CircleDashed;
        const ciStatus = local ? null : row.ci_status || "pending";
        const state = done ? row.state === "LOCAL_REVIEWED" ? "Reviewed" : "Closed" :
          row.local ? "Local" : row.pr_id ? plain(row.status) : "Unpublished";
        return <article key={row.pr_id || row.run_id} className="review-row">
          <a className="review-name" href={base + "?tab=changes"}>
            {local ? <FileDiff size={17} /> : <GitPullRequest size={17} />}
            <span className="identity">
              <strong>{row.title}</strong>
              <small><code>{recordLabel}</code><span>{repositoryName(repo)}</span>
                <span>{taskNumber(row.number)}</span><Badge tone={done ? "positive" : "muted"}>{state}</Badge></small>
            </span>
          </a>
          <a className="diff-counts" href={base + "?tab=changes"}>
            <span><code className="positive ink">+{row.additions}</code> <code className="danger ink">−{row.deletions}</code></span>
            <small>{row.viewed}/{row.file_count} viewed</small>
          </a>
          <a href={base + "?tab=checks"} title={validation.reason || plain(validation.status)} className={`inline ink ${eventTone(validation.status)}`}>
            <CheckIcon size={15} />{validation.total && validation.status !== "incomplete" ? `${validation.passed}/${validation.total}` : plain(validation.status)}
          </a>
          <a href={base + "?tab=checks"} className={`inline ink ${row.open_findings ? "danger" : eventTone(scan.status)}`}>
            <ShieldCheck size={14} />{row.open_findings ? `${row.open_findings} open` : plain(scan.status)}
          </a>
          <a href={base + "?tab=checks"} className={`inline ink ${eventTone(ciStatus)}`}>
            {ciStatus ? <><i className="dot" />{plain(ciStatus)}</> : <><Minus size={13} /> No CI</>}
          </a>
          <Relative date={row.created_at} now={now} /><ChevronRight size={15} />
        </article>;
      })}
    </>}
    {reviews && <Pager {...reviews} change={change} />}
  </>;
}
