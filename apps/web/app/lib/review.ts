import type { IssueResponse, Patch, Review } from "../../lib/api.ts";
import { ciAnalysisConclusion, validationEvidencePresentation, securityEvidencePresentation } from "./operator-console-state.ts";
import { readValue, repositoryName, storeValue, taskNumber } from "./workspace.ts";

export function reviewDrafts(user: string, review: Review) {
  return noteDrafts(
    `${user}.${review.run_id}.${review.patch?.patch_hash}`,
    review.patch?.changed_files ?? [],
    path => Object.hasOwn(review.progress.notes, path) ? review.progress.notes[path] : "",
  );
}

export function noteDrafts(
  scope: string, files: { path: string }[], saved: (path: string) => string,
) {
  const key = (path: string) => `pilot.note.${scope}.${path}`;
  return {
    read() {
      const drafts = new Map<string, string>();
      for (const file of files) {
        const draft = readValue(key(file.path), true);
        if (draft !== null && draft.trim() !== saved(file.path)) drafts.set(file.path, draft);
      }
      return drafts;
    },
    saved,
    write(path: string, value: string | null) {
      return storeValue(key(path), value === null || value.trim() === saved(path) ? null : value, true);
    },
    dirty(drafts: Map<string, string>) {
      return Array.from(drafts.keys()).filter(path => drafts.get(path)?.trim() !== saved(path));
    },
  };
}

