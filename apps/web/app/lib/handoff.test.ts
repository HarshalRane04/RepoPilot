import assert from "node:assert/strict";
import test from "node:test";
import { checkoutCommand, clients, launch, sessionPrompt, type AgentClient, type AgentScope } from "./handoff.ts";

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
