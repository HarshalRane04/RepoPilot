import { request } from "node:http";
import { uuid } from "./config.mjs";

const problems = new Map([
  [400, "Check that the connector and local service are on the same version."],
  [401, "A local session is required. Do not pass account credentials to the connector."],
  [403, "Access refused. Use a local owner session and select only paths in this plan."],
  [404, "This task, plan or snapshot is unavailable on the selected installation."],
  [409, "This plan changed or is no longer eligible. Ask the developer to review the current task."],
  [413, "The proposal is too large."],
  [422, "Check the paths, new files, content, size and policy in RepoPilot."],
  [429, "Too many operations. Wait before trying again."],
]);

export class Unavailable extends Error {}

// Only fixed paths under this startup task are reachable. No redirects, proxy,
// cookies, inherited credentials or raw error bodies cross the stdio boundary.
export function callLocal(settings, operation, data, signal) {
  if (operation === "progress" && !uuid.test(settings.session)) throw new Unavailable("Invalid coding session.");
  const { repair } = settings;
  const [suffix, intent] = {
    open: ["/sessions", "start-coding-session"],
    progress: ["/sessions/" + settings.session, "report-coding-progress"],
    status: [settings.brief ? "?brief=true" : ""],
    checks: ["/checks"],
    verify: ["/failure", repair ? "verify-repair" : "verify-failure"],
    failure: ["/failure", repair ? "read-repair" : "read-failure"],
    file: ["/file", repair ? "read-repair-file" : "read-plan-file"],
    draft: ["/draft", repair ? "propose-repair" : "propose-for-plan"],
  }[operation];
  if (repair && ["file", "draft", "open"].includes(operation)) data = { ...data, repair };
  if (repair && (operation === "failure" || operation === "verify")) data = { ...data, run: repair.run };
  const body = intent ? Buffer.from(JSON.stringify(data)) : null;
  return new Promise((resolve, reject) => {
    const offline = () => reject(new Unavailable("Could not reach RepoPilot on this device. Check the API port and local session."));
    const req = request({
      hostname: "127.0.0.1", port: settings.port, path: "/integrations/tasks/" + settings.task + suffix,
      agent: false, method: body ? "POST" : "GET",
      headers: body ? {
        Accept: "application/json", "Content-Type": "application/json",
        "X-RepoPilot-Intent": intent, "Content-Length": body.length,
      } : { Accept: "application/json" },
      signal: signal ? AbortSignal.any([signal, AbortSignal.timeout(15_000)]) : AbortSignal.timeout(15_000),
    }, response => {
      const code = response.statusCode;
      if (![200, 201].includes(code) || !response.headers["content-type"]?.startsWith("application/json")) {
        reject(new Unavailable(problems.get(code) || "The local API did not return a valid result."));
        response.destroy();
        return;
      }
      let size = 0;
      const chunks = [];
      response.on("data", chunk => {
        size += chunk.length;
        if (size > 800_000) {
          reject(new Unavailable("Too much data. Open this result locally."));
          response.destroy();
          return;
        }
        chunks.push(chunk);
      });
      response.on("error", offline);
      response.on("end", () => {
        try {
          const result = JSON.parse(Buffer.concat(chunks).toString("utf8"));
          if (result.task !== settings.task || (operation === "file" &&
             (result.plan !== settings.read || result.path !== data.path))) throw new Error();
          if (repair && operation === "file" &&
            (result.repair?.run !== repair.run || result.repair?.digest !== repair.digest)) throw new Error();
          if (repair && operation === "failure" && result.run !== repair.run) throw new Error();
          if (operation === "open" && (!uuid.test(result.session) || result.status !== "running" ||
              result.client !== data.client || result.proposing !== data.proposing ||
              (data.plan && data.plan !== result.plan))) throw new Error();
          if (operation === "progress" && result.session !== settings.session) throw new Error();
          resolve(result);
        } catch {
          reject(new Unavailable("This response does not match the selected task."));
        }
      });
    });
    req.on("error", offline);
    req.end(body);
  });
}
