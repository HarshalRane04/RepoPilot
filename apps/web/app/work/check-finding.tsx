import { useState } from "react";
import { ArrowUpRight, ClipboardPenLine, GitPullRequest, NotebookPen } from "lucide-react";
import { post } from "../../lib/http";
import type { CheckFinding } from "../../lib/api";
import { Badge, Button, CopyButton, Dialog, ErrorBox, Loading } from "../components/ui";
import { useAction, useResource, useWorkspace } from "../data";
import { findingText, outcomes, savedCheckLinks, savedForCheck } from "../lib/check-comparison";
import { savedLink, snapshotChecks, type ReadingList } from "../lib/pulls";
import { formatDate } from "../lib/workspace";
import { useDesk } from "./desk";

export function CheckContext({ reference, snapshot, finding }: {
  reference: string; snapshot: string; finding?: CheckFinding;
}) {
  const { data } = useResource<ReadingList>("/saved-pulls");
  const links = savedCheckLinks(data?.items ?? [], reference, snapshot);
  return <section className="check-context">
    {finding ? <>
      <header>
        <h3><NotebookPen size={15} />{outcomes[finding.outcome]}</h3>
        <CopyButton label="Copy finding" value={findingText(reference, finding)} />
      </header>
      <p className="pre-wrap">{finding.notes}</p>
      <small>Recorded by {finding.reviewer} · <time dateTime={finding.recorded_at}>{formatDate(finding.recorded_at)}</time></small>
      <small>Manual observation. No patch approved or GitHub check updated.</small>
    </> : <p>Compare the failing step on this revision and the base under the same conditions.
      If you know the cause or cannot reproduce it, record what you found.</p>}
    <div className="actions">
      {links.map(({ href, label }) => <a key={href} href={href} className="btn">
        <GitPullRequest size={14} />Saved checks{links.length > 1 && " · " + label}
      </a>)}
      <a className="text-link" href={reference} target="_blank" rel="noreferrer">
        Open on GitHub <ArrowUpRight size={14} />
      </a>
    </div>
  </section>;
}

export function RecordFinding({ plan, snapshot, run }: { plan: string; snapshot: string; run: string }) {
  const { reload, pending } = useDesk();
  const { notify } = useWorkspace();
  const [open, show] = useState(false);
  const [choice, choose] = useState("");
  const [notes, write] = useState("");
  const save = useAction();
  function close() {
    if (!save.pending) show(false);
  }
  return <>
    <Button variant="primary" icon={ClipboardPenLine} disabled={pending} onClick={() => {
      save.clear();
      show(true);
    }}>Record finding</Button>
    {open && <Dialog title="Finish investigation" close={close} className="finding-dialog">
      <form onSubmit={e => {
        e.preventDefault();
        if (!choice || notes.trim().length < 3) return;
        void save.run(async () => {
          await post(`/plans/${plan}/finding`, { snapshot, run, outcome: choice, notes: notes.trim() });
          await reload();
          show(false);
          notify("Finding saved to this task. GitHub is unchanged.");
        });
      }}>
        <p>Save a reviewer observation for snapshot <code title={snapshot}>{snapshot.slice(0, 10)}</code>.
          This moves the task to Done. RepoPilot won’t run code or post to GitHub.</p>
        <label className="field">Result
          <select required data-autofocus value={choice} onChange={e => choose(e.target.value)} disabled={save.pending}>
            <option value="" disabled>Select a result…</option>
            {Object.entries(outcomes).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
          </select>
        </label>
        <label className="field">What did you find?
          <textarea required minLength={3} maxLength={2000} rows={5} value={notes} disabled={save.pending}
            aria-label="What did you find?" onChange={e => write(e.target.value)}
            placeholder="Describe the checks, revisions, results and any remaining work." />
          <small>Visible to this workspace. Leave out credentials and private logs. This entry is final.</small>
        </label>
        <ErrorBox error={save.error} />
        <div className="actions">
          <Button disabled={save.pending} onClick={close}>Cancel</Button>
          <Button type="submit" variant="primary" loading={save.pending} disabled={!choice || notes.trim().length < 3}>
            Save and finish
          </Button>
        </div>
      </form>
    </Dialog>}
  </>;
}

export function InvestigationEvidence() {
  const { issue, task, link, tab } = useDesk();
  const saved = useResource<ReadingList>("/saved-pulls");
  const reference = issue.reference_url ?? "";
  const sha = issue.plan?.plan.source?.commit_sha ?? "";
  const finished = task.status === "investigated";
  const checks = tab === "checks";
  const matches = savedForCheck(saved.data?.items ?? [], reference, sha);
  return <div className="split-detail evidence-lookup">
    <article className="plan-content">
      <header><h2>{checks ? "GitHub checks" : "Pull request changes"}</h2>
        <code title={sha}>{sha.slice(0, 10)}</code></header>
      <p>{checks ? "These totals cover the saved PR revision. Open the check on GitHub for its current result."
        : "The changes belong to the original pull request. No local edit was proposed in this investigation."}</p>
      <ErrorBox error={saved.error} retry={() => saved.mutate()} />
      {!saved.data && !saved.error && <Loading />}
      {saved.data && !matches.length && <p>No saved PR matches this exact revision.</p>}
      {matches.map(pull => {
        const totals = snapshotChecks(pull);
        return <a key={pull.id} className="callout-link" href={savedLink(pull.id, checks ? "checks" : "changes")}>
          <GitPullRequest size={16} />
          <span>{pull.repository}#{pull.number} · {pull.access === "public" ? "Public" : "GitHub App"}</span>
          {checks ? <Badge tone={totals.tone}>{totals.label}</Badge> :
            <Badge>{pull.file_count} {pull.file_count === 1 ? "file" : "files"}</Badge>}
          <small>{formatDate(pull.fetched_at)}</small>
          <ArrowUpRight size={14} />
        </a>;
      })}
      {checks && <a className="text-link" href={reference} target="_blank" rel="noreferrer">
        Open linked check on GitHub <ArrowUpRight size={14} /></a>}
    </article>
    <aside className="plan-side">
      <section>
        <h3>{finished ? "Investigation complete" : "Investigation in progress"}</h3>
        <p>{finished ? "A reviewer recorded a finding. No patch, test or scan ran in this task."
          : "No local check selected. A reviewer can record a finding or revise the plan."}</p>
        <a className="btn" href={link("plan")}>{finished ? "Read finding" : "Inspect plan"}</a>
      </section>
    </aside>
  </div>;
}
