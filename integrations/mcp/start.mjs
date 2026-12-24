#!/usr/bin/env node
import { spawn } from "node:child_process";
import { access, mkdtemp, rm } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { parseLaunch } from "./launcher.mjs";
import { usage } from "./config.mjs";
import { runOnce } from "./once.mjs";

let launch;
try {
  launch = parseLaunch(process.argv.slice(2));
} catch {
  process.stderr.write(usage.replace("server.mjs", "start.mjs codex|claude|cursor|vscode|stdio") + " [--doctor | --once MODEL]\n");
  process.stderr.write("One-shot proposals need --brief, --read-files-for and --propose-for. Choose Codex or Claude Code.\n");
  process.exit(2);
}

try {
  await access(new URL("./node_modules/@modelcontextprotocol/sdk/package.json", import.meta.url));
} catch {
  process.stderr.write("From the RepoPilot checkout, run npm ci --ignore-scripts --prefix integrations/mcp first.\n");
  process.exit(1);
}

function run(spec, cwd) {
  return new Promise(resolve => {
    const child = spawn(spec.command, spec.args, { stdio: "inherit", shell: false, cwd });
    // Forward an explicit termination to the CLI and keep the launcher alive
    // long enough to finish the local record and remove its temporary folder.
    const interrupt = () => child.kill("SIGINT");
    const terminate = () => child.kill("SIGTERM");
    process.once("SIGINT", interrupt);
    process.once("SIGTERM", terminate);
    child.once("close", () => {
      process.off("SIGINT", interrupt);
      process.off("SIGTERM", terminate);
    });
    child.once("error", () => {
      process.stderr.write("Could not start " + spec.command + ". Check that the CLI is installed and on your PATH.\n");
      resolve(1);
    });
    child.once("exit", (code, signal) => resolve(code ?? (signal ? 1 : 0)));
  });
}

const { client, args, doctor, model, spec } = launch;
if (doctor || model) {
  const { diagnose } = await import("./doctor.mjs");
  if (!await diagnose(client, args, { once: !!model })) process.exit(1);
  if (doctor) process.exit(0);
}

if (spec.snippet) {
  process.stdout.write(JSON.stringify(spec.snippet, null, 2) + "\n");
} else if (model) {
  const scratch = await mkdtemp(join(tmpdir(), "repopilot-agent-"));
  try {
    process.exitCode = await runOnce(launch, command => run(command, scratch));
  } finally {
    await rm(scratch, { recursive: true, force: true });
  }
} else {
  process.exitCode = await run(spec);
}
