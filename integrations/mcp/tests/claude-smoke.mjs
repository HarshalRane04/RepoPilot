// Optional CLI contract. All model replies are canned. The CLI, MCP exchanges,
// approval gates, offline tests, patch capture and proposal receipts are real.
import assert from "node:assert/strict";
import { execFile } from "node:child_process";
import { randomUUID } from "node:crypto";
import { mkdtemp, rm } from "node:fs/promises";
import { createServer } from "node:http";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { fileURLToPath } from "node:url";
import { promisify } from "node:util";
import { api, port, until } from "./stack.mjs";

const run = promisify(execFile);
const launcher = fileURLToPath(new URL("../start.mjs", import.meta.url));
const localKey = "repopilot-test-" + randomUUID();

// Supply only a single scripted turn. Stop on an unexpected tool, tool error,
// or attempt to replay a message. Never log request data or client settings.
function reply(res, request, action, id) {
  const send = (type, fields = {}) => res.write("event: " + type + "\ndata: " + JSON.stringify({ type, ...fields }) + "\n\n");
  res.writeHead(200, { "Content-Type": "text/event-stream" });
  send("message_start", { message: {
    id: "msg_" + randomUUID(), type: "message", role: "assistant", model: request.model,
    content: [], stop_reason: null, stop_sequence: null, usage: { input_tokens: 100, output_tokens: 1 },
  } });
  send("content_block_start", { index: 0, content_block: action
    ? { type: "tool_use", id, name: action.name, input: {} }
    : { type: "text", text: "" } });
  send("content_block_delta", { index: 0, delta: action
    ? { type: "input_json_delta", partial_json: JSON.stringify(action.input) }
    : { type: "text_delta", text: "Local fixture complete." } });
  send("content_block_stop", { index: 0 });
  send("message_delta", { delta: { stop_reason: action ? "tool_use" : "end_turn", stop_sequence: null }, usage: { output_tokens: 60 } });
  send("message_stop");
  res.end();
}

async function session(task, flags, edit) {
  const calls = [
    ["task_status", {}], ["check_results", {}], ["read_failure", {}],
    ["read_lines", { path: edit.path }], ["propose_lines", { edits: [edit] }],
  ].map(([tool, input]) => ({ name: "mcp__repopilot-" + task.slice(0, 8) + "__" + tool, input }));
  let cursor = 0, previous;
  const gateway = createServer(async (req, res) => {
    try {
      assert.ok(req.method === "POST" && req.url.split("?")[0] === "/v1/messages" && req.headers["x-api-key"] === localKey);
      assert.ok(cursor <= calls.length);
      const chunks = [];
      let size = 0;
      for await (const chunk of req) {
        size += chunk.length;
        assert.ok(size < 2_000_000);
        chunks.push(chunk);
      }
      const request = JSON.parse(Buffer.concat(chunks));
      assert.ok(request.stream);
      assert.deepEqual(request.tools.map(t => t.name).sort(), calls.map(t => t.name).sort());
      if (previous) {
        const result = request.messages.at(-1).content.find(block => block.tool_use_id === previous);
        assert.ok(result?.type === "tool_result" && !result.is_error);
        if (calls[cursor - 1].name.endsWith("__read_lines") && edit.start_line === 3) {
          assert.ok(JSON.stringify(result.content).includes("3|    return []"));
        }
      }
      previous = "toolu_" + randomUUID();
      reply(res, request, calls[cursor++], previous);
    } catch {
      cursor = -1;
      res.writeHead(400).end();
    }
  });
  const home = await mkdtemp(join(tmpdir(), "repopilot-cli-test-"));
  try {
    await new Promise((resolve, reject) => gateway.once("error", reject).listen(0, "127.0.0.1", resolve));
    const env = {
      PATH: process.env.PATH, HOME: home, TMPDIR: home, CLAUDE_CONFIG_DIR: join(home, "config"),
      ANTHROPIC_BASE_URL: "http://127.0.0.1:" + gateway.address().port, ANTHROPIC_API_KEY: localKey,
      CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC: "1", DISABLE_AUTOUPDATER: "1", API_TIMEOUT_MS: "8000",
      HTTP_PROXY: "http://127.0.0.1:1", HTTPS_PROXY: "http://127.0.0.1:1", NO_PROXY: "localhost,127.0.0.1",
    };
    const args = [launcher, "claude", "--port", port, "--task", task, ...flags, "--once", "haiku"];
    const output = await run(process.execPath, args, { cwd: home, env, timeout: 45_000 }).catch(() => null);
    assert.ok(output, "Check the installed Claude Code CLI and local MCP dependencies. Fixture stopped at step " + cursor);
    assert.match(output.stdout, /5 tools/);
    assert.match(output.stderr, /Submitted plan/);
    assert.equal(cursor, calls.length + 1);
  } finally {
    gateway.close();
    await rm(home, { recursive: true, force: true });
  }
}

