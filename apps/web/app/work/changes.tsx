import { useMemo, useState } from "react";
import dynamic from "next/dynamic";
import { useSWRConfig } from "swr";
import { Check, CheckCheck, ChevronRight, FileDiff, FilePenLine, GitCompareArrows, GitPullRequest, ShieldCheck, Terminal } from "lucide-react";
import { FileReview, useReviewNotes, type ReviewChange } from "./file-review";
import type { Patch, Review } from "../../lib/api";
import { post, publicApiBaseUrl, request } from "../../lib/http";
import { useAction, useWorkspace } from "../data";
import { checkoutCommand } from "../lib/handoff";
import { can, eventTone, formatDate, go, repositoryFor, repositoryName } from "../lib/workspace";
import { checkCount, evidenceFor, filePatches, reviewComplete, reviewDrafts } from "../lib/review";
import { Badge, Button, CopyButton, Dialog, Empty, ErrorBox, Loading, Notice } from "../components/ui";
import { DownloadFile } from "../components/download";
import { useDesk } from "./desk";
import { comparisonLink, priorCaptures } from "../lib/attempts";
import { AttemptChanges } from "./attempt-changes";
import { ShareUpdate } from "./share-update";
import { PackageScripts } from "../components/review-checks";
import { ImportRange, PlanActions } from "./plan";

const EditTask = dynamic(() => import("../snapshot-editor").then(module => module.EditTask), { loading: () => <Loading /> });

export function Changes({ review }: { review: Review }) {
  const { link } = useDesk();
  const patch = review.patch;
  if (!patch) return <Empty icon={FileDiff} title="No patch captured"
    action={<a href={link("activity")} className="btn">Inspect activity</a>}>
    A diff appears after the worker records an edit or you import a proposal.
  </Empty>;
  if (!patch.changed_files.length || !patch.diff) return <Notice tone="warning">
    {patch.warning || "This run has no file changes to display."}
  </Notice>;
  return <PatchReview key={review.run_id + patch.patch_hash} review={review} patch={patch} />;
}

