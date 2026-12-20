import test from "node:test";
import assert from "node:assert/strict";
import { attemptLabel, comparisonLink, matchesAttempts, priorCaptures, superseded, type Attempt } from "./attempts.ts";
import { currentRoute } from "./workspace.ts";

const before: Attempt = {
  id: "12345678-9abc", version: 2, coding_client: "codex", state: "FAILED",
  captured_hash: "a".repeat(64), started_at: "", completed_at: null, plan_id: "plan",
};
const current = { ...before, id: "87654321-12ab", version: 3, captured_hash: "b".repeat(64) };

test("history distinguishes a revised plan or patch from a stopped run", () => {
  const stopped = { ...before, state: "CANCELLED" };
  assert.equal(superseded(stopped), false);
  assert.equal(attemptLabel(stopped), "v2 · Codex · Run stopped · 12345678");
  assert.equal(attemptLabel({ ...before, revised: true }), "v2 · Codex · Run failed · 12345678");
  assert.equal(attemptLabel({ ...stopped, revised: true }), "v2 · Codex · Superseded patch · 12345678");
  const plan: Attempt = { ...stopped, revised: true, captured_hash: null, coding_client: "claude" };
  assert.equal(attemptLabel(plan), "v2 · Claude Code · Superseded plan · 12345678");
});

test("comparisons offer only earlier captured patches in timeline order", () => {
  const original = { ...before, id: "original", version: 1, captured_hash: "c".repeat(64) };
  const history = [current, before, { ...original, id: "draft", captured_hash: null },
    { ...original, id: "corrupt", captured_hash: "c".repeat(63) }, original];
  assert.deepEqual(priorCaptures(history, current.id), [before, original]);
  assert.deepEqual(priorCaptures(history, before.id), [original]);
  assert.deepEqual(priorCaptures(history, original.id), []);
  assert.deepEqual(priorCaptures(history, "unknown"), []);
});

test("a comparison link pins both run IDs and survives a refresh", () => {
  const link = comparisonLink(current.id, before.id);
  assert.equal(link, "#runs/87654321-12ab?tab=changes&since=12345678-9abc");
  const route = currentRoute(link);
  assert.equal(route.taskTab, "changes");
  assert.equal(route.params.get("since"), before.id);
});

test("a cached comparison must match the selected pair and both patch digests", () => {
  const delta = { earlier_run_id: before.id, earlier_hash: before.captured_hash!,
    run_id: current.id, patch_hash: current.captured_hash, diff: "", changed_files: [],
    earlier_validation: "failed", earlier_scan: "skipped", same_checks: true };
  const matches = (value: typeof delta) => matchesAttempts(value, before, current.id, current.captured_hash);
  assert.ok(matches(delta));
  for (const key of ["earlier_run_id", "earlier_hash", "run_id", "patch_hash"]) {
    assert.equal(matches({ ...delta, [key]: "stale" }), false, key);
  }
});
