import assert from "node:assert/strict";
import test from "node:test";
import { checkoutCommand, connectedCommand, clients, launch, oneShotCommand, sessionPrompt, type AgentClient, type AgentScope } from "./handoff.ts";

const task = "b0123cde-aaaa-4123-8333-aaaaaaaaaaaa";
const plan = "c1234def-bbbb-4123-8444-bbbbbbbbbbbb";
const scope: AgentScope = {
  task, plan, repository: "test/$(echo secret)", version: 3, approval: "waiting", base: "abcdef",
  paths: ["src/alert 'me'.ts"], commands: ["npm test"], snapshot: true, can_propose: true,
};
const read = { brief: false, files: false, propose: false };
const write = { brief: true, files: true, propose: true };
const api = "http://127.0.0.1:8000";
const app = "http://localhost:3001";

test("agent launch defaults to one task without contents, settings changes or approval", () => {
  for (const client of Object.keys(clients) as AgentClient[]) {
    const prefix = 'node "$REPOPILOT_HOME/integrations/mcp/start.mjs" ' + client + " --task " + task + " --port 8000 --web-port 3001";
    assert.equal(launch(client, scope, read, api, app), prefix);
    assert.equal(launch(client, scope, write, api, app),
      prefix + " --brief --read-files-for " + plan + " --propose-for " + plan);
    assert.equal(launch(client, { ...scope, plan: null, snapshot: false }, read, api, app), prefix);
  }
});

test("agent launch rejects untrusted inputs, invalid ports and nonlocal addresses", () => {
  for (const endpoint of ["https://localhost", "http://127.0.0.1:0", "http://localhost:99999", "http://localhost/x",
    "http://x@localhost", "example.invalid", "http://localhost.evil.invalid", "http://localhost/?token=a", "http://localhost/#x"]) {
    assert.equal(launch("codex", scope, read, endpoint, app), "");
    assert.equal(launch("codex", scope, read, api, endpoint), "");
  }
  for (const invalid of [{ task: task + " && touch X" }, { plan: plan + " --brief" }, { plan: null },
    { snapshot: false }, { paths: [] }, { can_propose: false }]) {
    assert.equal(launch("claude", { ...scope, ...invalid }, write, api, app), "");
  }
  assert.equal(launch("toString" as AgentClient, scope, read, api, app), "");
  assert.equal(launch("codex | echo" as AgentClient, scope, write, api, app), "");
});

test("sharing a plan's files and submitting edits are independent choices", () => {
  const proposal = launch("cursor", scope, { ...read, propose: true }, api, app);
  assert.ok(proposal.endsWith("--propose-for " + plan));
  assert.doesNotMatch(proposal, /--read-files-for|--brief/);
  const original = launch("vscode", { ...scope, can_propose: false }, { ...read, files: true }, api, app);
  assert.ok(original.endsWith("--read-files-for " + plan));
  assert.doesNotMatch(original, /--propose-for|--brief/);
});

test("checkout return pins the full reviewed patch, defaults to a preview and supports custom loopback ports", () => {
  const hash = "f".repeat(64);
  const command = "python3 scripts/repopilot.py /path/to/repo --receive " + task + " --patch " + hash;
  assert.equal(checkoutCommand(task, hash, "http://localhost:8000"), command);
  assert.equal(checkoutCommand(task, hash, "http://127.0.0.1:8080"), command + " --port 8080");
  assert.equal(checkoutCommand(task, hash, "https://example.org/"), "");
  assert.equal(checkoutCommand(task + " --apply", hash, "http://localhost:8000"), "");
  assert.equal(checkoutCommand(task, hash + " --apply", "http://localhost:8000"), "");
  assert.equal(checkoutCommand(task, hash.slice(0, 10), "http://localhost:8000"), "");
});

test("failure sharing requires a previewed digest and changes the instructions without including task text", () => {
  const snapshot = { ...scope, original_check: { status: "failed", command: "pytest", working_directory: "." } };
  const failure = "b".repeat(64);
  assert.equal(launch("codex", scope, { ...read, failure }, api, app), "");
  assert.equal(launch("codex", snapshot, { ...read, failure: failure + " a" }, api, app), "");
  assert.match(launch("codex", snapshot, { ...read, failure }, api, app), /--failure-for b{64}$/);
  assert.doesNotMatch(launch("codex", snapshot, read, api, app), /failure/);
  assert.doesNotMatch(sessionPrompt(read), /propose_edits|read_original|read_failure/);
  assert.match(sessionPrompt({ ...write, failure }), /read_failure.*read_original.*propose_edits/);
});