function PatchReview({ review, patch }: { review: Review; patch: Patch }) {
  const { data, route } = useWorkspace();
  const { mutate } = useSWRConfig();
  const { issue, writable, link, task, history, historical, reload } = useDesk();
  const files = patch.changed_files;
  const viewed = review.progress.viewed;
  const repo = repositoryFor(data.repositories, issue.repository_id);
  const diffs = useMemo(() => filePatches(patch), [patch]);
  const totals = files.reduce((acc, file) => [acc[0] + file.additions, acc[1] + file.deletions], [0, 0]);
  const action = useAction();
  const editable = writable && patch.verified && !review.progress.completed_at;
  const captured = patch.origin === "captured";
  const evidence = evidenceFor(review);
  const [editing, setEditing] = useState(false);
  const [confirm, setConfirm] = useState(false);
  const [showApply, setShowApply] = useState(false);
  const compare = route.params.get("since");
  const select = (id: string) => go(id ? comparisonLink(review.run_id, id) : link("changes"));
  const options = patch.verified && repo?.snapshot && data.runtime.environment === "local" && data.user.role === "owner" &&
    data.user.mode === "local-dev-header-auth" && !data.user.github_user_id && review.source?.commit_sha === repo.last_indexed_sha
    ? priorCaptures(history, review.run_id) : [];
  const earlier = options.find(attempt => attempt.id === compare);
  const notes = useReviewNotes(reviewDrafts(data.user.username, review));
  const canFinish = editable && !notes.dirty.length && !action.pending && reviewComplete(review);
  const publish = !historical && data.runtime.github_writes && task.status === "publish";
  const preview = repo?.snapshot && repo.base_sha && review.source?.commit_sha === repo.last_indexed_sha &&
    data.runtime.environment === "local" && data.user.role === "owner" && !data.user.github_user_id &&
    !data.runtime.local_blocker && review.pr?.local && !historical && files.length <= 5 &&
    files.every(file => ["create", "modify"].includes(file.change_type)) ?
    checkoutCommand(review.run_id, patch.patch_hash, publicApiBaseUrl()) : "";
  const returned = preview && !!review.progress.completed_at;
  const exportedCopy = repo?.snapshot && (!repo.base_sha || !!repo.git_links || !!repo.worktree_count);
  const filename = `repopilot-${patch.patch_hash.slice(0, 10)}.diff`;

  function update(path: string, change: ReviewChange & { finish?: boolean }) {
    if (change.finish && !canFinish) return;
    void action.run(async () => {
      const endpoint = `/runs/${review.run_id}/review`;
      const progress = await request<Review["progress"]>(endpoint, {
        method: "PATCH", body: { patch_hash: patch.patch_hash, ...(!change.finish && { path }), ...change },
      });
      await mutate<Review>(endpoint, last => last?.patch?.patch_hash === patch.patch_hash ? { ...last, progress } : last, { revalidate: false });
      if (change.note !== undefined) notes.saved(path, change.note, progress.notes[path] || "");
      if (change.finish) {
        if (preview) setShowApply(true);
        await reload();
      }
    });
  }
  const canEdit = editable && !historical && review.pr?.local && task.status === "local_review" && issue.plan &&
    task.run_id === review.run_id && review.state === "LOCAL_REVIEW" && can(data.user.role, "admin") &&
    !data.runtime.local_blocker && captured && repo?.snapshot && repo.index_id && files.length <= 5 &&
    files.every(file => ["create", "modify"].includes(file.change_type));
  if (earlier) return <AttemptChanges review={review} patch={patch} earlier={earlier} options={options} select={select} />;
  if (compare) return <Notice tone="warning" action={<a className="btn" href={link("changes")}>Full patch</a>}>
    This comparison is unavailable. Choose an earlier recorded patch from the same task and snapshot.
  </Notice>;
  if (editing && canEdit && repo) return <div className="repair">
    <EditTask repo={repo} close={() => setEditing(false)}
      repair={{ run: review.run_id, hash: patch.patch_hash, references: [] }} />
  </div>;
  return <div className="changes">
    <div className="review-summary">
      <strong>{files.length} {files.length === 1 ? "file" : "files"}</strong>
      <code className="positive ink">+{totals[0]}</code><code className="danger ink">−{totals[1]}</code>
      <a href={link("checks")} className={`inline ink ${eventTone(evidence.validation.state)}`}>
        <Terminal size={14} />{review.validation.total ? evidence.validation.state === "incomplete" ?
          "Checks incomplete" : `${review.validation.passed}/${checkCount(review)} checks` : "Checks pending"}
      </a>
      <a href={link("checks")} className={`inline ink ${eventTone(evidence.scan.state)}`}>
        <ShieldCheck size={14} />Scan · {evidence.scan.label}
      </a>
      <div className="flex-spacer" />
      {!!options.length && <Button icon={GitCompareArrows} variant="ghost" disabled={action.pending}
        onClick={() => select(options[0].id)}>Compare attempts</Button>}
      {canEdit && <Button icon={FilePenLine} disabled={!!notes.dirty.length || action.pending}
        onClick={() => setEditing(true)}>Edit patch</Button>}
      <ShareUpdate issue={issue} review={review} />
      {captured && patch.verified && patch.artifact_id && <>
        <DownloadFile path={`/runs/${review.run_id}/artifacts/${patch.artifact_id}`} filename={filename} label="Download patch" />
        <Button variant={returned ? "primary" : "ghost"} onClick={() => setShowApply(!showApply)} aria-expanded={showApply}>
          {returned ? "Bring back to Git" : "How to apply"}
        </Button>
      </>}
    </div>
    <ImportRange />
    {showApply && <div className="apply-guide">
      {returned ? <section>
        <div className="spread">
          <strong>Preview the remaining changes</strong>
          <CopyButton value={preview} label="Copy preview command" />
        </div>
        <p>Run from RepoPilot’s directory. Replace <code>/path/to/repo</code> with the Git root, even for a nested project.</p>
        <pre>{preview}</pre>
        {!!repo?.worktree_count && <p>Use the checkout with your original local edits, including any untracked files you selected.</p>}
        {repo?.git_links && <p>Keep the original Git links and targets in place. The preview verifies both without writing to either.</p>}
        <p>The preview compares your files with the base, the first export and this reviewed patch. It skips matches and stops on other edits.</p>
        <p>Add <code>--output correction.diff</code> to save the difference, or <code>--apply</code> to update files without staging them.</p>
      </section> : preview ? <p>Finish the local review to bring back just the remaining changes, including corrections to your original export.</p> : null}
      <details open={!returned}>
        <summary><ChevronRight size={14} />{exportedCopy ? "Apply to a copy of the snapshot" : "Apply the full patch to a clean copy"}</summary>
        {issue.plan?.plan.proposal?.head_sha && <p>The reviewed branch already contains these changes.</p>}
        {exportedCopy ? <p>Download Original source and extract it to a new folder outside the checkout. Save the patch next to that folder.
          Run these commands in the extracted root. The snapshot digest identifies the imported files. It may include local edits or regular copies of Git links.</p> :
          <p>Save the patch next to a clean copy at the base below. From the Git root, check that every file is listed. Git can skip paths inside a subdirectory.</p>}
        <pre>git apply --check --verbose ../{filename}{"\n"}git apply --verbose ../{filename}</pre>
        <div className="actions"><span className="quiet">{exportedCopy ? "Snapshot digest" : "Base"}</span><code>{review.source?.commit_sha || "Unknown"}</code>
          {repo?.snapshot && <DownloadFile path={`/local/${repo.id}/source.zip`} filename={repo.name + "-base.zip"} label="Original source" />}</div>
      </details>
    </div>}
    {patch.warning && <Notice tone="warning">{patch.warning}</Notice>}
    {!captured && <Notice tone="info" action={<a className="text-link" href={link("plan")}>Inspect plan</a>}>
      {task.status === "approval" ? "Proposed edits" : "Proposed patch"} · {issue.plan?.plan.commands_to_run?.join(", ") || "No checks planned"}
      {issue.plan?.plan.working_directory && <> in <code>{issue.plan.plan.working_directory === "." ?
        "repository root" : issue.plan.plan.working_directory}</code></>}
      {task.status === "approval" && ". Each check runs on a separate copy after approval."}
    </Notice>}
    {!captured && patch.verified && <PackageScripts info={patch.package} commands={issue.plan?.plan.commands_to_run || []} />}
    {captured && !reviewComplete(review) && (review.pr?.local || publish) && !review.progress.completed_at &&
      <p className="quiet small">
        {viewed.length < files.length ? "Mark each file as viewed after inspection." : "Check the validation and security results before completing this review."}
      </p>}
    <ErrorBox error={action.error} retry={reload} />
    <FileReview sessionId={data.user.username + "." + review.run_id + "." + patch.patch_hash} files={files} viewed={viewed} editable={editable} pending={action.pending}
      update={update} notes={notes} filePatch={(_, i) => diffs?.[i] ?? undefined} fallback={patch.diff ?? undefined}
      treeFoot={<>
        <span title={patch.patch_hash}>Patch <code>{patch.patch_hash.slice(0, 9)}</code></span>
        <CopyButton value={patch.patch_hash} compact label="Copy patch hash" />
      </>}>
      {review.progress.completed_at || task.status === "reviewed" ? <Badge tone="positive">
        <CheckCheck size={14} />Local review complete{review.progress.completed_at ? " · " + formatDate(review.progress.completed_at) : ""}
      </Badge> : writable && task.status === "local_review" ?
        <Button variant="primary" icon={Check} loading={action.pending} disabled={!canFinish}
          onClick={() => update("", { finish: true })}>Finish local review</Button> : null}
      {publish && writable && <Button variant="primary" icon={GitPullRequest} disabled={!canFinish}
        onClick={() => setConfirm(true)}>Publish draft…</Button>}
      {task.status === "approval" && !captured && patch.verified && <PlanActions disableApprove={action.pending} />}
      {task.status === "blocked" && issue.plan?.plan.proposal && <PlanActions />}
    </FileReview>
    {confirm && <Publish close={() => setConfirm(false)} />}
  </div>;
}

