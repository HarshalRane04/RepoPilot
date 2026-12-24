import assert from "node:assert/strict";
import test from "node:test";
import type { IssueResponse, Patch, RepositoryResponse, Review, RunEvent, Task, Timeline } from "../../lib/api.ts";
import { ApiError, problem, request } from "../../lib/http.ts";
import { eventLabel, eventStatus, groupEvents, reportedCost, tokenCounts } from "./activity.ts";
import { clearOpenedPull, copyRequest, deriveTitle, draftKey, draftLink, emptyDraft, loadDraft, saveDraft } from "./drafts.ts";
import { reportCandidate, reportSource, mergeReport } from "./reports.ts";
import { parseProject, readSelection, supportedPath } from "./import.ts";
import { statusUpdate } from "./status-update.ts";
import { checkCount, evidenceFor, filePatches, handoff, oneEdit, proposalMatches, reviewComplete, reviewDrafts } from "./review.ts";
import { currentActivity, distinctRefs, editSource, preferredTask, runTiming, watchRefresh } from "./agents.ts";
import { stageStates, workerTime } from "./stages.ts";
import { can, canPlan, currentRoute, failureReason, latestEvent, linkToTask, hasTaskFilter, repositoryLabel, queuePath, safeGitHubLink, taskNumber } from "./workspace.ts";

function withStorage(run: () => void) {
  const previous = Object.getOwnPropertyDescriptor(globalThis, "sessionStorage");
  const items = new Map<string, string>();
  Object.defineProperty(globalThis, "sessionStorage", { configurable: true, value: {
    setItem: (key: string, value: string) => items.set(key, value),
    getItem: (key: string) => items.get(key) ?? null,
    removeItem: (key: string) => items.delete(key),
  } });
  try { run(); } finally {
    if (previous) Object.defineProperty(globalThis, "sessionStorage", previous);
    else Reflect.deleteProperty(globalThis, "sessionStorage");
  }
}

test("draft links preserve a single repository ID across query and fragment delimiters", () => {
  const id = "feature#12&attach=slack?fix=a + b";
  const route = currentRoute(draftLink(id));
  assert.equal(route.view, "new-task");
  assert.deepEqual([...route.params], [["repo", id]]);
  assert.equal(draftLink("copy"), "#new-task?repo=copy");
});

test("only a Slack host keeps validated reply identifiers when saving a link", () => {
  const path = "https://github.com/sample.slack.com/project/issues/10";
  assert.equal(reportCandidate(path + "?cid=C12345678&thread_ts=1584210000.000001"), path);
  const slack = "https://team.slack.com/archives/C12345678/p1584210000520100";
  assert.equal(reportCandidate(slack.replace("team.slack.com", "xn--.slack.com")), "");
  assert.equal(reportCandidate(slack + "#fragment?cid=C12345678"), slack);
  assert.equal(reportCandidate(slack + "?thread_ts=OTHER&cid=PRIVATE"), slack + "?thread_ts=invalid&cid=invalid");
  assert.equal(reportCandidate(slack + "?thread_ts=1584210000.000001#ignored"), slack + "?thread_ts=1584210000.000001");
});

test("report links survive empty drafts, drop tracking, and cannot create script links", () => withStorage(() => {
  const key = draftKey("p", "repo");
  const ref = "https://linear.app/test-group/issue/FIX-147";
  saveDraft(key, { ...emptyDraft(), referenceUrl: ref });
  assert.equal(loadDraft(key).referenceUrl, ref);
  assert.equal(reportSource(ref)?.label, "FIX-147");
  const parent = "https://sky.slack.com/archives/C12345678/p1584210000520100?thread_ts=1584210000.000001&cid=C12345678";
  saveDraft(key, { ...emptyDraft(), prompt: parent + "&other=secret#part" });
  assert.equal(loadDraft(key).prompt, parent);
  assert.equal(reportSource(parent)?.label, "Slack reply");
  assert.equal(reportCandidate(ref + "?secret=skip"), ref);
  assert.equal(reportCandidate("Describe " + ref), "");
  for (const value of ["javascript:alert(1)", "https://linear.app@bad/sky/issue/T-2", "https://example.com"]) {
    assert.equal(reportSource(value), null);
    saveDraft(key, { ...emptyDraft(), referenceUrl: value });
    assert.equal(loadDraft(key).referenceUrl, undefined);
  }
}));

test("selected report text is additive and never silently replaces an existing draft", () => {
  const draft = { ...emptyDraft(), title: "Keep me", prompt: "Fix one boundary" };
  const ref = "https://github.com/org/app/issues/7";
  const excerpt = { title: "Different title", text: "  Reproduction steps  " };
  assert.deepEqual(mergeReport(draft, ref, excerpt), {
    referenceUrl: ref, title: "Keep me", prompt: "Fix one boundary\n\nReproduction steps",
  });
  assert.equal(mergeReport(draft, ref).prompt, draft.prompt);
  assert.throws(() => mergeReport(draft, ref, { ...excerpt, text: "A".repeat(8000) }), /Shorten/);
  assert.equal(mergeReport(emptyDraft(), ref, excerpt).title, "Different title");
  assert.equal(currentRoute("#integrations").view, "integrations");
});