test("connected checkout instructions are preview-only, pin the repository and reject non-local servers", () => {
  assert.equal(connectedCommand(task, api, app), "python3 scripts/repopilot.py /path/to/repo --review --against " + task);
  const focused = connectedCommand(task, "http://localhost:8012", "http://127.0.0.1:3012", true, true);
  assert.ok(focused.endsWith("--staged --against " + task + " --changed-tests --port 8012 --web-port 3012"));
  assert.doesNotMatch(focused, /--send|--apply/);
  assert.equal(connectedCommand(task + " --send", api, app), "");
  assert.equal(connectedCommand(task, api, "https://example.com"), "");
  assert.match(sessionPrompt(write), /read_lines.*propose_lines/);
});


test("one-time model commands require a safe explicit ID and a usable scope", () => {
  const command = launch("codex", scope, write, api, app);
  assert.equal(oneShotCommand(command, "codex", write, "mini-1.1"), command + " --once mini-1.1");
  assert.equal(oneShotCommand("", "claude", write, "haiku"), "");
  assert.equal(oneShotCommand(command, "cursor", write, "small"), "");
  assert.equal(oneShotCommand(command, "codex", { ...write, brief: false }, "mini"), "");
  assert.equal(oneShotCommand(command, "codex", { ...write, files: false }, "mini"), "");
  for (const unsafe of ["", "--model", "a --config", "a; echo x", "x$(run)", "file/path", "x".repeat(81)]) {
    assert.equal(oneShotCommand(command, "codex", write, unsafe), "");
  }
});


test("CLI progress keeps uncertain exits and accepted proposals distinct", async () => {
  const { sessionHint, sessionLabel, sessionPoll, sessionTools } = await import("./coding-sessions.ts");
  const live = { session: task, task, plan, version: 1, client: "codex", proposing: true, status: "running",
    started_at: "", updated_at: "", proposal: null, proposal_version: null,
    calls: { task_status: 1, read_lines: 2 }, last_tool: "read_lines" } as const;
  assert.equal(sessionPoll([live]), 2500);
  assert.equal(sessionPoll([]), 15000);
  assert.equal(sessionLabel(live), "Read file lines");
  assert.deepEqual(sessionTools(live), ["Read task", "Read file lines ×2"]);
  for (const status of ["quiet", "failed", "incomplete", "no_proposal"] as const) {
    const ended = { ...live, status };
    assert.ok(sessionHint(ended));
    assert.doesNotMatch(sessionLabel(ended), /Submitted/);
  }
  const saved = { ...live, proposal: task, proposal_version: 2 };
  assert.equal(sessionLabel(saved), "Submitted v2");
  assert.match(sessionHint({ ...saved, status: "failed" }), /was saved/);
});


test("repair commands keep the failed attempt, permitted paths and selected output together", () => {
  const run = "d2345efa-bbbb-4433-8444-bbbbbbbbbbbb";
  const failed = { ...scope, run, approval: "approved", can_propose: false, can_repair: true };
  const repair = { ...write, failure: "a".repeat(64), repair: run };
  for (const client of ["codex", "claude"] as const) {
    const command = launch(client, failed, repair, api, app);
    assert.ok(command.endsWith("--repair-run " + run + " --read-files-for " + plan + " --propose-for " + plan));
    assert.match(sessionPrompt(repair), /failed copy/);
    assert.doesNotMatch(sessionPrompt(repair), /read_original|propose_edits/);
    assert.equal(launch(client, failed, write, api, app), "");
    assert.equal(launch(client, failed, { ...repair, files: false }, api, app), "");
    assert.equal(launch(client, failed, { ...repair, failure: undefined }, api, app), "");
    assert.equal(launch(client, failed, { ...repair, repair: task }, api, app), "");
    assert.equal(launch(client, { ...failed, can_repair: false }, repair, api, app), "");
    assert.equal(launch(client, { ...failed, run: "invalid" }, { ...repair, repair: "invalid" }, api, app), "");
    assert.ok(!launch(client, failed, read, api, app).includes("--repair-run"));
  }
});
