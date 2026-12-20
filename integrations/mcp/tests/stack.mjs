// Reject another environment before any fixture creates tasks or runs code.
import assert from "node:assert/strict";
import { setTimeout as delay } from "node:timers/promises";

export const port = process.argv[2]?.split(":").at(-1);
assert.ok(/^[1-9]\d{0,4}$/.test(port) && Number(port) < 65536, "Give the local API port.");
const base = "http://127.0.0.1:" + port;

export async function api(path, method = "GET", body, code = 200, intent, retries = 3) {
  const response = await fetch(base + path, {
    method, headers: { "Content-Type": "application/json", ...(intent ? { "X-RepoPilot-Intent": intent } : {}) }, redirect: "error",
    body: JSON.stringify(body), signal: AbortSignal.timeout(18_000),
  });
  // A loopback installation may have just run the workspace smoke suite.
  // Only replay a request explicitly refused before processing. Allow the
  // preceding workspace burst to expire before issuing more connector calls.
  const wait = Number(response.headers.get("retry-after"));
  if (retries && method === "POST" && response.status === 429 && Number.isInteger(wait) && wait > 0 && wait <= 60
      && (path.endsWith("/compare") || path.startsWith("/local/original/") ||
         (path.endsWith("/draft") && code >= 400) || path === "/local/import")) {
    await response.body?.cancel();
    const seconds = path.endsWith("/draft") || path === "/local/import" ? 61 : wait;
    console.log("Local quota reached. Retrying the refused request in " + seconds + "s.");
    await delay(seconds * 1000);
    return api(path, method, body, code, intent, retries - 1);
  }
  assert.equal(response.status, code, method + " " + path);
  return response.json();
}

export async function until(fetch, done) {
  const deadline = Date.now() + 60_000;
  do {
    const value = await fetch();
    if (done(value)) return value;
    if (["blocked", "interrupted", "cancelled", "rejected"].includes(value?.status))
      assert.fail("Worker stopped. Inspect the local run in RepoPilot.");
    await delay(300);
  } while (Date.now() < deadline);
  assert.fail("Worker did not produce the expected local evidence.");
}

const { user, runtime } = await api("/workspace");
assert.ok(user.mode === "local-dev-header-auth" && user.role === "owner" && runtime.environment === "local"
  && runtime.provider === "mock" && runtime.sandbox === "remote" && !runtime.local_blocker && !runtime.github_writes
  && runtime.queue_enabled, "Use an isolated local stack with mock models and writes disabled.");
