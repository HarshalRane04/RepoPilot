import { ArrowLeft, ArrowRight, GitCompareArrows } from "lucide-react";
import { useMemo } from "react";
import type { AttemptComparison, Patch, Review } from "../../lib/api";
import { Button, ErrorBox, Loading, Notice } from "../components/ui";
import { useResource } from "../data";
import { attemptLabel, matchesAttempts, type Attempt } from "../lib/attempts";
import { evidenceFor, filePatches } from "../lib/review";
import { eventTone, plain } from "../lib/workspace";
import { useDesk } from "./desk";
import { FileReview } from "./file-review";

type Props = {
  review: Review; patch: Patch; earlier: Attempt; options: Attempt[];
  select: (id: string) => void;
};

export function AttemptChanges({ review, patch, earlier, options, select }: Props) {
  const { link, task } = useDesk();
  const path = `/runs/${review.run_id}/review/changes-since/${earlier.id}` +
    `?patch_hash=${patch.patch_hash}&earlier_hash=${earlier.captured_hash}`;
  const result = useResource<AttemptComparison>(path, { shouldRetryOnError: false, revalidateOnFocus: false });
  const delta = result.data && !result.error && matchesAttempts(result.data, earlier, review.run_id, patch.patch_hash)
    ? result.data : null;
  const diffs = useMemo(() => delta && filePatches(delta), [delta]);
  const evidence = evidenceFor(review);
  const version = task.version ? "v" + task.version : review.run_id.slice(0, 8);
  const total = delta?.changed_files.reduce((n, f) => [n[0] + f.additions, n[1] + f.deletions], [0, 0]);
  return <div className="changes">
    <section className="attempt-diff" aria-label="Compare attempts">
      <div className="attempt-select">
        <label><GitCompareArrows size={15} />Compare
          <select aria-label="Compare against an earlier patch" value={earlier.id} onChange={e => select(e.target.value)}>
            {options.map(run => <option key={run.id} value={run.id}>{attemptLabel(run)}</option>)}
          </select>
        </label>
        <ArrowRight size={15} /><strong>{version}</strong>
        {total && <span className="inline">
          <code className="positive ink">+{total[0]}</code>
          <code className="danger ink">−{total[1]}</code>
        </span>}
        <div className="flex-spacer" />
        <Button icon={ArrowLeft} onClick={() => select("")}>Full patch</Button>
      </div>
      {delta && <div className="attempt-results">
        <a href={`#runs/${earlier.id}?tab=checks`} title={delta.earlier_hash}>
          {earlier.version && <strong>v{earlier.version}</strong>}
          <code>{delta.earlier_hash.slice(0, 9)}</code>
          <span className={eventTone(delta.earlier_validation) + " ink"}>Checks · {plain(delta.earlier_validation)}</span>
          <span>Scan · {plain(delta.earlier_scan)}</span>
        </a>
        <ArrowRight size={14} />
        <a href={link("checks")} title={patch.patch_hash}>
          {task.version && <strong>{version}</strong>}
          <code>{patch.patch_hash.slice(0, 9)}</code>
          {patch.origin === "captured" ? <>
            <span className={eventTone(evidence.validation.state) + " ink"}>Checks · {plain(evidence.validation.state)}</span>
            <span>Scan · {plain(evidence.scan.state)}</span>
          </> : <span>Proposed · Checks pending</span>}
        </a>
      </div>}
    </section>
    {result.isLoading && <Loading>Verifying the two patches…</Loading>}
    <ErrorBox error={result.error} retry={() => result.mutate()} />
    {result.data && !result.error && !delta && <Notice tone="warning">The attempt changed. Reopen the full patch.</Notice>}
    {delta && !delta.same_checks && <Notice tone="warning">The planned commands or their working directory changed. Check each attempt’s scope.</Notice>}
    {delta && (delta.changed_files.length ? <>
      <p className="quiet small">Only differences between these attempts are shown. Return to the full patch to review files and add notes.</p>
      <FileReview key={path} comparison files={delta.changed_files} filePatch={(_, index) => diffs?.[index] ?? undefined}
        fallback={delta.diff} treeFoot={<span>Read-only comparison</span>}>
        <Button onClick={() => select("")}>Review full patch</Button>
      </FileReview>
    </> : <Notice tone="info">Both attempts produced the same files. Their check results belong to each individual run.</Notice>)}
  </div>;
}
