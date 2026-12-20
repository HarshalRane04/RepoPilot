import assert from "node:assert/strict";
import { createServer } from "node:http";
import test from "node:test";
import { config } from "../config.mjs";
import { launchSpec } from "../launcher.mjs";
import { connect } from "./client.mjs";

const task = "a8765432-3322-4522-a234-6789abce0123";
const plan = "b8777777-3422-4672-b888-359412345678";
const base = ["--task", task];

test("start arguments cannot be used to choose a network host or ambiguous task", () => {
  assert.equal(config(base).port, 8000);
  for (const args of [
    [], ["--task", "not-a-uuid"], [...base, ...base], [...base, "--brief", "--brief"],
    [...base, "--port", "8000/api"], [...base, "--port", "0"], [...base, "--host", "remote.example"],
    [...base, "--read-files-for", plan, "--propose-for", task], [...base, "--web-port", "65536"],
  ]) assert.throws(() => config(args));
});

test("use session overrides and editor snippets, with fixed clients and no shell", () => {
  const name = "repopilot-" + task.slice(0, 8);
  const codex = launchSpec("codex", base);
  assert.equal(codex.command, "codex");
  assert.equal(codex.args[0], "-c");
  assert.ok(codex.args[1].startsWith("mcp_servers." + name + "={"));
  const claude = launchSpec("claude", base);
  assert.equal(claude.command, "claude");
  assert.equal(claude.args[0], "--mcp-config");
  const settings = JSON.parse(claude.args[1]).mcpServers[name];
  assert.equal(settings.command, process.execPath);
  assert.deepEqual(settings.args.slice(1), base);
  assert.deepEqual(launchSpec("vscode", base).snippet.servers[name], { type: "stdio", ...settings });
  assert.deepEqual(launchSpec("cursor", base).snippet.mcpServers[name], settings);
  assert.deepEqual(launchSpec("stdio", base).snippet, settings);
  assert.throws(() => launchSpec("sh", base));
});

async function local(t, handler, flags = []) {
  const requests = [];
  const server = createServer(async (req, res) => {
    const chunks = [];
    for await (const chunk of req) chunks.push(chunk);
    const body = chunks.length ? JSON.parse(Buffer.concat(chunks)) : undefined;
    requests.push({ method: req.method, url: req.url, headers: req.headers, body });
    const { code, data, headers } = handler(req, body);
    res.writeHead(code ?? 200, { "Content-Type": "application/json", ...headers });
    res.end(JSON.stringify(data));
  });
  await new Promise(resolve => server.listen(0, "127.0.0.1", resolve));
  t.after(() => server.close());
  const client = await connect([...base, "--port", String(server.address().port), ...flags]);
  t.after(() => client.close());
  return { ...client, requests };
}

test("read only by default, scope fixed at process startup", async t => {
  const client = await local(t, () => ({ data: { task, title: "excluded", description: "excluded",
    paths: ["cache.py"], pending_commands: ["npm test"], approval: "waiting", can_propose: true, extra: "excluded" } }));
  assert.deepEqual(await client.tools(), ["task_status", "check_results"]);
  const status = (await client.call("task_status")).structuredContent;
  assert.equal(status.task, task);
  assert.equal(status.may_propose, false);
  assert.equal(status.may_read_original, false);
  assert.doesNotMatch(JSON.stringify(status), /excluded/);
  const checks = (await client.call("check_results")).structuredContent;
  assert.deepEqual(checks.pending_commands, ["npm test"]);
  assert.doesNotMatch(JSON.stringify(checks), /excluded/);
  assert.deepEqual(client.requests.map(r => [r.method, r.url]), [
    ["GET", "/integrations/tasks/" + task], ["GET", "/integrations/tasks/" + task + "/checks"],
  ]);
  assert.equal((await client.call("task_status", { task: plan })).isError, true);
  assert.equal(client.requests.length, 2);
  assert.ok(client.requests.every(r => !r.headers.cookie && !r.headers.authorization));
});

