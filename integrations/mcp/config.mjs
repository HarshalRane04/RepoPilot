import { parseArgs } from "node:util";

const uuid = /^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$/i;
const string = { type: "string" };

export const usage = "node server.mjs --task UUID [--port 8000] [--web-port 3001] [--brief] [--failure-for DIGEST] [--read-files-for PLAN_UUID] [--propose-for PLAN_UUID]";

function port(value) {
  if (!/^[1-9]\d{0,4}$/.test(value) || Number(value) > 65535) throw new Error(usage);
  return Number(value);
}

export function config(args) {
  const { values, tokens } = parseArgs({ args, strict: true, allowPositionals: false, tokens: true, options: {
    task: string, port: string, "web-port": string, brief: { type: "boolean" },
    "failure-for": string, "read-files-for": string, "propose-for": string,
  } });
  if (new Set(tokens.map(item => item.name)).size !== tokens.length) throw new Error(usage);
  const { task, brief, "failure-for": failure, "read-files-for": read, "propose-for": propose } = values;
  if (failure !== undefined && !/^[a-f0-9]{64}$/.test(failure)) throw new Error(usage);
  if (!uuid.test(task) || (read !== undefined && !uuid.test(read)) || (propose !== undefined && !uuid.test(propose))
    || (read && propose && read.toLowerCase() !== propose.toLowerCase())) throw new Error(usage);
  return Object.freeze({
    task: task.toLowerCase(), port: port(values.port ?? "8000"), webPort: port(values["web-port"] ?? "3001"),
    failure, read: read?.toLowerCase(), propose: propose?.toLowerCase(), brief: !!brief,
  });
}
