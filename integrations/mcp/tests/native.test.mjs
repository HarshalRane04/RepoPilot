import assert from "node:assert/strict";
import { createServer } from "node:http";
import test from "node:test";
import { config } from "../config.mjs";
import { loginCheck, taskCheck } from "../doctor.mjs";
import { parseLaunch, launchSpec } from "../launcher.mjs";
import { runOnce } from "../once.mjs";
import { connect } from "./client.mjs";

const task = "a8765432-3322-4522-a234-6789abce0123";
const plan = "b8777777-3422-4672-b888-359412345678";
const base = ["--task", task];

test("start arguments cannot be used to choose a network host or ambiguous task", () => {
  assert.equal(config(base).port, 8000);
  for (const args of [
    [...base, "--line-tools-only"], [], ["--task", "not-a-uuid"], [...base, ...base], [...base, "--brief", "--brief"],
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
  return { ...client, requests, args: [...base, "--port", String(server.address().port), ...flags] };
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
  assert.deepEqual(await client.tools(), ["task_status", "check_results", "read_lines", "read_original", "propose_lines", "propose_edits"]);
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

test("line reads stay bounded and line submissions require both permissions", async t => {
  const responds = (_, body) => ({ data: { task, plan, approval: "waiting", exists: true, path: body?.path,
    content: "x\r\ny\r\nz\r\nw\r\n" } });
  const client = await local(t, responds, ["--read-files-for", plan, "--propose-for", plan]);
  const onlyWrite = await local(t, responds, ["--propose-for", plan]);
  const onlyRead = await local(t, responds, ["--read-files-for", plan]);
  assert.deepEqual(await onlyWrite.tools(), ["task_status", "check_results", "propose_edits"]);
  assert.ok(!(await onlyRead.tools()).includes("propose_lines"));
  const line = await client.call("read_lines", { path: "lib.py", find: "z", count: 1 });
  assert.equal(line.structuredContent.lines, "3|z\n");
  assert.equal(line.structuredContent.total_lines, 4);
  const edit = { path: "lib.py", start_line: 3, end_line: 3, replacement: "x" };
  const payload = { edits: [edit] };
  assert.equal((await client.call("propose_lines", { ...payload, command: "pytest" })).isError, true);
  assert.equal((await client.call("propose_lines", { edits: [{ ...edit, end_line: 2 }] })).isError, true);
  assert.equal((await client.call("propose_lines", payload)).structuredContent.approval, "waiting");
  assert.deepEqual(client.requests.at(-1).body, { plan, ...payload, files: [], added_paths: [] });
});


test("one-time sessions only recommend tools that the client can actually call", async t => {
  const file = { task, plan, exists: true, path: "bundle.js", content: "a".repeat(12_100) };
  const client = await local(t, () => ({ data: file }), ["--read-files-for", plan, "--line-tools-only"]);
  assert.deepEqual(await client.tools(), ["task_status", "check_results", "read_lines"]);
  const result = await client.call("read_lines", { path: file.path });
  assert.equal(result.isError, true);
  assert.match(result.content[0].text, /shorter line/);
  assert.doesNotMatch(result.content[0].text, /read_original/);
});

test("diagnostics exercise a real stdio handshake without reading files, prompts or logs", async t => {
  const status = { task, plan, version: 4, snapshot: true, can_propose: true, title: "private", original_check: { status: "failed" } };
  let verified = true;
  const service = await local(t, (_, body) => ({ data: body?.digest ? { task, plan, verified } : status }), [
    "--brief", "--read-files-for", plan, "--propose-for", plan, "--failure-for", "f".repeat(64),
  ]);
  const result = await taskCheck(service.args);
  assert.equal(result.ok, true);
  assert.match(result.message, /plan v4.*7 tools/);
  assert.doesNotMatch(result.message, /private/);
  const path = "/integrations/tasks/" + task;
  const preflight = [["GET", path], ["POST", path + "/failure"]];
  assert.deepEqual(service.requests.map(r => [r.method, r.url]), preflight);
  assert.deepEqual(service.requests[1].body, { plan, digest: "f".repeat(64) });
  assert.equal(service.requests[1].headers["x-repopilot-intent"], "verify-failure");
  const oneTime = await taskCheck(service.args, { once: true });
  assert.ok(oneTime.ok);
  assert.match(oneTime.message, /plan v4.*5 tools/);
  assert.deepEqual(service.requests.slice(2).map(r => [r.method, r.url]), preflight);
  verified = false;
  assert.equal((await taskCheck(service.args, { once: true })).ok, false);
  verified = true;
  status.can_propose = false;
  assert.equal((await taskCheck(service.args)).ok, false);
  assert.equal((await taskCheck([...base, "--port", service.args[3]])).ok, true);
  status.plan = task;
  assert.equal((await taskCheck([...base, "--port", service.args[3], "--read-files-for", plan])).ok, false);
});

test("doctor reports login state without forwarding account details or provider logs", async () => {
  const signedIn = async (name, args, opts) => {
    assert.equal(opts.shell, false);
    assert.deepEqual(args, name === "codex" ? ["login", "status"] : ["auth", "status", "--json"]);
    return { stdout: JSON.stringify({ loggedIn: true, email: "private" }), stderr: "private" };
  };
  for (const name of ["claude", "codex"]) {
    const result = await loginCheck(name, signedIn);
    assert.ok(result.ok);
    assert.doesNotMatch(result.message, /private/);
    for (const code of ["ENOENT", 1, 17]) {
      const failed = await loginCheck(name, async () => { throw { code, stdout: '{"loggedIn":false}', stderr: "private" }; });
      assert.equal(failed.ok, false);
      assert.doesNotMatch(failed.message, /private/);
      if (code === 1) assert.match(failed.message, /login/);
    }
  }
  assert.match((await loginCheck("cursor", () => assert.fail())).message, /manual/);
  assert.equal((await loginCheck("claude", async () => ({ stdout: "invalid" }))).ok, false);
});

test("one-shot clients only expose scoped tools and require a deliberate model choice", () => {
  const both = ["--brief", "--read-files-for", plan, "--propose-for", plan];
  const doctor = parseLaunch(["claude", ...base, "--doctor"]);
  assert.ok(doctor.doctor && !doctor.model);
  assert.doesNotMatch(JSON.stringify(doctor.spec), /doctor/);
  const invocation = (cli, flags = [], model = "small-1.5") => parseLaunch([cli, ...base, ...flags, "--once", model]).spec;
  for (const cli of ["codex", "claude"]) {
    const readOnly = invocation(cli);
    assert.doesNotMatch(readOnly.args.join(" "), /propose_lines|approval_mode|propose_edits|read_lines|read_failure/);
    for (const model of ["--model", "fake;command", "x$(run)", "", "/path", "name\nflag", "x".repeat(81)]) {
      assert.throws(() => invocation(cli, both, model));
    }
    assert.throws(() => invocation(cli, ["--propose-for", plan]));
    assert.throws(() => invocation(cli, ["--brief", "--propose-for", plan]));
    assert.throws(() => parseLaunch([cli, ...base, "--once", "haiku", "--doctor"]));
  }
  assert.throws(() => invocation("cursor"));
  const codex = invocation("codex", both).args;
  assert.equal(codex[codex.indexOf("--sandbox") + 1], "read-only");
  assert.ok(codex.includes("--ignore-user-config") && codex.includes("--ephemeral") && codex.includes("shell_tool"));
  const server = codex.find(a => a.startsWith("mcp_servers."));
  assert.match(server, /enabled_tools=\["task_status","check_results","read_lines","propose_lines"\]/);
  assert.match(server, /tools=\{propose_lines=\{approval_mode="approve"\}/);
  assert.doesNotMatch(server, /propose_edits|read_original/);
  const claude = invocation("claude", both, "haiku").args;
  assert.equal(claude[claude.indexOf("--tools") + 1], "");
  assert.equal(claude[claude.indexOf("--permission-mode") + 1], "dontAsk");
  assert.equal(claude[claude.indexOf("--max-budget-usd") + 1], "0.10");
  assert.ok(claude.includes("--no-session-persistence") && claude.includes("--strict-mcp-config"));
  assert.match(claude[claude.indexOf("--allowedTools") + 1], /__propose_lines/);
  assert.doesNotMatch(claude.join(" "), /bypassPermissions|propose_edits/);
});


test("a tracked client only sends successful tool names and cannot submit a different session", async t => {
  const session = "a8034253-3656-440d-a361-10387b691456";
  const client = await local(t, (req, body) => {
    if (req.url.endsWith("/sessions/" + session)) return { data: { task, session } };
    if (req.url.endsWith("/draft")) return { code: 201, data: { task, plan, approval: "waiting" } };
    return { data: { task, plan, path: body?.path, content: "private test source", exists: true, snapshot: true } };
  }, ["--brief", "--read-files-for", plan, "--propose-for", plan, "--session", session]);
  assert.throws(() => parseLaunch(["codex", ...base, "--session", session]));
  assert.throws(() => launchSpec("codex", base, "small", "../../file"));
  assert.deepEqual(await client.tools(), ["task_status", "check_results", "read_lines", "propose_lines"]);
  for (const name of ["task_status", "check_results", "read_lines"]) {
    const result = await client.call(name, name === "read_lines" ? { path: "module.py" } : {});
    assert.ok(!result.isError);
  }
  const edits = [{ path: "module.py", start_line: 1, end_line: 1, replacement: "updated" }];
  assert.ok((await client.call("propose_lines", { edits, session: plan })).isError);
  assert.equal((await client.call("propose_lines", { edits })).structuredContent.approval, "waiting");
  const events = client.requests.filter(row => row.url.includes("/sessions/"));
  assert.deepEqual(events.map(row => row.body), [{ event: "task_status" }, { event: "check_results" }, { event: "read_lines" }]);
  assert.ok(events.every(row => row.headers["x-repopilot-intent"] === "report-coding-progress"));
  assert.equal(client.requests.at(-1).body.session, session);
});

test("one-shot completion requires a receipt for this task, client and parent plan", async () => {
  const args = [...base, "--brief", "--read-files-for", plan, "--propose-for", plan];
  const session = "a8034253-3656-440d-a361-10387b691456";
  const proposal = "c4519286-3617-440d-a361-10387b696876";
  for (const client of ["codex", "claude"]) {
    const options = { client, args, model: "small" };
    let launched = 0;
    const exec = async spec => {
      assert.ok(spec.args.some(arg => arg.includes(session)));
      launched++;
      return 0;
    };
    const log = () => {};
    assert.equal(await runOnce(options, exec, { call: async () => ({}), log }), 1);
    assert.equal(launched, 0);
    for (const response of [{}, { plan: task, proposal }, { plan, proposal: null }, { plan, proposal }]) {
      const call = async (config, action, body) => {
        if (action === "open") {
          assert.deepEqual(body, { client, plan, proposing: true });
          return { session };
        }
        assert.equal(config.session, session);
        assert.deepEqual(body, { event: "finished" });
        return { plan: task, proposal_version: 2, ...response };
      };
      const code = await runOnce(options, exec, { call, log });
      assert.equal(code, response.plan === plan && response.proposal ? 0 : 1);
    }
    let tries = 0;
    const call = async (_, op) => {
      if (op === "open") return { session };
      if (++tries === 1) throw new Error();
      return { status: "incomplete" };
    };
    assert.equal(await runOnce({ ...options, args: base }, exec, { call, log }), 1);
    assert.equal(tries, 2);
    assert.equal(launched, 5);
  }
});


test("failed-run access pins the exact attempt and excerpt across every repair tool", async t => {
  const run = "cd222222-1111-4777-a444-abcdef987654";
  const digest = "f".repeat(64);
  const repair = { run, digest };
  const flags = ["--read-files-for", plan, "--propose-for", plan, "--failure-for", digest, "--repair-run", run];
  for (const extra of [
    ["--repair-run", run], ["--repair-run", run, "--failure-for", digest, "--propose-for", plan],
    ["--repair-run", "fake", "--failure-for", digest],
  ]) assert.throws(() => config([...base, ...extra]));
  const client = await local(t, () => ({ data: {
    task, plan, run, repair, digest, can_repair: true, snapshot: true, verified: true,
    lines: ["FAILED test_one"], path: "cache.py", content: "v2\n", exists: true, approval: "approved",
  } }), flags);
  assert.deepEqual(await client.tools(), ["task_status", "check_results", "read_failure", "read_lines", "propose_lines"]);
  const scope = (await client.call("task_status")).structuredContent;
  assert.ok(scope.may_propose && scope.repair_current && scope.may_read_failed_copy && !scope.may_read_original);
  assert.equal((await client.call("read_failure")).structuredContent.run, run);
  assert.equal((await client.call("read_lines", { path: "cache.py" })).structuredContent.lines, "1|v2\n");
  const edits = [{ path: "cache.py", start_line: 1, end_line: 1, replacement: "v3" }];
  assert.ok((await client.call("propose_lines", { edits, new_files: [] })).isError);
  await client.call("propose_lines", { edits });
  assert.deepEqual(client.requests.slice(1).map(r => r.headers["x-repopilot-intent"]), ["read-repair", "read-repair-file", "propose-repair"]);
  assert.deepEqual(client.requests[1].body, repair);
  assert.deepEqual(client.requests[2].body, { plan, path: "cache.py", repair });
  assert.deepEqual(client.requests[3].body, { plan, edits, added_paths: [], files: [], repair });
  assert.ok((await taskCheck(client.args)).ok);
  assert.deepEqual(client.requests.at(-1).body, { plan, ...repair });
  assert.equal(client.requests.at(-1).headers["x-repopilot-intent"], "verify-repair");
  const drift = await local(t, () => ({ data: { task, plan, run: task, digest, lines: [], can_repair: true, snapshot: true } }), flags);
  assert.equal((await taskCheck(drift.args)).ok, false);
  assert.equal((await drift.call("read_failure")).isError, true);
});
