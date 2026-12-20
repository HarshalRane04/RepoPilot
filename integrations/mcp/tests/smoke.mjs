// Only for a disposable loopback installation with local providers. Every
// approval and execution below comes from the test operator, outside MCP.
import assert from "node:assert/strict";
import { randomUUID } from "node:crypto";
import { setTimeout as delay } from "node:timers/promises";
import { connect } from "./client.mjs";

const port = process.argv[2]?.split(":").at(-1);
assert.ok(/^[1-9]\d{0,4}$/.test(port) && Number(port) < 65536, "Give the local API port.");
const base = "http://127.0.0.1:" + port;

async function api(path, method = "GET", body, code = 200, intent, retry = true) {
  const response = await fetch(base + path, {
    method, headers: { "Content-Type": "application/json", ...(intent ? { "X-RepoPilot-Intent": intent } : {}) }, redirect: "error",
    body: JSON.stringify(body), signal: AbortSignal.timeout(18_000),
  });
  // A loopback installation may have just run the workspace smoke suite.
  // Only replay an idempotent check explicitly refused by the rate limiter.
  const wait = Number(response.headers.get("retry-after"));
  if (retry && method === "POST" && response.status === 429 && Number.isInteger(wait) && wait > 0 && wait <= 60
      && (path.endsWith("/compare") || path.startsWith("/local/original/"))) {
    await response.body?.cancel();
    console.log("Comparison quota reached. Retrying once in " + wait + "s.");
    await delay(wait * 1000);
    return api(path, method, body, code, intent, false);
  }
  assert.equal(response.status, code, method + " " + path);
  return response.json();
}

async function until(fetch, done) {
  const deadline = Date.now() + 60_000;
  do {
    const value = await fetch();
    if (done(value)) return value;
    if (["blocked", "interrupted", "cancelled", "rejected"].includes(value?.status))
      assert.fail("Worker stopped. Inspect the local run in RepoPilot.");
    await delay(300);
  } while (Date.now() < deadline);
  assert.fail("Worker did not produce the expected local evidence.");
}

const { user, runtime } = await api("/workspace");
assert.ok(user.mode === "local-dev-header-auth" && user.role === "owner" && runtime.environment === "local"
  && runtime.provider === "mock" && runtime.sandbox === "remote" && !runtime.local_blocker && !runtime.github_writes
  && runtime.queue_enabled, "Use an isolated local stack with mock models and writes disabled.");

const original = "def tail(rows, count):\n    return rows[-count:]\n";
const tests = "from window import tail\n\ndef test_tail():\n    assert tail([1, 2], 1) == [2]\n";
const source = await api("/local/import", "POST", { name: "window-boundary", trusted: true, files: [
  { path: "window.py", content: original }, { path: "test_window.py", content: tests },
]}, 201);
const reference = "https://linear.app/test-group/issue/FIX-" + Math.floor(100000 + Math.random() * 900000);
const request = {
  request_id: randomUUID(), repository_id: source.repository_id, title: "Check an empty window",
  prompt: "In window.py, keep only the newest entries and return no entries when count is zero. Verify in test_window.py. Validate with pytest.",
  auto_plan: true, reference_url: reference + "/drop-title?remove=1",
};
const submission = await api("/prompts", "POST", request, 202);
assert.ok(submission.plan?.plan_id, "A local implementation plan is required.");
const task = submission.issue.id;
const plan = submission.plan.plan_id;
const related = await api("/integrations/link", "POST", { url: reference });
assert.equal(related.related[0].id, task);
assert.equal((await api("/workspace/queue?q=" + reference.split("/").at(-1))).items[0].id, task);
await api("/prompts", "POST", { ...request, reference_url: "https://github.com/demo/project/issues/1" }, 409);