export function filePatches(patch: Pick<Patch, "diff" | "changed_files">) {
  const entries = patch.diff.split(/(?=^diff --git )/m);
  if (entries.length !== patch.changed_files.length || entries.some(raw => !raw.startsWith("diff --git "))) return null;
  return entries.map((raw, i) => {
    const file = patch.changed_files[i];
    // The backend uses sorted git paths and quotes paths containing spaces.
    const path = (prefix: string) => /[ "\\]/.test(file.path) ? JSON.stringify(prefix + file.path) : prefix + file.path;
    return raw.startsWith(`diff --git ${path("a/")} ${path("b/")}\n`) ? raw : null;
  });
}

export function proposalMatches(review: Review | undefined, runId: string, hash: string) {
  return !!(review && review.run_id === runId && review.patch?.verified &&
    review.patch.patch_hash === hash && review.patch.diff && review.patch.changed_files.length);
}

// Only summarize a single contiguous change whose lines fit in full.
// Multi-hunk changes go straight to the complete file review.
export function oneEdit(patch: Patch) {
  if (!patch.verified || patch.changed_files.length !== 1 || patch.diff.length > 8_000) return null;
  const raw = filePatches(patch)?.[0];
  const parts = raw?.split(/^@@ .*?@@.*?\n/m);
  if (!parts || parts.length !== 2) return null;
  const lines = parts[1].replace(/\n$/, "").split("\n");
  const first = lines.findIndex(line => /^[+-]/.test(line));
  let last = lines.length;
  while (last > first && lines[last - 1]?.startsWith(" ")) last--;
  const change = lines.slice(first, last);
  const file = patch.changed_files[0];
  if (first < 0 || !change.length || change.length > 7 || change.some(line => !/^[+-]/.test(line) || line.length > 160) ||
      change.filter(line => line.startsWith("+")).length !== file.additions ||
      change.filter(line => line.startsWith("-")).length !== file.deletions) return null;
  return { path: file.path, change };
}

export function checkCount(review: Review) {
  return review.validation.total + review.pending_commands.length;
}

export function evidenceFor(review: Review) {
  const recorded = review.patch?.origin === "captured" && review.patch.verified;
  const current_patch_hash = recorded && review.patch ? review.patch.patch_hash : null;
  const current = current_patch_hash && review.validation.patch_hash === current_patch_hash ?
    review.checks.filter(check => check.current) : [];
  const validation = validationEvidencePresentation({ current_patch_hash, validation_evidence: review.validation });
  const consistent = current.length === review.validation.total && !review.pending_commands.length &&
    current.every(check => ciAnalysisConclusion(check.status) === "success");
  return {
    current,
    validation: validation.passed && !consistent ?
      validationEvidencePresentation({ current_patch_hash, validation_evidence: { ...review.validation, status: "incomplete" } }) : validation,
    scan: securityEvidencePresentation({ current_patch_hash, security_scan: review.scan, security_findings: review.findings }),
  };
}

export function reviewComplete(review: Review) {
  const patch = review.patch;
  return !!(patch?.verified && patch.origin === "captured" && patch.changed_files.length &&
    new Set(review.progress.viewed).size === patch.changed_files.length &&
    patch.changed_files.every(f => review.progress.viewed.includes(f.path)) &&
    evidenceFor(review).validation.passed && !review.pending_commands.length && review.scan.status === "passed" &&
    review.validation.patch_hash === patch.patch_hash && review.scan.patch_hash === patch.patch_hash &&
    review.scan.completed && review.scan.finding_count === review.findings.length &&
    !review.findings.some(f => f.status === "open" && ["high", "critical"].includes(f.severity)));
}

const inline = (value: string) => value.replace(/[\r\n]+/g, " ").replace(/([\\\x60*_<>[\]()#])/g, "\\$1")
  .replace(/@/g, "@\u200b");

export function ciForPatch(remote: Review["pr"]) {
  const github = remote?.github;
  return github?.head && github.head === github.published_head ? ciAnalysisConclusion(remote?.ci_status) : "unknown";
}

export function handoff(issue: IssueResponse, review: Review) {
  const patch = review.patch;
  const { current: checks, validation, scan } = evidenceFor(review);
  const record = review.pr;
  const selection = issue.plan?.plan.proposal;
  const proposal = selection?.revised_from ?? selection;
  return [
    `## ${inline(issue.title)}`,
    `${inline(repositoryName(issue.repository))} · ${taskNumber(issue.number)} · run ${review.run_id}`,
    record?.local ? `Local review L-${record.number} · No GitHub PR or remote CI` :
      record ? `PR #${record.number} · CI ${ciForPatch(record)}` : "No PR recorded",
    `Source · ${review.source?.commit_sha || "unknown"}`,
    ...(selection?.revised_from ? ["Revised after import"] : []),
    ...(proposal?.checkout ? ["Origin · " + (proposal.checkout === "staged" ? "Git index" : "Working tree")] : []),
    ...(proposal?.omitted_manifests ? [`Partial review · ${proposal.omitted_manifests} configuration ${proposal.omitted_manifests === 1 ? "file" : "files"} omitted`] : []),
    ...(proposal?.omitted_untracked ? [`Partial review · ${proposal.omitted_untracked} untracked ${proposal.omitted_untracked === 1 ? "file" : "files"} omitted`] : []),
    ...(proposal?.head_sha ? [`Exported head · ${proposal.head_sha}`] : []),
    ...(proposal?.excluded_changes ? [`Partial review · ${proposal.excluded_changes} changed ${proposal.excluded_changes === 1 ? "path" : "paths"} excluded`] : []),
    `Patch · ${patch?.patch_hash || "unavailable"} · ${patch?.origin || "unknown"}${patch?.verified ? "" : " · unverified"}`,
    "",
    "### Changed files",
    ...(patch?.changed_files || []).map(f => `- ${f.change_type === "create" ? "New file · " : ""}${inline(f.path)} (+${f.additions} −${f.deletions})`),
    "",
    `### Validation · ${validation.state}`,
    ...(issue.plan?.plan.working_directory ? ["Working directory · " + inline(issue.plan.plan.working_directory)] : []),
    ...checks.map(c => `- ${inline(c.command)} · ${inline(c.status)}${c.duration_ms == null ? "" : " · " + c.duration_ms + " ms"}` +
      (c.comparison ? " · original snapshot " + c.comparison.status : "") +
      (c.regression ? " · original with changed tests " + c.regression.status : "")),
    ...review.pending_commands.map(command => `- ${inline(command)} · no result`),
    `- Security scan · ${scan.state} · ${review.scan.finding_count} findings`,
    `- Personal review · ${review.progress.viewed.length}/${patch?.changed_files.length || 0} viewed`,
  ].join("\n");
}
