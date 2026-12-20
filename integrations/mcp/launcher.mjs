import { fileURLToPath } from "node:url";
import { config } from "./config.mjs";

// CLI configuration is scoped to one foreground process. Editors receive a
// snippet to inspect and merge themselves. Nothing modifies a user profile.
export function launchSpec(client, args) {
  const options = config(args);
  const server = fileURLToPath(new URL("./server.mjs", import.meta.url));
  const name = "repopilot-" + options.task.slice(0, 8);
  const value = { command: process.execPath, args: [server, ...args] };
  const entry = { [name]: value };
  if (client === "codex") {
    const toml = "mcp_servers." + name + "={command=" + JSON.stringify(value.command) + ",args=" + JSON.stringify(value.args) + "}";
    return { command: "codex", args: ["-c", toml] };
  }
  if (client === "claude") {
    return { command: "claude", args: ["--mcp-config", JSON.stringify({ mcpServers: entry })] };
  }
  if (client === "vscode") return { snippet: { servers: { [name]: { type: "stdio", ...value } } } };
  if (client === "cursor") return { snippet: { mcpServers: entry } };
  if (client === "stdio") return { snippet: value };
  throw new Error("Unknown client");
}