test("pasted PR links persist without query or fragment and opening one cannot remove a newer draft", () => withStorage(() => {
  const key = draftKey("p", "repo");
  const base = "https://github.com/pallets/flask/pull/6168";
  const draft = { ...emptyDraft(), title: "Follow up", prompt: base + "/files?tracking=skip#diff-abc" };
  saveDraft(key, draft);
  assert.equal(loadDraft(key).prompt, base);
  clearOpenedPull(key, draft.requestId);
  assert.equal(loadDraft(key).prompt, "");
  assert.equal(loadDraft(key).title, draft.title);
  const next = { ...emptyDraft(), prompt: base };
  saveDraft(key, next);
  clearOpenedPull(key, draft.requestId);
  assert.deepEqual(loadDraft(key), next);
}));

function task(overrides: Partial<Task> = {}): Task {
  return {
    id: "t1", number: -1, title: "Honor the retry budget", repository_id: "r1", issue_type: "bug",
    risk_score: 12, created_at: "2026-12-19T12:00:00Z", updated_at: "2026-12-19T12:07:00Z",
    status: "approval", plan_id: "p1", approval_status: "waiting", version: 1, run_id: "attempt1",
    state: "WAIT_FOR_APPROVAL", started_at: null, completed_at: null, total_tokens: null, total_cost: null,
    model_used: null, latest_step: null, latest_step_status: null, dispatch: null, dispatched_at: null,
    pr_id: null, pr_number: null, ci_status: null, local: null, ...overrides,
  };
}

const change = (path: string) => ({ path, additions: 1, deletions: 1, change_type: "modify" });
const diff = (path: string) => `diff --git a/${path} b/${path}\n--- a/${path}\n+++ b/${path}\n@@ -1 +1 @@\n-before\n+after\n`;
function patch(): Patch {
  return { origin: "captured", verified: true, patch_hash: "digest", artifact_id: "artifact", warning: null,
    changed_files: [change("retry.py"), change("test_retry.py")], diff: diff("retry.py") + diff("test_retry.py") };
}
function review(): Review {
  return { run_id: "first", state: "LOCAL_REVIEW", patch: patch(), pending_commands: [],
    progress: { viewed: ["retry.py", "test_retry.py"], notes: {}, completed_at: null },
    scope: ["retry.py", "test_retry.py"], source: null,
    pr: { id: "1", number: 7, status: "local", local: true, ci_status: null, url: null },
    validation: { status: "passed", patch_hash: "digest", passed: 1, total: 1, pending: 0, incomplete: 0, failed: 0 },
    scan: { status: "passed", patch_hash: "digest", completed: true, scanned_files: 2, finding_count: 0, sources: [], completed_at: null },
    checks: [{ id: "ok", status: "passed", current: true, command: "pytest", artifact_id: "log",
      duration_ms: 1, summary: "", backend: "remote", comparison: null }], findings: [],
  };
}

test("typing a task survives navigation with a stable submission ID and is isolated by repository and user", () => withStorage(() => {
  const key = draftKey("p@example.com", "r1");
  const draft = { ...emptyDraft(), prompt: "Check retry behavior.\nDo not retry forever." };
  assert.equal(saveDraft(key, draft), true);
  assert.deepEqual(loadDraft(key), draft);
  assert.equal(loadDraft(draftKey("q@example.com", "r1")).prompt, "");
  assert.equal(loadDraft(draftKey("p@example.com", "r2")).prompt, "");
  assert.equal(deriveTitle(draft.prompt), "Check retry behavior.");
  assert.equal(deriveTitle("x".repeat(180)).length, 95);
  saveDraft(key, emptyDraft());
  assert.notEqual(loadDraft(key).requestId, draft.requestId);
}));

test("stale or empty indexes, low privilege and arbitrary roles cannot enable writes", () => {
  const repo = { index_id: "x", index_status: "ready", indexed_file_count: 1 } as RepositoryResponse;
  assert.equal(canPlan(repo), true);
  assert.equal(canPlan({ ...repo, index_stale: true }), false);
  assert.equal(canPlan({ ...repo, indexed_file_count: 0 }), false);
  for (const role of ["viewer", "triage", "", "root"]) assert.equal(can(role, "write"), false);
  assert.equal(can("write", "admin"), false);
  assert.equal(can("maintainer", "write"), true);
});

test("task, attempt and review links retain their identity and initial view", () => {
  for (const [status, view] of Object.entries({ local_review: "changes", blocked: "checks", needs_edits: "plan", running: "activity" })) {
    const route = currentRoute(linkToTask(task({ status: status as Task["status"] })));
    assert.equal(route.entityId, "t1");
    assert.equal(route.taskTab, view);
  }
  assert.equal(currentRoute("#runs/history/trace").taskTab, "trace");
  assert.equal(currentRoute("#runs/history?tab=activity").entityId, "history");
  assert.equal(currentRoute("#pull-requests/old?tab=checks").entityId, "old");
  assert.equal(currentRoute("#issues/t1?tab=garbage").taskTab, null);
  assert.equal(taskNumber(54), "#54");
  assert.equal(taskNumber(-54), "T-54");
});