test("separate opt-ins gate each tool and cannot override the plan or command", async t => {
  const client = await local(t, (req, body) => ({ data: {
    task, plan, can_propose: true, snapshot: true, title: "Included",
    path: body?.path, content: "original", approval: "waiting",
  } }), ["--brief", "--read-files-for", plan, "--propose-for", plan]);
  assert.deepEqual(await client.tools(), ["task_status", "check_results", "read_original", "propose_edits"]);
  const status = (await client.call("task_status")).structuredContent;
  assert.equal(status.title, "Included");
  assert.ok(status.may_read_original && status.may_propose);
  assert.equal(client.requests[0].url, "/integrations/tasks/" + task + "?brief=true");
  assert.equal((await client.call("read_original", { path: "cache.py" })).structuredContent.content, "original");
  const files = [{ path: "cache.py", content: "after" }];
  assert.equal((await client.call("propose_edits", { files, command: "other" })).isError, true);
  assert.equal((await client.call("propose_edits", { files, plan: task })).isError, true);
  assert.equal((await client.call("propose_edits", { files })).structuredContent.approval, "waiting");
  assert.equal(client.requests.length, 3);
  assert.deepEqual(client.requests[1].body, { path: "cache.py", plan });
  assert.equal(client.requests[1].headers["x-repopilot-intent"], "read-plan-file");
  assert.deepEqual(client.requests[2].body, { plan, files, added_paths: [] });
  assert.equal(client.requests[2].headers["x-repopilot-intent"], "propose-for-plan");
});

test("mismatches, redirects, oversized bodies and provider errors do not cross the boundary", async t => {
  const responses = [
    { data: { task: plan, title: "excluded" } },
    { code: 302, headers: { location: "/other" }, data: {} },
    { code: 409, data: { detail: "excluded" } },
    { data: { task, title: "excluded".repeat(102400) } },
  ];
  const client = await local(t, () => responses.shift(), ["--brief"]);
  for (let n = 0; n < 4; n++) {
    const result = await client.call("task_status");
    assert.equal(result.isError, true);
    assert.doesNotMatch(JSON.stringify(result), /excluded/);
  }
  assert.equal(client.requests.length, 4);
});

test("only the configured set of failure lines can be requested", async t => {
  const digest = "e".repeat(64);
  assert.throws(() => config([...base, "--failure-for", plan]));
  const snapshot = {
    digest, task, plan, command: "python -m pytest", lines: ["E assert 5 == 0"],
    working_directory: "services/rates", stdout: "private", tokens: "private",
    original_check: { status: "failed", command: "python -m pytest", working_directory: "services/rates", stdout: "private" },
  };
  const client = await local(t, () => ({ data: snapshot }), ["--failure-for", digest]);
  assert.deepEqual(await client.tools(), ["task_status", "check_results", "read_failure"]);
  const current = (await client.call("task_status")).structuredContent;
  assert.equal(current.original_check.status, "failed");
  assert.doesNotMatch(JSON.stringify(current), /assert 5|private/);
  assert.equal((await client.call("read_failure", { digest: "a".repeat(64) })).isError, true);
  const data = (await client.call("read_failure")).structuredContent;
  assert.deepEqual(data.lines, snapshot.lines);
  assert.doesNotMatch(JSON.stringify(data), /private|digest/);
  const last = client.requests.at(-1);
  assert.deepEqual(last.body, { digest });
  assert.equal(last.headers["x-repopilot-intent"], "read-failure");
  assert.equal(last.url, "/integrations/tasks/" + task + "/failure");
  snapshot.digest = "0".repeat(64);
  assert.equal((await client.call("read_failure")).isError, true);
  snapshot.digest = digest;
  snapshot.lines = Array(6).fill("too many");
  assert.equal((await client.call("read_failure")).isError, true);
});