function Publish({ close }: { close: () => void }) {
  const { issue, review, runId, reload } = useDesk();
  const { notify } = useWorkspace();
  const action = useAction();
  const [title, setTitle] = useState(issue.title);
  const [prefix, setPrefix] = useState("repopilot");
  const [comment, setComment] = useState(false);
  const [body, setBody] = useState(() => [
    "## Changes", ...(review?.patch?.changed_files ?? []).map(f => `- ${f.change_type === "create" ? "Add" : "Update"} \`${f.path}\`.`),
    "", "## Verification", ...(review?.checks ?? []).filter(c => c.current && c.status === "passed").map(c => `- Passed \`${c.command}\`.`),
  ].join("\n"));
  const valid = title.trim().length > 0 && body.trim().length > 0 && /^[a-zA-Z0-9_-]+(?:\/[a-zA-Z0-9_-]+)*$/.test(prefix);
  return <Dialog title="Publish a draft pull request?" close={() => !action.pending && close()}>
    <p>This will create a branch and a draft on <strong>{repositoryName(issue.repository)}</strong> targeting <code>{issue.repository?.default_branch}</code>.
      GitHub may notify watchers and start CI. The branch will stay unmerged.</p>
    <label className="field">Pull request title
      <input data-autofocus value={title} disabled={action.pending} maxLength={240} onChange={e => setTitle(e.target.value)} />
    </label>
    <label className="field">Description
      <textarea value={body} rows={7} maxLength={12000} disabled={action.pending} onChange={e => setBody(e.target.value)} />
    </label>
    <label className="field">Branch prefix
      <input value={prefix} disabled={action.pending} maxLength={64} onChange={e => setPrefix(e.target.value)} />
    </label>
    {issue.number > 0 && <label className="inline"><input type="checkbox" checked={comment} disabled={action.pending}
      onChange={e => setComment(e.target.checked)} />Also post a link on issue #{issue.number}</label>}
    <p className="quiet">Check the text for private details. Publishing patch <code title={review?.patch?.patch_hash}>{review?.patch?.patch_hash.slice(0, 12)}</code>.</p>
    <ErrorBox error={action.error} />
    <div className="actions end">
      <Button disabled={action.pending} onClick={close}>Cancel</Button>
      <Button variant="primary" disabled={!valid} loading={action.pending} icon={GitPullRequest} onClick={() => action.run(async () => {
        const hash = review?.patch?.patch_hash;
        if (!hash) throw new Error("Refresh the patch before publishing.");
        const result = await post<{ is_local_record: boolean; pr_number: number }>(
          `/runs/${runId}/open-draft-pr`, { confirmed_patch_hash: hash, title: title.trim(), body: body.trim(), branch_prefix: prefix, comment_on_issue: comment },
        );
        await reload();
        notify(result.is_local_record ? "Local review only. No GitHub PR was created." : `GitHub draft #${result.pr_number} created.`, result.is_local_record ? "warning" : "positive");
        close();
      })}>Publish to GitHub</Button>
    </div>
  </Dialog>;
}