test("filter URLs deduplicate repository aliases, clamp offsets, bound and encode queries", () => {
  const path = queuePath("attention", "#21 & x" + "z".repeat(126), { id: "1", alias_ids: ["1", "2"] } as RepositoryResponse, -1);
  const params = new URLSearchParams(path.split("?")[1]);
  assert.deepEqual(params.getAll("repository_id"), ["1", "2"]);
  assert.equal(params.get("q")?.length, 120);
  assert.ok(params.get("q")?.startsWith("#21 & x"));
  assert.equal(params.get("offset"), "0");
});

test("agent diagram relies on the recorded sequence and does not turn an unobserved phase green", () => {
  assert.deepEqual(stageStates(task()), ["complete", "waiting", "unknown", "unknown", "unknown"]);
  const stages = ["IMPLEMENT_PATCH", "RUN_LOCAL_VALIDATION"];
  const active = task({ status: "running", approval_status: "approved", stages });
  assert.deepEqual(stageStates(active), ["complete", "complete", "complete", "active", "unknown"]);
  assert.equal(stageStates({ ...active, status: "cancelled" })[3], "stopped");
  assert.deepEqual(stageStates({ ...active, status: "cancelled", approval_status: "revised",
    stages: [...stages, "VALIDATION_COMPLETE", "RUN_SECURITY_CHECKS", "LOCAL_REVIEW"] }, "2026-12-20T10:00:00Z"),
    ["complete", "complete", "complete", "complete", "superseded"]);
  assert.equal(stageStates({ ...active, status: "blocked" })[3], "failed");
  assert.equal(stageStates({ ...active, status: "local_review" })[3], "observed");
  assert.deepEqual(stageStates({ ...active, status: "local_review", stages: [...stages, "VALIDATION_COMPLETE", "RUN_SECURITY_CHECKS", "LOCAL_REVIEW"] }),
    ["complete", "complete", "complete", "complete", "waiting"]);
});

test("worker elapsed time excludes days waiting for approval and freezes at dispatch completion", () => {
  const active = task({ started_at: "2026-12-15T00:00:00Z", queued_at: "2026-12-19T12:00:00Z", status: "running" });
  const now = Date.parse("2026-12-19T12:00:05Z");
  assert.equal(workerTime(active, now), 5000);
  assert.equal(workerTime({ ...active, status: "local_review", dispatched_at: "2026-12-19T12:00:01Z" }, now), 1000);
  assert.equal(workerTime(task(), now), null);
});

test("recorded transitions and actual outcomes remain distinct in an activity timeline", () => {
  const events: RunEvent[] = [
    { name: "GENERATE_PLAN", status: "succeeded" },
    { name: "RUN_LOCAL_VALIDATION", status: "succeeded", transition: "RUN_LOCAL_VALIDATION" },
    { name: "VALIDATION_STARTED", status: "running" },
    { name: "FAILED", status: "succeeded" },
    { name: "ORCHESTRATE_RUN", status: "failed", reason: "Tests timed out" },
  ].map((event, i) => ({
    id: String(i), created_at: "2026-12-19T12:01:00Z", phase: null, latency_ms: null, duration_ms: null,
    file: null, command: null, outcome: null, name: event.name, status: event.status,
    transition: event.transition ?? null, reason: event.reason ?? null,
  }));
  assert.equal(eventStatus(events[1]), "recorded");
  assert.equal(eventLabel(events[2]), "Check started");
  assert.equal(eventStatus(events[3]), "failed");
  assert.equal(failureReason(events), "Tests timed out");
  assert.deepEqual(groupEvents(events).map(group => group.title), ["Planning", "Checks", "Result"]);
});

test("diff selection checks Git file headers before claiming a file is displayed", () => {
  assert.deepEqual(filePatches(patch()), [diff("retry.py"), diff("test_retry.py")]);
  assert.equal(filePatches({ ...patch(), diff: diff("other.py") }), null);
  assert.equal(filePatches({ ...patch(), diff: diff("other.py") + diff("test_retry.py") })?.[0], null);
  const spaced = 'diff --git "a/my file.py" "b/my file.py"\n@@ -1 +1 @@\n-a\n+b\n';
  assert.deepEqual(filePatches({ ...patch(), changed_files: [change("my file.py")], diff: spaced }), [spaced]);
});

