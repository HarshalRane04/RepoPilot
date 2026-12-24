import type { IssueResponse, Review } from "../../lib/api.ts";
import { reportSource } from "./reports.ts";
import { ciForPatch, evidenceFor } from "./review.ts";

// Portable plain text for a tracker or discussion. No titles, logs, paths,
// repository names, notes, URLs, commands or other free-form input.
export function statusUpdate(issue: IssueResponse, review: Review) {
  const report = reportSource(issue.reference_url);
  const key = report && (report.provider === "linear" || report.provider === "jira") ? report.label + " · " : "";
  const patch = review.patch;
  const recorded = patch?.verified && patch.origin === "captured" && /^[0-9a-f]{64}$/i.test(patch.patch_hash);
  const selection = issue.plan?.plan.proposal;
  const proposal = selection?.revised_from ?? selection;
  const changes = proposal?.excluded_changes;
  const omitted = proposal?.omitted_untracked;
  const configs = proposal?.omitted_manifests;
  const count = patch?.changed_files.length || 0;
  const text = [key + (recorded ? "Patch " + patch.patch_hash.slice(0, 12) + " · " + count + (count === 1 ? " file" : " files") :
    patch?.origin === "proposed" && patch.verified ? "Proposed change · no verified result" : "No verified patch available")];
  if (selection?.revised_from) text.push("Revised after import.");
  if (changes || omitted || configs) text.push("Partial review. " + [
    configs && `${configs} config ${configs === 1 ? "file" : "files"} omitted`,
    changes && `${changes} changed ${changes === 1 ? "path" : "paths"} outside the selection`,
    omitted && `${omitted} untracked ${omitted === 1 ? "file" : "files"} omitted`,
  ].filter(Boolean).join(", ") + ".");
  if (recorded) {
    const proof = evidenceFor(review);
    const checks = proof.current;
    const matching = review.validation.patch_hash === patch.patch_hash && checks.length === review.validation.total && checks.length > 0;
    const remaining = review.pending_commands.length;
    const verified = matching && !remaining;
    const one = verified && checks.length === 1 ? checks[0] : null;
    const validated = verified && proof.validation.passed && checks.every(c => c.status === "passed");
    if (validated) text.push(checks.length === 1 ? "The patch passed its check." : `All ${checks.length} checks passed.`);
    else if (matching && proof.validation.state === "failed" && checks.some(c => c.status === "failed"))
      text.push("A patch check failed.");
    else text.push("Patch validation is incomplete.");
    if (remaining && review.validation.patch_hash === patch.patch_hash) {
      text.push(remaining === 1 ? "One planned check has no result." : `${remaining} planned checks have no result.`);
    }
    if (one && (validated || one.status === "failed")) {
      const comparison = one.comparison?.status;
      if (comparison === "failed" || comparison === "passed")
        text.push(`The same command ${comparison} on the original.`);
      const regression = one.regression?.status;
      if (regression === "failed" || regression === "passed")
        text.push(`With the changed tests, the original ${regression}.`);
    }
    text.push(proof.scan.passed ? "Security scan passed." : proof.scan.state === "failed" ?
      "Security scan needs attention." : "Security scan is incomplete.");
    if (review.pr?.local) text.push(review.progress.completed_at ? "Local review finished." : "Local review pending.");
  }
  const remote = review.pr && !review.pr.local ? review.pr : null;
  if (!remote) text.push("No GitHub PR or remote CI recorded.");
  else {
    const status = ciForPatch(remote);
    text.push("GitHub PR #" + remote.number + (status === "unknown" ? " · CI unconfirmed." : " · Last recorded CI " + status + "."));
  }
  return text[0] + "\n" + text.slice(1).join(" ");
}
