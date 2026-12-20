import test from "node:test";
import assert from "node:assert/strict";
import { currentNotes, feedback, fileDiff, pullFromInput, pullStatus, savedLink, snapshotChecks, type PullDetail } from "./pulls.ts";
import { currentRoute } from "./workspace.ts";

const head = "a".repeat(40);
const row: PullDetail = {
  id: "1", access: "public", url: "https://github.com/example/core/pull/21", version: 3, fetched_at: "", head, base: "b".repeat(40),
  repository: "example/core", number: 21, title: "Small bug fix", author: "sample", state: "open",
  base_ref: "main", head_ref: "fix", file_count: 1, viewed_count: 0, viewed: [], additions: 1, deletions: 0,
  previous_head: null, previous_base: null, changed: 0, removed: [],
  files: [{ path: "fix example.ts", previous: null, additions: 1, deletions: 0, fingerprint: "now",
    patch: "@@ -0,0 +1 @@\n+fixed", warning: null, status: "added", change: "new" }],
  notes: [
    { path: "fix example.ts", text: "Line one\n# literal heading", head, fingerprint: "now" },
    { path: "removed", text: "omit removed", head, fingerprint: "old" },
  ],
  warnings: [], checks: [], check_count: 0, failed: 0, succeeded: 0,
};

test("missing, skipped and partial checks never render as passed", () => {
  assert.equal(snapshotChecks(row).label, "No checks reported");
  const some = { ...row, check_count: 5, succeeded: 5 };
  assert.equal(snapshotChecks(some).tone, "positive");
  assert.equal(snapshotChecks({ ...some, warnings: ["partial"] }).tone, "warning");
  assert.equal(snapshotChecks({ ...some, succeeded: 4, failed: 1 }).tone, "danger");
  assert.equal(snapshotChecks({ ...some, succeeded: 4 }).tone, "info");
  assert.equal(pullStatus("skipped").tone, "muted");
  assert.equal(pullStatus("neutral").tone, "muted");
  assert.equal(pullStatus("timed_out").tone, "danger");
});

test("copied review content contains only current notes, rendered as literal text", () => {
  assert.equal(currentNotes(row).length, 1);
  assert.match(feedback(row), /    Line one\n    # literal heading/);
  assert.doesNotMatch(feedback(row), /omit removed/);
  const changed = { ...row, files: [{ ...row.files[0], fingerprint: "later" }] };
  assert.equal(currentNotes(changed).length, 0);
  assert.doesNotMatch(feedback(changed), /literal heading/);
});

test("display format distinguishes adds, removals, missing hunks and renames", () => {
  const file = row.files[0];
  assert.match(fileDiff(file)!, /--- \/dev\/null\n\+\+\+ "b\/fix example.ts"/);
  assert.match(fileDiff({ ...file, status: "removed" })!, /\+\+\+ \/dev\/null\n/);
  assert.match(fileDiff({ ...file, status: "renamed", previous: "lib/before" })!, /--- a\/lib\/before/);
  assert.equal(fileDiff({ ...file, patch: null }), undefined);
});

test("a saved PR bookmark never opens a run-backed pull request", () => {
  const route = currentRoute(savedLink(row.id, "notes"));
  assert.equal(route.view, "pull-requests");
  assert.equal(route.entityId, null);
  assert.equal(route.params.get("section"), "notes");
  assert.equal(route.params.get("saved"), row.id);
});


test("PR review accepts complete GitHub links and discards URL parameters", () => {
  const url = "https://github.com/example/core/pull/21";
  for (const suffix of ["", "/", "/files", "/changes#diff-abc", "#diff-abc", "/checks?check_run_id=456", "?x=private"]) {
    assert.equal(pullFromInput(` ${url}${suffix} `), url);
  }
  for (const invalid of ["inspect " + url, url + "/extra", url + " with a note", url.replace(".com", ".com.example")]) {
    assert.equal(pullFromInput(invalid), "");
  }
});
