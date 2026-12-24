import { fileURLToPath } from "node:url";
import { Client } from "@modelcontextprotocol/sdk/client/index.js";
import { StdioClientTransport } from "@modelcontextprotocol/sdk/client/stdio.js";

export async function connect(args) {
  const client = new Client({ name: "repopilot-test", version: "0.1.0" });
  const server = fileURLToPath(new URL("../server.mjs", import.meta.url));
  await client.connect(new StdioClientTransport({ command: process.execPath, args: [server, ...args] }));
  return {
    close: () => client.close(),
    tools: async () => (await client.listTools()).tools.map(t => t.name),
    call: (name, input = {}) => client.callTool({ name, arguments: input }),
  };
}
