import { config, uuid } from "./config.mjs";
import { launchSpec } from "./launcher.mjs";
import { callLocal, Unavailable } from "./loopback.mjs";

// The session ID stays in the launcher and server. It is not a model argument.
// A fresh waiting plan on the task alone is not a receipt for this process.
export async function runOnce({ client, args, model }, run, { call = callLocal, log = console.error } = {}) {
  const scope = config(args);
  const link = "http://localhost:" + scope.webPort + "/#issues/" + scope.task;
  let session;
  try {
    const started = await call(scope, "open", {
      client, plan: scope.propose || scope.read || null, proposing: !!scope.propose,
    });
    session = started.session;
    if (!uuid.test(session)) throw new Error();
  } catch (error) {
    log(error instanceof Unavailable ? error.message : "Could not record the coding session. Check that RepoPilot is up to date.");
    return 1;
  }
  const settings = { ...scope, session };
  log("Follow this session in RepoPilot · " + link + "?tab=activity");
  const pulse = setInterval(() => {
    call(settings, "progress", { event: "heartbeat" }).catch(() => {});
  }, 15_000);
  pulse.unref();
  let code = 1;
  try {
    code = await run(launchSpec(client, args, model, session));
  } catch {
    log("The coding client stopped unexpectedly.");
  } finally {
    clearInterval(pulse);
  }
  const event = code === 0 ? "finished" : "failed";
  let result;
  try {
    // Finishing is idempotent, even if the server applied a request and the response was lost.
    const finish = () => call(settings, "progress", { event });
    result = await finish().catch(finish);
  } catch {
    log("Could not confirm the session result. Check this task before retrying · " + link);
    return 1;
  }
  if (scope.propose && result.plan === scope.propose && uuid.test(result.proposal) && Number.isSafeInteger(result.proposal_version)) {
    log("Submitted plan v" + result.proposal_version + " for human review · " + link + "?tab=changes");
    return code;
  }
  if (scope.propose) {
    log("No proposal was recorded for this session. Review the task before retrying · " + link + "?tab=plan");
    return 1;
  }
  if (code !== 0 || result.status !== "finished") {
    log("The CLI did not confirm a complete task and check summary. Inspect the client output.");
    return code || 1;
  }
  log("Review in RepoPilot · " + link + "?tab=checks");
  return 0;
}