const args = ["--task", task, "--port", port];
const reader = await connect(args);
const agent = await connect([...args, "--read-files-for", plan, "--propose-for", plan, "--brief"]);
try {
  const status = async client => (await client.call("task_status")).structuredContent;
  const results = async () => (await reader.call("check_results")).structuredContent;
  const permitted = await status(agent);
  assert.ok(permitted.may_read_original && permitted.may_propose);
  assert.equal(permitted.description, request.prompt);
  assert.ok(!JSON.stringify(permitted).includes(reference));
  assert.deepEqual(await reader.tools(), ["task_status", "check_results"]);
  assert.equal((await status(reader)).description, undefined);
  assert.equal((await agent.call("read_original", { path: "window.py" })).structuredContent.content, original);
  assert.equal((await agent.call("read_original", { path: "unplanned.py" })).isError, true);
  assert.equal((await agent.call("propose_edits", { files: [{ path: "other.py", content: "pass" }] })).isError, true);
  const files = [
    { path: "window.py", content: "def tail(rows, count):\n    if count == 0:\n        return []\n    return rows[-count:]\n" },
    { path: "test_window.py", content: tests + "\ndef test_zero():\n    assert tail([1, 2], 0) == []\n" },
  ];
  const submit = async () => (await agent.call("propose_edits", { files })).structuredContent;
  const [proposal, retried] = await Promise.all([submit(), submit()]);
  assert.equal(proposal.approval, "waiting");
  assert.equal(proposal.plan, retried.plan);
  assert.equal(proposal.version, 2);
  assert.equal((await agent.call("read_original", { path: "window.py" })).isError, true);
  assert.equal((await agent.call("propose_edits", { files: [files[0]] })).isError, true);
  const next = await status(reader);
  const item = await api("/workspace/tasks/" + task);
  assert.equal(item.history.length, 2);
  assert.equal(item.issue.plan.plan.submitted_via, "mcp");
  assert.equal(item.issue.reference_url, reference);
  const waiting = await results();
  assert.equal(waiting.patch_hash, proposal.patch_hash);
  assert.equal(waiting.origin, "proposed");
  assert.equal(waiting.validation, "not_run");
  assert.equal(next.approval, "waiting");
  const run = "/runs/" + next.run;
  await api(run + "/execute", "POST", undefined, 409);
  const progress = { patch_hash: proposal.patch_hash };
  for (const { path } of files) await api(run + "/review", "PATCH", { ...progress, path, viewed: true });
  await api("/plans/" + next.plan + "/approve", "POST", undefined, 202);
  await api(run + "/execute", "POST", undefined, 202);
  await until(() => status(reader), current => current.status === "local_review");
  const review = await api(run + "/review");
  assert.ok(review.pr.local && !review.pr.url && !review.pr.ci_status && review.patch.verified);
  const checked = await results();
  assert.equal(checked.origin, "captured");
  assert.equal(checked.patch_hash, proposal.patch_hash);
  assert.equal(checked.validation, "passed");
  assert.deepEqual(checked.pending_commands, []);
  assert.equal(checked.security_scan, "passed");
  assert.equal(checked.github_ci, null);
  const compare = run + "/checks/" + review.checks[0].id + "/compare";
  for (const test_paths of [[], ["test_window.py"]]) {
    await api(compare, "POST", { ...progress, test_paths }, 202);
    const key = test_paths.length ? "original_with_changed_tests" : "original";
    const completed = await until(async () => (await results()).checks[0][key],
      item => ["failed", "passed"].includes(item?.status));
    assert.equal(completed.status, test_paths.length ? "failed" : "passed");
  }
  const check = (await results()).checks[0];
  assert.equal(check.original.status, "passed");
  assert.equal(check.original_with_changed_tests.status, "failed");
  assert.equal(check.status, "passed");
  await api(run + "/review", "PATCH", { ...progress, finish: true });
  assert.equal((await status(reader)).status, "reviewed");
  console.log("MCP handoff passed. One scoped revision, operator approval, verified patch, original pass, regression failure, patch pass, local review.");
} finally {
  await Promise.all([reader.close(), agent.close()]);
}

// Only the original fails with the regression test already in this snapshot.
const reproduce = await api("/local/import", "POST", { name: "window-regression", trusted: true, files: [
  { path: "window.py", content: original },
  { path: "test_window.py", content: tests + "\ndef test_zero():\n    assert tail([1, 2], 0) == []\n" },
]}, 201);
const second = await api("/prompts", "POST", {
  ...request, request_id: randomUUID(), repository_id: reproduce.repository_id, reference_url: undefined,
}, 202);
const nextPlan = second.plan.plan_id;
const local = "/local/original/" + nextPlan;
const endpoint = "/integrations/tasks/" + second.issue.id + "/failure";
const check = await api(local);
assert.ok(check.available && !check.result);
await api(local, "POST", { scope_hash: check.scope_hash }, 202);
await until(async () => (await api(local)).result, current => current?.status === "failed");
const excerpt = await api(endpoint, "POST", { plan: nextPlan }, 200, "preview-failure");
assert.match(excerpt.lines.join(" "), /test_zero/);
await api(endpoint, "POST", { digest: "0".repeat(64) }, 409, "read-failure");
const selected = ["--task", second.issue.id, "--port", port];
const basic = await connect(selected);
const scoped = await connect([...selected, "--failure-for", excerpt.digest, "--propose-for", nextPlan]);
try {
  const current = (await basic.call("check_results")).structuredContent;
  assert.equal(current.original_check.status, "failed");
  assert.deepEqual(current.checks, []);
  assert.doesNotMatch(JSON.stringify(current), /test_zero|assert|stdout/);
  assert.deepEqual((await scoped.call("read_failure")).structuredContent.lines, excerpt.lines);
  const proposal = await scoped.call("propose_edits", {
    files: [{ path: "window.py", content: original.replace("rows[-count:]", "rows[-count:] if count else []") }],
  });
  assert.equal(proposal.structuredContent?.approval, "waiting");
  assert.equal((await scoped.call("read_failure")).isError, true);
  assert.equal((await basic.call("check_results")).structuredContent.validation, "not_run");
  console.log("Original failure passed through MCP. Exact lines opted in. Access stopped at revision.");
} finally {
  await Promise.all([basic.close(), scoped.close()]);
}