test("a review needs all files, a captured verified patch, complete checks and matching scans", () => {
  const r = review();
  assert.equal(reviewComplete(r), true);
  for (const item of [
    { ...r, patch: null }, { ...r, pending_commands: ["pytest"] },
    { ...r, checks: [] }, { ...r, checks: [{ ...r.checks[0], current: false }] },
    { ...r, checks: [{ ...r.checks[0], status: "failed" }] },
    { ...r, progress: { ...r.progress, viewed: [...r.progress.viewed, "unrelated"] } },
    { ...r, patch: { ...patch(), verified: false } }, { ...r, patch: { ...patch(), origin: "proposed" as const } },
    { ...r, validation: { ...r.validation, failed: 1 } }, { ...r, validation: { ...r.validation, total: 0 } },
    { ...r, validation: { ...r.validation, patch_hash: "old" } }, { ...r, scan: { ...r.scan, patch_hash: "old" } },
    { ...r, scan: { ...r.scan, completed: false } }, { ...r, scan: { ...r.scan, finding_count: 1 } },
    { ...r, progress: { ...r.progress, viewed: ["retry.py"] } },
  ]) assert.equal(reviewComplete(item), false);
  r.findings.push({ id: "first", path: "retry.py", severity: "high", tool: "scan", status: "open", description: "Risk" });
  r.scan.finding_count = 1;
  assert.equal(reviewComplete(r), false);
  assert.equal(evidenceFor(r).scan.label, "1 open");
});

test("unsaved notes follow the file across tabs on exactly one patch, attempt and reviewer", () => withStorage(() => {
  const r = review();
  r.progress.notes["retry.py"] = "Previous";
  const buffer = reviewDrafts("person", r);
  buffer.write("retry.py", "");
  buffer.write("test_retry.py", "Boundary case checked");
  assert.deepEqual(buffer.dirty(buffer.read()), ["retry.py", "test_retry.py"]);
  for (const other of [
    reviewDrafts("person", { ...r, run_id: "new" }),
    reviewDrafts("person", { ...r, patch: { ...patch(), patch_hash: "other" } }),
    reviewDrafts("someone", r),
  ]) assert.equal(other.read().size, 0);
  buffer.write("retry.py", "Previous ");
  buffer.write("test_retry.py", null);
  assert.equal(buffer.read().size, 0);
}));

test("copyable handoff separates local evidence from CI and excludes review notes and untrusted markup", () => {
  const r = review();
  r.progress.notes["retry.py"] = "private-notes";
  const copy = handoff({ title: "[not a link](example)\n## Unexpected", number: -2 } as IssueResponse, r);
  assert.ok(copy.includes("No GitHub PR or remote CI"));
  assert.ok(copy.includes("Patch · digest"));
  assert.ok(!copy.includes("private-notes"));
  assert.ok(!copy.includes("\n## Unexpected"));
  assert.ok(!copy.includes("](example)"));
});

test("browser import ignores disk-provided trust and routing flags and rejects undeclared file creation", () => {
  const project = { name: "demo", files: [{ path: "hello.py", content: "hello" }] };
  const valid = parseProject(JSON.stringify({ ...project, trusted: true, request_id: "bad", url: "example" }));
  assert.deepEqual(valid, project);
  const proposal = { title: "Update greeting", files: [{ path: "hello.py", content: "world" }], command: "pytest" };
  assert.deepEqual(parseProject(JSON.stringify({ ...project, proposal })).proposal, proposal);
  for (const bad of [{ command: "unsupported" }, { files: project.files }, { files: [{ path: "other.py", content: "hello" }] }])
    assert.throws(() => parseProject(JSON.stringify({ ...project, proposal: { ...proposal, ...bad } })));
});

test("a branch export records the selected range, omissions and explicit test additions", () => {
  const project = {
    name: "window", base_sha: "a".repeat(40), files: [{ path: "window.py", content: "old" }],
    proposal: {
      title: "Fix empty window", command: "pytest", head_sha: "b".repeat(40), excluded_changes: 1, omitted_manifests: 2,
      added_paths: ["tests/test_window.py"], files: [
        { path: "tests/test_window.py", content: "assert True" }, { path: "window.py", content: "new" },
      ],
    },
  };
  assert.deepEqual(parseProject(JSON.stringify(project)), project);
  for (const override of [
    { added_paths: [] }, { added_paths: ["tests/test_window.py", "tests/test_window.py"] },
    { added_paths: ["tests/test_window.py", "window.py"] }, { head_sha: "not a revision" },
    { omitted_manifests: 1.5 }, { omitted_manifests: -1 }, { omitted_manifests: 1601 }, { excluded_changes: -1 }, { added_paths: ["window.py/test.py"], files: [{ path: "window.py/test.py", content: "other" }] },
  ]) {
    assert.throws(() => parseProject(JSON.stringify({ ...project, proposal: { ...project.proposal, ...override } })));
  }
});

test("a checkout preserves the exact Git selection and validates every included untracked test", () => {
  const project = { name: "checkout", files: [{ path: "cap.py", content: "before" }], base_sha: "a".repeat(40) };
  const change = { title: "Upper bound", command: "pytest", files: [{ path: "test_cap.py", content: "assert cap(8) == 5" }],
    added_paths: ["test_cap.py"], checkout: "worktree", untracked_paths: ["test_cap.py"], omitted_untracked: 2 };
  const parse = (proposal: object, base_sha: string | null = project.base_sha) =>
    parseProject(JSON.stringify({ ...project, base_sha, proposal })).proposal;
  assert.deepEqual(parse(change), change);
  const staged = { ...change, checkout: "staged", untracked_paths: [], omitted_untracked: 0 };
  assert.equal(parse(staged)?.checkout, "staged");
  assert.throws(() => parse(change, null));
  for (const invalid of [
    { head_sha: "b".repeat(40) }, { checkout: "staged" }, { checkout: null }, { checkout: "work" },
    { untracked_paths: ["cap.py"] }, { untracked_paths: ["test_cap.py", "test_cap.py"] }, { untracked_paths: null },
    { omitted_untracked: -1 }, { omitted_untracked: false }, { omitted_untracked: 0.1 },
  ]) assert.throws(() => parse({ ...change, ...invalid }));
});

