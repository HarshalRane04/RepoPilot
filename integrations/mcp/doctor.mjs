import { execFile } from "node:child_process";
import { promisify } from "node:util";
import { fileURLToPath } from "node:url";
import { Client } from "@modelcontextprotocol/sdk/client/index.js";
import { StdioClientTransport } from "@modelcontextprotocol/sdk/client/stdio.js";
import { config } from "./config.mjs";
import { callLocal } from "./loopback.mjs";

const execute = promisify(execFile);
const programs = {
  codex: ["login", "status"],
  claude: ["auth", "status", "--json"],
};

// Never display the command's stdout, stderr, account details or environment.
export async function loginCheck(client, run = execute) {
  if (!Object.hasOwn(programs, client)) return { ok: true, message: "Editor setup is manual. Sign-in was not checked." };
  const name = client === "claude" ? "Claude Code" : "Codex";
  const signIn = client === "claude" ? "claude auth login" : "codex login";
  const unknown = { ok: false, message: "Cannot confirm " + name + " sign-in. Check your CLI version and login status." };
  try {
    const { stdout } = await run(client, programs[client], { timeout: 10_000, maxBuffer: 65_536, shell: false, windowsHide: true });
    if (client === "claude" && JSON.parse(stdout).loggedIn !== true) return unknown;
    return { ok: true, message: name + " reports configured credentials. Model access is checked only when you run it." };
  } catch (error) {
    if (error.code === "ENOENT") return { ok: false, message: "Install " + name + " and check the " + client + " command on PATH." };
    if (error.code === 1) {
      if (client === "claude") {
        try { if (JSON.parse(error.stdout).loggedIn !== false) return unknown; }
        catch { return unknown; }
      }
      return { ok: false, message: name + " needs a login. Run " + signIn + " in this shell, then check again." };
    }
    return unknown;
  }
}

export async function taskCheck(args, { once = false } = {}) {
  const options = config(args);
  const client = new Client({ name: "repopilot-doctor", version: "1.0.0" });
  const server = fileURLToPath(new URL("./server.mjs", import.meta.url));
  // Negotiate the real transport. Check permissions without fetching the brief,
  // logs, check output or file contents, or calling any proposal tools.
  const scope = args.filter(arg => arg !== "--brief");
  // A one-time session excludes both whole-file tools. Check that exact set
  // without creating a session or emitting a progress event.
  if (once) scope.push("--line-tools-only");
  const transport = new StdioClientTransport({ command: process.execPath, args: [server, ...scope], stderr: "ignore" });
  const timeout = { timeout: 17_000 };
  try {
    await client.connect(transport, timeout);
    const tools = new Set((await client.listTools(undefined, timeout)).tools.map(item => item.name));
    const expected = ["task_status", "check_results",
      ...(options.failure ? ["read_failure"] : []),
      ...(options.read ? (once || options.repair ? ["read_lines"] : ["read_lines", "read_original"]) : []),
      ...(options.propose && options.read ? ["propose_lines"] : []), ...(options.propose && !once && !options.repair ? ["propose_edits"] : [])];
    if (tools.size !== expected.length || expected.some(name => !tools.has(name))) {
      return { ok: false, message: "Unexpected connector tools. Update the RepoPilot checkout and reinstall the connector dependencies." };
    }
    const result = await client.callTool({ name: "task_status", arguments: {} }, undefined, timeout);
    if (result.isError) {
      // The connector maps errors to fixed local messages. Provider bodies never cross this boundary.
      return { ok: false, message: result.content[0]?.text || "Check task access and the API port." };
    }
    const data = result.structuredContent;
    if (data?.task !== options.task || (options.read && !(options.repair ? data.may_read_failed_copy : data.may_read_original))
        || (options.propose && !data.may_propose) || (options.repair && !data.repair_current)
        || (options.failure && !options.repair && data.original_check?.status !== "failed")) {
      return { ok: false, message: "This selection has expired. Open the latest plan in RepoPilot and copy a new command." };
    }
    if (options.failure) {
      const proof = await callLocal(options, "verify", { plan: data.plan, digest: options.failure }).catch(() => null);
      if (!proof || proof.plan !== data.plan || proof.verified !== true) {
        return { ok: false, message: "Could not verify the selected failure. Preview its lines again and copy a new command." };
      }
    }
    const plan = Number.isSafeInteger(data.version) ? " · plan v" + data.version : "";
    return { ok: true, message: "Connected to task " + options.task.slice(0, 8) + plan + " · " + tools.size + " tools · " +
      (options.propose ? "may submit one proposal for review." : "read only.") };
  } catch {
    return { ok: false, message: "Could not start the local MCP server. Check Node.js and reinstall the connector dependencies." };
  } finally {
    await client.close().catch(() => {});
  }
}

export async function diagnose(client, args, options) {
  const checks = await Promise.all([taskCheck(args, options), loginCheck(client)]);
  for (const check of checks) process.stdout.write((check.ok ? "OK  " : "FIX ") + check.message + "\n");
  return checks.every(check => check.ok);
}