const fixture = await api("/local/import", "POST", {
  name: "claude-transport", trusted: true, files: [
    { path: "window.py", content: "def tail(rows, count):\n    return rows[-count:]\n" },
    { path: "test_window.py", content: "from window import tail\n\ndef test_zero():\n    assert tail([1], 0) == []\n\ndef test_one():\n    assert tail([1], 1) == [1]\n" },
  ],
}, 201);
const submitted = await api("/prompts", "POST", {
  request_id: randomUUID(), repository_id: fixture.repository_id, title: "Claude Code CLI fixture (scripted responses)",
  auto_plan: true, prompt: "Fix tail for count zero. Only modify window.py. Validate with pytest.",
}, 202);
const task = submitted.issue.id;
const endpoint = "/integrations/tasks/" + task;
const original = "/local/original/" + submitted.plan.plan_id;
await api(original, "POST", { scope_hash: (await api(original)).scope_hash }, 202);
await until(() => api(original), v => v.result?.status === "failed");

for (const repair of [false, true]) {
  const { plan, run } = await api(endpoint);
  const failure = await api(endpoint + "/failure", "POST", { plan, run: repair ? run : undefined }, 200,
    repair ? "preview-repair" : "preview-failure");
  const flags = ["--brief", "--read-files-for", plan, "--propose-for", plan, "--failure-for", failure.digest];
  if (repair) flags.push("--repair-run", run);
  const line = repair ? 3 : 2;
  await session(task, flags, {
    path: "window.py", start_line: line, end_line: line,
    replacement: repair ? "    return rows[-count:] if count else []" : "    # keep this line\n    return []",
  });
  const next = await api(endpoint);
  assert.equal(next.approval, "waiting");
  assert.equal(next.version, repair ? 3 : 2);
  const recent = (await api("/integrations/sessions?task=" + task)).sessions.find(r => r.proposal === next.plan);
  assert.ok(recent?.client === "claude" && recent.status === "proposed");
  assert.deepEqual(recent.calls, { task_status: 1, check_results: 1, read_failure: 1, read_lines: 1, propose_lines: 1 });
  const candidate = "/runs/" + next.run;
  const preview = (await api(candidate + "/review")).patch;
  assert.ok(preview.verified && preview.diff.includes("keep this line"));
  await api(candidate + "/execute", "POST", undefined, 409);
  await api("/plans/" + next.plan + "/approve", "POST", undefined, 202);
  await api(candidate + "/execute", "POST", undefined, 202);
  await until(async () => ({ state: await api(endpoint) }), row => repair ? row.state.status === "local_review" : row.state.can_repair);
  const checked = await api(candidate + "/review");
  assert.ok(checked.patch.verified && checked.patch.patch_hash === preview.patch_hash);
  assert.equal(checked.validation.status, repair ? "passed" : "failed");
  if (repair) assert.equal(checked.scan.status, "passed");
}
console.log("Installed Claude Code CLI passed proposal and repair with scripted responses. No live inference.");