test("oversized UTF-8, invalid byte sequences, duplicate names and sensitive sources fail locally", async () => {
  for (const path of [".env", "a/.git/config.json", "node_modules/a.js", "../demo.py", "private-key.json", "a.js/../x.ts", "a.gen.ts"])
    assert.equal(supportedPath(path), false);
  const file = (text: string, path = "main.py") => new File([text], path);
  await assert.rejects(readSelection([file("å".repeat(50001))], false), /100 KB/);
  await assert.rejects(readSelection([file("1"), file("2", "MAIN.PY")], false), /Duplicate/);
  await assert.rejects(readSelection([file("token = 'credential-example'")], false), /credentials/);
  await assert.rejects(readSelection([new File([Uint8Array.of(0xff)], "bad.py")], false), /UTF-8/);
  const selection = await readSelection([file("document"), file("skip", ".env")], false);
  assert.equal(selection.skipped, 1);
});

test("GitHub links reject alternate hosts, credentials, untrusted schemes and malformed values", () => {
  assert.equal(safeGitHubLink("https://github.com/org/repo/pull/22"), "https://github.com/org/repo/pull/22");
  for (const url of ["https://github.com.test/", "https://user@github.com/", "http://github.com", "javascript:alert(1)", ""])
    assert.equal(safeGitHubLink(url), null);
});

test("API validation messages never echo a submitted input or nested secret values", () => {
  const detail = [{ loc: ["body", "api_key"], input: "do-not-print", msg: "Invalid key" }];
  assert.equal(problem({ detail }, 422), "api_key · Invalid key");
  assert.ok(!problem({ detail: { body: { key: "do-not-print" } } }, 500).includes("do-not-print"));
});

test("client sends the selected session, intentional mutation headers and never caches responses", async t => {
  const fetch = t.mock.method(globalThis, "fetch", async () => Response.json({ ok: true }));
  const result = await request("/settings", { method: "PATCH", body: { project: "demo" }, session: "synthetic", intent: "save-model-provider" });
  assert.deepEqual(result, { ok: true });
  const [, options] = fetch.mock.calls[0].arguments as [string, RequestInit];
  assert.equal(options.cache, "no-store");
  assert.equal(options.credentials, "include");
  assert.equal(new Headers(options.headers).get("cookie"), "repopilot_session=synthetic");
  assert.equal(new Headers(options.headers).get("X-RepoPilot-Intent"), "save-model-provider");
});

test("a 503 readiness payload stays inspectable and HTML cannot masquerade as success", async t => {
  const mock = t.mock.method(globalThis, "fetch", async () => Response.json({ checks: { worker: "unavailable" } }, { status: 503 }));
  await assert.rejects(request("/ready"), (e: ApiError) => e.status === 503 && (e.body as { checks: { worker: string } }).checks.worker === "unavailable");
  mock.mock.mockImplementation(async () => new Response("<html></html>"));
  await assert.rejects(request("/workspace"), /did not return JSON/);
});

function step(ms: number, name: string, status = "succeeded", transition?: string) {
  return { id: String(ms), name, created_at: new Date(ms).toISOString(), status, transition } as RunEvent;
}

test("stage time follows worker boundaries even through a retry and ignores provider latency and planning time", () => {
  const events = [
    step(0, "GENERATE_PLAN"), step(1000, "ORCHESTRATE_RUN", "queued"), step(1020, "ORCHESTRATE_RUN", "running"),
    { ...step(1050, "MODEL:implementation_agent"), latency_ms: 2000 },
    step(1100, "RUN_LOCAL_VALIDATION", "succeeded", "RUN_LOCAL_VALIDATION"),
    { ...step(1175, "TOOL_CALL:validation.run_tests"), outcome: "failed" },
    step(1200, "IMPLEMENT_PATCH", "succeeded", "IMPLEMENT_PATCH"),
  ];
  const active = runTiming(events, 1300, true);
  assert.deepEqual(active?.totals, { Queue: 20, Edits: 180, Checks: 100 });
  assert.equal(active?.current, "Edits");
  assert.equal(active?.elapsed, 300);
  assert.deepEqual(currentActivity({ events } as Timeline, "Checks").map(e => e.id), ["1175"]);
  assert.equal(runTiming(events, 1300, false), null);
  assert.equal(runTiming(events.slice(2), 1600, true), null);
  const ended = [...events, step(1350, "ORCHESTRATE_RUN", "failed")];
  assert.deepEqual(runTiming(ended, 9000, false)?.totals, { Queue: 20, Edits: 230, Checks: 100 });
  assert.equal(runTiming(ended, 9100, true)?.current, undefined);
  assert.equal(runTiming([...events, step(1190, "ORCHESTRATE_RUN", "failed")], 1300, true), null);
  assert.equal(runTiming([...events, step(1210, "ORCHESTRATE_RUN", "queued")], 1300, true), null);
});

