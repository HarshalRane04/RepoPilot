import test from "node:test";
import assert from "node:assert/strict";
import { currentNotes, feedback, fileDiff, pullFromInput, pullStatus, savedLink, snapshotChecks, type PullDetail } from "./pulls.ts";
import { checkLink, checkRequest, evidenceText, findingText, fromPullHead, linkedTasks, sameChecks, savedCheckLinks, type CheckEvidence } from "./check-comparison.ts";
import { snapshotCommand } from "./handoff.ts";
import { reportSource } from "./reports.ts";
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

const check: CheckEvidence = {
  name: "build", source: "checks", run_id: "23", status: "failure", time: "2026-12-20T14:00:00Z", match: "matched",
  base: { status: "success", time: "2026-07-21T11:00:00Z", run_id: "17" },
  job: { workflow: "CI", run: "44", steps: ["Run tests"] },
};

test("saved PR evidence binds both revisions, saved version and every individual check", () => {
  const saved = { ...row, checks: [check] };
  assert.ok(sameChecks(saved, saved));
  for (const change of [
    { version: 4 }, { id: "other" }, { base: "c".repeat(40) }, { head: row.base },
    { checks: [] }, { checks: [{ ...check, run_id: "42" }] }, { checks: [{ ...check, source: "statuses" as const }] },
    { checks: [{ ...check, status: "success" }] }, { checks: [{ ...check, base: null }] },
  ]) assert.equal(sameChecks(saved, { ...saved, ...change }), false);
});

test("check drafts include the failed step and both dates without PR notes, diffs or assumptions about cause", () => {
  const evidence = evidenceText(row, check, check);
  assert.match(evidence, /2026-12-20/);
  assert.match(evidence, /2026-07-21/);
  assert.match(evidence, /Run tests/);
  assert.equal(evidence.split("\n").at(-1), "https://github.com/example/core/actions/runs/44/job/23");
  const request = checkRequest(row, check, check);
  assert.ok(request.body_text.includes(evidence));
  assert.match(request.body_text, /check should pass/);
  assert.match(checkRequest(row, check, check, "npm test").body_text, /Validate with `npm test`/);
  assert.doesNotMatch(checkRequest(row, check, check, "unknown").body_text, /Validate with/);
  assert.equal(request.reference_url, row.url + "/checks?check_run_id=23");
  assert.equal(reportSource(request.reference_url)?.label, "example/core#21 · Checks");
  assert.equal(reportSource(request.reference_url + "&private=ignore"), null);
  assert.equal(reportSource("https://github.com/a/../pull/1/checks"), null);
  assert.doesNotMatch(request.body_text, /literal heading|fix example|fixed/);
  const unknown = evidenceText(row, check, { ...check, base: null, match: "ambiguous", job: null });
  assert.match(unknown, /Multiple matches/);
  assert.doesNotMatch(unknown, /Passed|Run tests/);
  assert.equal(checkLink(row, { ...check, run_id: "../" }, check.job), row.url + "/checks");
});

test("snapshot handoff offers only clean indexed copies of the PR head", () => {
  const repo = { id: "x", owner: "local", name: "repo", issue_count: 0, default_branch: "main",
    snapshot: true, index_id: "index", index_status: "ready", indexed_file_count: 15, base_sha: head, last_indexed_sha: head };
  assert.ok(fromPullHead(repo, row));
  for (const change of [
    { last_indexed_sha: row.base }, { index_stale: true }, { base_sha: row.base }, { snapshot: false },
    { indexed_file_count: 0 }, { worktree_count: 2 }, { is_sample: true },
  ]) assert.equal(fromPullHead({ ...repo, ...change }, row), false);
  const preview = snapshotCommand(head, "http://127.0.0.1:8044", "http://localhost:3044");
  assert.equal(preview, `python3 scripts/repopilot.py /path/to/repo --commit ${head} --port 8044 --web-port 3044`);
  assert.equal(snapshotCommand(head + " --send", "http://localhost", "http://localhost"), "");
  assert.equal(snapshotCommand(head, "https://example.org", "http://localhost"), "");
});

test("investigation links keep both permission scopes but never open a different revision", () => {
  const url = row.url + "/checks?check_run_id=42";
  const installed = { ...row, id: "other", access: "installation" as const };
  const entries = [row, installed, { ...row, head: row.base }, { ...row, url: row.url + "2" }];
  assert.deepEqual(savedCheckLinks(entries, url.replace("/core", "/Core"), head), [
    { label: "Public", href: savedLink(row.id, "checks") },
    { label: "GitHub App", href: savedLink(installed.id, "checks") },
  ]);
  assert.deepEqual(savedCheckLinks(entries, url, head.slice(0, 10)), []);
  assert.deepEqual(savedCheckLinks(entries, "https://example.org", head), []);
});

test("copying a finding attributes the observation and never implies a passed check", () => {
  const text = findingText(row.url + "/checks", {
    outcome: "both", snapshot: head, notes: "Same dependency inputs on both revisions.", reviewer: "tester",
    run: "ignored", recorded_at: "2026-12-20T16:30:00Z",
  });
  assert.match(text, /Reproduced on both base and PR/);
  assert.ok(text.includes("Snapshot " + head));
  assert.match(text, /Recorded by tester/);
  assert.match(text, /GitHub CI status is unchanged/);
  assert.doesNotMatch(text, /passed|approved|ignored/);
});

test("an existing investigation is linked to a single check at the exact PR revision", () => {
  const reference = checkLink(row, check);
  const match = { reference_url: reference, source_ref: head };
  const candidates = [match, { ...match, source_ref: row.base }, { ...match, reference_url: reference + "2" },
    { ...match, reference_url: row.url + "/checks" }, { ...match, reference_url: null }];
  assert.deepEqual(linkedTasks(row, check, candidates), [match]);
  assert.deepEqual(linkedTasks(row, { ...check, run_id: null }, candidates), []);
});
