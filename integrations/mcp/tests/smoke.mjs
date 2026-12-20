// Only for a disposable loopback installation with local providers. Every
// approval and execution below comes from the test operator, outside MCP.
import assert from "node:assert/strict";
import { randomUUID } from "node:crypto";
import { api, port, until } from "./stack.mjs";
import { connect } from "./client.mjs";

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
const probe = { plan: nextPlan, digest: excerpt.digest };
assert.deepEqual(await api(endpoint, "POST", probe, 200, "verify-failure"),
  { task: second.issue.id, plan: nextPlan, verified: true });
await api(endpoint, "POST", { ...probe, digest: "0".repeat(64) }, 409, "verify-failure");
await api(endpoint, "POST", { digest: "0".repeat(64) }, 409, "read-failure");
const selected = ["--task", second.issue.id, "--port", port];
const basic = await connect(selected);
const sessionsPath = "/integrations/tasks/" + second.issue.id + "/sessions";
const start = { client: "codex", plan: nextPlan, proposing: true };
await api(sessionsPath, "POST", start, 400);
await api(sessionsPath, "POST", { ...start, plan }, 409, "start-coding-session");
const receipt = await api(sessionsPath, "POST", start, 201, "start-coding-session");
const other = await api(sessionsPath, "POST", { ...start, client: "claude" }, 201, "start-coding-session");
const progress = sessionsPath + "/" + receipt.session;
await api(progress, "POST", { event: "proposed" }, 422, "report-coding-progress");
await api(progress, "POST", { event: "heartbeat" }, 200, "report-coding-progress");
await api(progress.replace(second.issue.id, task), "POST", { event: "failed" }, 404, "report-coding-progress");
const flags = [...selected, "--brief", "--read-files-for", nextPlan, "--failure-for", excerpt.digest, "--propose-for", nextPlan];
const scoped = await connect([...flags, "--session", receipt.session]);
try {
  const current = (await basic.call("check_results")).structuredContent;
  assert.equal(current.original_check.status, "failed");
  assert.deepEqual(current.checks, []);
  assert.doesNotMatch(JSON.stringify(current), /test_zero|assert|stdout/);
  assert.deepEqual((await scoped.call("read_failure")).structuredContent.lines, excerpt.lines);
  assert.equal((await scoped.call("task_status")).structuredContent.may_propose, true);
  assert.equal((await scoped.call("check_results")).structuredContent.original_check.status, "failed");
  assert.equal((await scoped.call("read_lines", { path: "window.py" })).structuredContent.exists, true);
  const patch = { edits: [{ path: "window.py", start_line: 2, end_line: 2,
    replacement: "    # preserve this edit during repair\n    return []" }] };
  const proposal = await scoped.call("propose_lines", patch);
  assert.equal(proposal.structuredContent?.approval, "waiting");
  const confirmed = await api(progress, "POST", { event: "finished" }, 200, "report-coding-progress");
  assert.deepEqual(confirmed.calls, { task_status: 1, check_results: 1, read_failure: 1, read_lines: 1, propose_lines: 1 });
  assert.equal(confirmed.proposal, proposal.structuredContent.plan);
  assert.equal(confirmed.status, "proposed");
  assert.equal(confirmed.proposal_version, 2);
  assert.equal((await api("/workspace/tasks/" + second.issue.id)).issue.plan.plan.coding_client, "codex");
  await api(progress, "POST", { event: "heartbeat" }, 409, "report-coding-progress");
  // A second client cannot claim the first client's revision even if it sends identical edits.
  await api("/integrations/tasks/" + second.issue.id + "/draft", "POST",
    { plan: nextPlan, session: other.session, ...patch }, 409, "propose-for-plan");
  const lost = await api(sessionsPath + "/" + other.session, "POST", { event: "finished" }, 200, "report-coding-progress");
  assert.equal(lost.status, "no_proposal");
  const activity = await api("/integrations/sessions?task=" + second.issue.id);
  assert.equal(activity.sessions.length, 2);
  assert.doesNotMatch(JSON.stringify(activity), /window\.py|assert|stdout|test_zero|rows|title|description/);
  console.log("Confirmed the actual CLI submission and refused duplicate attribution for a concurrent client.");
  assert.equal((await scoped.call("read_failure")).isError, true);
  assert.equal((await basic.call("check_results")).structuredContent.validation, "not_run");
  console.log("Original failure passed through MCP. Exact lines opted in. Access stopped at revision.");

  // An incomplete first proposal fixes zero but breaks nonempty windows. Run it
  // as the operator. No approval, execute or completion call goes through MCP.
  const taskPath = "/integrations/tasks/" + second.issue.id;
  const proposed = await api(taskPath);
  await api("/plans/" + proposed.plan + "/approve", "POST", undefined, 202);
  await api("/runs/" + proposed.run + "/execute", "POST", undefined, 202);
  const blocked = await until(async () => ({ candidate: await api(taskPath) }), s => s.candidate.can_repair);
  assert.equal(blocked.candidate.can_propose, false);
  assert.equal(blocked.candidate.run_state, "FAILED");
  await api(taskPath + "/draft", "POST", { plan: proposed.plan, ...patch }, 409, "propose-for-plan");
  const failure = await api(endpoint, "POST", { plan: proposed.plan, run: proposed.run }, 200, "preview-repair");
  assert.match(failure.lines.join(" "), /test_tail/);
  assert.equal(failure.patch_hash, proposal.structuredContent.patch_hash);
  const validate = { plan: proposed.plan, run: proposed.run, digest: failure.digest };
  assert.deepEqual(await api(endpoint, "POST", validate, 200, "verify-repair"),
    { task: second.issue.id, plan: proposed.plan, verified: true });
  await api(endpoint, "POST", { ...validate, digest: excerpt.digest }, 409, "verify-repair");
  const correction = { edits: [{ path: "window.py", start_line: 3, end_line: 3,
    replacement: "    return rows[-count:] if count else []" }] };
  const repair = { digest: failure.digest, run: proposed.run };
  await api(taskPath + "/draft", "POST", { ...correction, plan: proposed.plan, repair }, 400, "propose-for-plan");
  for (const stale of [{ ...repair, digest: excerpt.digest }, { ...repair, run: randomUUID() }]) {
    await api(taskPath + "/file", "POST", { plan: proposed.plan, path: "window.py", repair: stale }, 409, "read-repair-file");
    await api(taskPath + "/draft", "POST", { ...correction, plan: proposed.plan, repair: stale }, 409, "propose-repair");
  }
  const fix = await connect([...selected, "--brief", "--read-files-for", proposed.plan,
    "--failure-for", failure.digest, "--repair-run", proposed.run, "--propose-for", proposed.plan]);
  try {
    const allowed = (await fix.call("task_status")).structuredContent;
    assert.ok(allowed.may_read_failed_copy && allowed.may_propose && !allowed.may_read_original);
    assert.deepEqual((await fix.call("read_failure")).structuredContent.lines, failure.lines);
    assert.match((await fix.call("read_lines", { path: "window.py" })).structuredContent.lines, /3\|    return \[\]/);
    const result = (await fix.call("propose_lines", correction)).structuredContent;
    assert.equal(result?.approval, "waiting");
    assert.equal(result.version, 3);
    const corrected = await api(taskPath);
    assert.deepEqual(corrected.commands, proposed.commands);
    assert.deepEqual(corrected.paths, proposed.paths);
    assert.equal(corrected.can_repair, false);
    assert.ok((await fix.call("read_failure")).isError);
    assert.ok((await fix.call("read_lines", { path: "window.py" })).isError);
    assert.ok((await fix.call("propose_lines", correction)).isError);
    const runPath = "/runs/" + corrected.run;
    await api(runPath + "/execute", "POST", undefined, 409);
    const pending = await api(runPath + "/review");
    assert.match(pending.patch.diff, /preserve this edit during repair/);
    assert.equal(pending.patch.patch_hash, result.patch_hash);
    const history = (await api("/workspace/tasks/" + second.issue.id)).history;
    assert.equal(history[1].captured_hash, failure.patch_hash);
    assert.equal(history[1].coding_client, "codex");
    assert.equal(history[1].revised, true);
    const deltaPath = runPath + "/review/changes-since/" + proposed.run +
      "?patch_hash=" + result.patch_hash + "&earlier_hash=" + failure.patch_hash;
    const delta = await api(deltaPath);
    assert.equal(delta.earlier_validation, "failed");
    assert.equal(delta.same_checks, true);
    assert.deepEqual(delta.changed_files, [{ path: "window.py", change_type: "modify", additions: 1, deletions: 1 }]);
    assert.match(delta.diff, /-    return \[\]\n\+    return rows/);
    assert.doesNotMatch(delta.diff, /\+.*preserve this edit|test_zero|stdout/);
    await api(deltaPath.replace(result.patch_hash, "0".repeat(64)), "GET", undefined, 409);
    await api(deltaPath.replace(failure.patch_hash, "0".repeat(64)), "GET", undefined, 409);
    await api(deltaPath.replace(proposed.run, corrected.run), "GET", undefined, 409);
    await api(deltaPath.replace(proposed.run, submission.run.id), "GET", undefined, 409);
    await api("/plans/" + corrected.plan + "/approve", "POST", undefined, 202);
    await api(runPath + "/execute", "POST", undefined, 202);
    await until(() => api(taskPath), value => value.status === "local_review");
    const tested = await api(runPath + "/review");
    assert.ok(tested.patch.verified && tested.patch.patch_hash === result.patch_hash);
    assert.equal(tested.validation.status, "passed");
    assert.equal(tested.scan.status, "passed");
    assert.deepEqual(await api(deltaPath), delta);
    assert.equal((await api("/runs/" + proposed.run + "/review")).state, "FAILED");
    console.log("Repair passed. Exact failed copy, verified excerpt, preserved edits, new operator approval and fresh checks.");
  } finally {
    await fix.close();
  }
} finally {
  await Promise.all([basic.close(), scoped.close()]);
}