test("show the recorded failure after a repair attempt and select the action that has evidence", () => {
  const stages = ["GENERATE_TESTS", "RUN_LOCAL_VALIDATION", "IMPLEMENT_PATCH"];
  const blocked = task({ status: "blocked", stages, approval_status: "approved", failure_stage: "checks", blocker: "Failed test" });
  assert.deepEqual(stageStates(blocked), ["complete", "complete", "complete", "failed", "unknown"]);
  const superseded = { ...blocked, approval_status: "revised" };
  assert.equal(stageStates(superseded, "2026-09-15T01:02:00Z")[1], "complete");
  assert.equal(stageStates(superseded, null)[1], "unknown");
  assert.equal(latestEvent(blocked), "Failed test");
  assert.equal(linkToTask(blocked), "#issues/t1?tab=checks");
  const edits = { ...blocked, failure_stage: "edits" as const };
  assert.equal(stageStates(edits)[2], "failed");
  assert.equal(linkToTask(edits), "#issues/t1?tab=activity");
  const running = task({ id: "r2", status: "running", current_command: "python -m pytest" });
  assert.equal(latestEvent(running), "python -m pytest");
  const items = [task({ id: "r1", status: "cancelled" }), blocked, running];
  assert.equal(preferredTask(items), running);
  assert.equal(preferredTask(items, "t1"), blocked);
  assert.equal(preferredTask(items.slice(0, 2), "r2"), blocked);
  assert.equal(queuePath("all", "", undefined, 0, 40, true), "/workspace/queue?view=all&limit=40&offset=0&active_first=true");
});

test("late model records refresh briefly after a cancelled attempt", () => {
  const cancelled = task({ status: "cancelled" });
  const live = { events: [step(21000, "MODEL:implementation_agent", "running")] } as Timeline;
  assert.equal(watchRefresh(cancelled, live, 23000), 3200);
  assert.equal(eventStatus(live.events[0], true), "unconfirmed");
  assert.equal(eventStatus(live.events[0], false), "running");
  assert.equal(watchRefresh(cancelled, live, 180000), 0);
  live.events[0].status = "cancelled";
  assert.equal(watchRefresh(cancelled, live, 24000), 0);
  assert.equal(watchRefresh(task({ status: "running" })), 1800);
  assert.equal(watchRefresh(task({ status: "local_review" })), 0);
});

test("the plan shows a complete short change, and cannot approve unverified or mismatched edits", () => {
  const patch = {
    patch_hash: "p", verified: true,
    diff: "diff --git a/a.py b/a.py\n--- a/a.py\n+++ b/a.py\n@@ -1,2 +1,2 @@\n def cap(n):\n-    return n\n+    return min(5, n)\n",
    changed_files: [{ path: "a.py", additions: 1, deletions: 1, change_type: "modify" }],
  } as Patch;
  const current = { run_id: "r", patch } as Review;
  assert.deepEqual(oneEdit(patch), { path: "a.py", change: ["-    return n", "+    return min(5, n)"] });
  for (const sample of [
    { verified: false }, { diff: "" }, { diff: patch.diff.repeat(2) }, { changed_files: [] },
    { diff: patch.diff + "@@ -5 +5 @@\n-old\n+new\n" }, { diff: patch.diff.replace("+    return", "+".repeat(170)) },
    { diff: patch.diff.replace("+    return", " context\n+    return") },
  ]) assert.equal(oneEdit({ ...patch, ...sample }), null);
  assert.equal(proposalMatches(current, "r", "p"), true);
  assert.equal(proposalMatches(undefined, "r", "p"), false);
  assert.equal(proposalMatches({ ...current, patch: { ...patch, verified: false } }, "r", "p"), false);
  assert.equal(proposalMatches(current, "s", "p"), false);
  assert.equal(proposalMatches(current, "r", "q"), false);
});

