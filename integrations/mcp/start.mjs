#!/usr/bin/env node
import { spawn } from "node:child_process";
import { access } from "node:fs/promises";
import { launchSpec } from "./launcher.mjs";
import { usage } from "./config.mjs";

let spec;
try {
  const [, , client, ...args] = process.argv;
  spec = launchSpec(client, args);
} catch {
  process.stderr.write(usage.replace("server.mjs", "start.mjs codex|claude|cursor|vscode|stdio") + "\n");
  process.exit(2);
}

try {
  await access(new URL("./node_modules/@modelcontextprotocol/sdk/package.json", import.meta.url));
} catch {
  process.stderr.write("From the RepoPilot checkout, run npm ci --ignore-scripts --prefix integrations/mcp first.\n");
  process.exit(1);
}

if (spec.snippet) {
  process.stdout.write(JSON.stringify(spec.snippet, null, 2) + "\n");
} else {
  const child = spawn(spec.command, spec.args, { stdio: "inherit", shell: false });
  child.once("error", () => {
    process.stderr.write("Could not start " + spec.command + ". Check that the CLI is installed and on your PATH.\n");
    process.exitCode = 1;
  });
  child.once("exit", (code, signal) => {
    process.exitCode = code ?? (signal ? 1 : 0);
  });
}