test("a short Linear or Slack update carries only matching, present-tense evidence and omits private text", () => {
  const item = { title: "private @here", number: -2, reference_url: "https://linear.app/hidden/issue/FEE-50",
    plan: { plan: { proposal: { revised_from: { omitted_manifests: 1, excluded_changes: 1, omitted_untracked: 2 } } } } } as IssueResponse;
  const r = review();
  r.progress.notes["retry.py"] = "private";
  r.patch!.patch_hash = r.validation.patch_hash = r.scan.patch_hash = "b".repeat(64);
  r.checks.splice(0, 1, { id: "check", status: "passed", current: true, command: "private", artifact_id: "private",
    duration_ms: 1, summary: "private", backend: "remote", comparison: { status: "failed", duration_ms: 1,
      job_id: "job", snapshot_hash: "abc", reason: "private", completed_at: null, artifact_id: null } });
  const update = statusUpdate(item, r);
  assert.match(update, /^FEE-50 · Patch b{12}/);
  assert.match(update, /Revised after import.*Partial review.*1 config file omitted.*1 changed path .*2 untracked files/);
  assert.match(handoff(item, r), /Revised after import/);
  assert.doesNotMatch(handoff(item, r), /@here/);
  assert.match(update, /passed its check.*failed on the original.*Security scan passed.*Local review pending/);
  assert.doesNotMatch(update, /private|retry\.py|@|https|hidden/);
  const stopped = { ...r, pending_commands: ["npm test"],
    validation: { ...r.validation, status: "failed", failed: 1, passed: 0 },
    checks: [{ ...r.checks[0], status: "failed" }],
  } as Review;
  assert.equal(checkCount(r), 1);
  assert.equal(checkCount(stopped), 2);
  assert.match(statusUpdate(item, stopped), /A patch check failed. One planned check has no result/);
  assert.doesNotMatch(statusUpdate(item, stopped), /npm test|private|passed its check/);
  assert.match(handoff(item, stopped), /npm test · no result/);
  item.reference_url = "https://private.slack.com/archives/C1234/p0123456789000000";
  r.validation.patch_hash = r.scan.patch_hash = "different";
  assert.doesNotMatch(statusUpdate(item, r), /private|slack|https|hidden|passed|failed on the original/i);
  r.pr = { ...r.pr!, local: false, ci_status: "passed", github: {
    head: "new", published_head: "old", pr_state: "open", checked_at: "", checks: [], warnings: [],
  } };
  assert.match(statusUpdate(item, r), /CI unconfirmed/);
  const stale = handoff(item, r);
  assert.match(stale, /CI unknown/);
  assert.match(stale, /Validation · incomplete/);
  assert.doesNotMatch(stale, /passed|failed on the original/i);
  r.patch!.verified = false;
  assert.match(statusUpdate(item, r), /No verified patch/);
});

test("an API rate limit says when to retry without repeating internal bucket names", () => {
  assert.equal(problem({ detail: "Rate limit exceeded for compare-check." }, 429, "17"), "Too many requests. Try again in 17 seconds.");
  assert.equal(problem(null, 429, "1"), "Too many requests. Try again in 1 second.");
  assert.equal(problem(null, 429, "-1"), "Too many requests. Wait a minute, then retry.");
});


test("matching task titles show distinct sources, with per-run references for duplicate bases", () => {
  const first = task({ id: "first", run_id: "aa112233", title: "Retry requests", source_ref: "a".repeat(40), edit_origin: "branch" });
  const next = task({ ...first, id: "second", run_id: "bb112233", source_ref: "b".repeat(40), edit_origin: "mcp" });
  assert.equal(editSource(first), "Branch comparison");
  assert.equal(editSource(next), "MCP proposal");
  assert.equal(editSource(task()), "");
  assert.equal(distinctRefs([first, next]).get("second")?.short, "bbbbbbb");
  next.source_ref = first.source_ref;
  assert.equal(distinctRefs([first, next]).get("first")?.short, "aa11223");
  assert.equal(distinctRefs([first, next]).get("second")?.short, "bb11223");
});

test("task filter labels distinguish checkouts, and saved pull requests use independent filters", () => {
  const repos = ["9a1a1e5", "81f53c9"].map(last_indexed_sha => ({
    id: last_indexed_sha, name: "parcels", owner: "local", last_indexed_sha,
  } as RepositoryResponse));
  assert.equal(repositoryLabel(repos[0], repos), "local/parcels · 9a1a1e5");
  assert.equal(repositoryLabel(repos[1], repos, true), "parcels · 81f53c9");
  assert.equal(repositoryLabel(repos[0], repos.slice(0, 1)), "local/parcels");
  const repeated = repos.map(r => ({ ...r, base_sha: "aaaaaaa" }));
  assert.notEqual(repositoryLabel(repeated[0], repeated), repositoryLabel(repeated[1], repeated));
  assert.equal(hasTaskFilter(currentRoute("#pull-requests?list=saved")), false);
  assert.equal(hasTaskFilter(currentRoute("#pull-requests?saved=123&section=changes")), false);
  assert.equal(hasTaskFilter(currentRoute("#pull-requests")), true);
  assert.equal(hasTaskFilter(currentRoute("#agent-runs?saved=123")), true);
});


test("ticket previews strip tracking and accept modern GitLab work item URLs", () => {
  const issue = "https://gitlab.com/org/sub/kit/-/issues/78";
  const item = issue.replace("issues", "work_items");
  assert.equal(reportCandidate(item + "?secret=hide#comment"), item);
  assert.equal(reportSource(issue)?.label, "org/sub/kit#78");
  assert.equal(reportSource("https://sky.sentry.io/issues/222/")?.provider, "sentry");
  assert.equal(reportCandidate("https://sky.atlassian.net/browse/DEV-4?skip=data"), "https://sky.atlassian.net/browse/DEV-4");
  assert.equal(reportCandidate("https://gitlab.com.other.net/org/kit/-/work_items/7"), "");
});


test("working copy exports identify only selected files and preserve ordinary token code", () => {
  const content = 'def bump(version, token="rc"):\n    if token == "":\n        token = str(token)\n    prerelease_token = str(prerelease_token)\n';
  const project = { name: "build", base_sha: "3".repeat(40), files: [{ path: "build.py", content }], worktree_paths: ["build.py"] };
  assert.deepEqual(parseProject(JSON.stringify(project)), project);
  for (const invalid of [{ base_sha: undefined }, { proposal: {} }, { worktree_paths: [] },
    { worktree_paths: ["other.py"] }, { worktree_paths: ["build.py", "build.py"] }]) {
    assert.throws(() => parseProject(JSON.stringify({ ...project, ...invalid })), /Working-copy/);
  }
  for (const suffix of ['token = "build"', 'def f(token="my-key"):', 'def f(password="secret", token="rc"):',
      'if token == "a-secret":', 'token = str(other_token)', 'token = str(token) + "extra"', "glpat-" + "test".repeat(6),
      "sntryu_" + "test".repeat(10), "lin_api_" + "test".repeat(10), "ATATT" + "test".repeat(9)]) {
    const files = [{ path: "build.py", content: content + suffix }];
    assert.throws(() => parseProject(JSON.stringify({ ...project, files })), /credentials/);
  }
});


test("activity distinguishes reported zero from unknown prices and preserves historical counts", () => {
  const live = { mode: "live", cost: 0, tokens: 55 } as Timeline["models"][number];
  assert.equal(reportedCost([]), "no_calls");
  assert.equal(reportedCost([{ ...live, mode: "mock" }]), "no_calls");
  assert.equal(reportedCost([live]), "unknown");
  assert.equal(reportedCost([{ ...live, cost_reported: true }]), "complete");
  assert.equal(reportedCost([{ ...live, cost: 0.22 }]), "complete");
  assert.equal(reportedCost([{ ...live, cost: 0.22 }, live]), "partial");
  assert.equal(tokenCounts(live), "55 tokens");
  assert.equal(tokenCounts({ ...live, input_tokens: 50, output_tokens: 5 }), "50 in · 5 out");
  assert.equal(tokenCounts({ ...live, input_tokens: 0, output_tokens: 0 }), "55 tokens");
});


test("copying a task to a fresh snapshot makes an independent draft and preserves existing work", () => withStorage(() => {
  const key = draftKey("local", "next");
  const request = { title: "Check fractions", body_text: "Fix negative numbers", reference_url: "https://github.com/python-semver/python-semver/issues/531" };
  assert.equal(copyRequest(key, request).ok, true);
  const saved = loadDraft(key);
  assert.deepEqual({ ...saved, requestId: "" }, { title: request.title, prompt: request.body_text, referenceUrl: request.reference_url, requestId: "" });
  assert.equal(copyRequest(key, { ...request, title: "Don't replace me" }).ok, false);
  assert.deepEqual(loadDraft(key), saved);
  const other = draftKey("local", "other");
  assert.equal(copyRequest(other, { ...request, body_text: request.reference_url }).ok, false);
  assert.equal(copyRequest(other, { ...request, reference_url: "https://invalid.example/path" }).ok, true);
  assert.notEqual(loadDraft(other).requestId, saved.requestId);
  assert.equal(loadDraft(other).referenceUrl, undefined);
}));

test("Git helper metadata survives JSON selection only with unchanged matching files", () => {
  const base = {
    name: "example", base_sha: "b".repeat(40), omitted_config_count: 4,
    files: [{ path: "tests/link.py", content: "assert True" }, { path: "src/helper.py", content: "assert True" }],
    git_links: { "tests/link.py": "src/helper.py" },
  };
  assert.deepEqual(parseProject(JSON.stringify(base)), base);
  for (const override of [
    { base_sha: undefined }, { git_links: [] }, { git_links: null },
    { git_links: { "tests/link.py": "tests/link.py" } }, { git_links: { "tests/link.py": "missing.py" } },
    { git_links: { ...base.git_links, "src/helper.py": "tests/link.py" } },
    { worktree_paths: ["tests/link.py"] }, { worktree_paths: ["src/helper.py"] },
    { files: [base.files[0], { ...base.files[1], content: "changed" }] },
    { proposal: { title: "Edit helper", command: "pytest", files: [{ path: "src/helper.py", content: "changed" }] } },
    { omitted_config_count: -1 }, { omitted_config_count: 0.1 },
  ]) assert.throws(() => parseProject(JSON.stringify({ ...base, ...override })));
});

test("recording a finding credits neither patch approval nor automated checks", () => {
  const waiting = task({ status: "investigating", approval_status: "waiting" });
  assert.deepEqual(stageStates(waiting), ["waiting", "unknown", "unknown", "unknown", "unknown"]);
  const done = task({ status: "investigated", approval_status: "investigated", state: "INVESTIGATED" });
  assert.deepEqual(stageStates(done), ["complete", "unknown", "unknown", "unknown", "unknown"]);
});
