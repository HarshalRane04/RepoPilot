export const workspacePath = "/workspace";

export function publicApiBaseUrl() {
  const runtimeUrl = typeof document === "undefined" ? process.env.REPOPILOT_PUBLIC_API_URL : document.body?.dataset.apiBase;
  return (runtimeUrl || process.env.NEXT_PUBLIC_API_URL || "http://localhost:8000").replace(/\/$/, "");
}

export class ApiError extends Error {
  readonly status: number;
  readonly body?: unknown;

  constructor(message: string, status = 0, body?: unknown) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.body = body;
  }
}

// FastAPI validation details may echo a whole input, including a credential. Only
// surface the field path and message, never the submitted value.
export function problem(body: unknown, status: number, retryAfter?: string | null): string {
  if (status === 429 && retryAfter && /^[1-9]\d{0,4}$/.test(retryAfter)) {
    return "Too many requests. Try again in " + retryAfter + (retryAfter === "1" ? " second." : " seconds.");
  }
  const fallback = status === 401 ? "Sign in to continue." : status === 403
    ? "Your role does not allow this action." : status === 429
    ? "Too many requests. Wait a minute, then retry." : status >= 500
    ? "The service could not complete this request. Check its status and try again."
    : `Request failed (${status}).`;
  if (!body || typeof body !== "object") return fallback;
  const detail = "detail" in body ? body.detail : body;
  if (typeof detail === "string") return detail.slice(0, 700);
  if (Array.isArray(detail)) return detail.slice(0, 4).map(entry => {
    const field = Array.isArray(entry?.loc) ? entry.loc.slice(1).join(".") : "";
    return [field, typeof entry?.msg === "string" ? entry.msg : fallback].filter(Boolean).join(" · ");
  }).join(" / ").slice(0, 700) || fallback;
  if (detail && typeof detail === "object") {
    for (const key of ["reason", "message", "error"] as const) {
      const value = (detail as Record<string, unknown>)[key];
      if (typeof value === "string") return value.slice(0, 700);
    }
  }
  return fallback;
}

type RequestOptions = {
  method?: "POST" | "GET" | "PATCH" | "PUT" | "DELETE";
  body?: unknown;
  signal?: AbortSignal;
  timeout?: number;
  base?: string;
  session?: string;
  intent?: "preview-failure" | "preview-repair" | "save-oauth-secrets" | "save-github-app-secrets" | "save-model-provider" | "use-local-planner" | "forget-model-key" | "test-model-completion" | "save-reader" | "remove-reader";
};

export async function request<T>(path: string, options: RequestOptions = {}): Promise<T> {
  const method = options.method ?? "GET";
  const hasBody = options.body !== undefined;
  const deadline = AbortSignal.timeout(options.timeout ?? (method === "GET" ? 20_000 : 120_000));
  let response: Response;
  try {
    response = await fetch((options.base ?? publicApiBaseUrl()) + path, {
      credentials: "include",
      cache: "no-store",
      method,
      headers: {
        Accept: "application/json",
        ...(options.intent ? { "X-RepoPilot-Intent": options.intent } : {}),
        ...(hasBody ? { "Content-Type": "application/json" } : {}),
        ...(options.session ? { cookie: `repopilot_session=${options.session}` } : {}),
      },
      body: hasBody ? JSON.stringify(options.body) : undefined,
      signal: options.signal ? AbortSignal.any([options.signal, deadline]) : deadline,
    });
  } catch (err) {
    if (options.signal?.aborted) throw err;
    throw new ApiError(deadline.aborted
      ? "The request timed out. Refresh to check the result before retrying."
      : "Cannot reach the RepoPilot API. Check the server and your connection.");
  }
  if (response.status === 204) return undefined as T;
  const json = await response.json().catch(() => undefined);
  if (!response.ok) throw new ApiError(problem(json, response.status, response.headers.get("Retry-After")), response.status, json);
  if (json === undefined) throw new ApiError("The server did not return JSON. Check the API address.");
  return json as T;
}

export const post = <T = unknown>(path: string, body?: unknown) =>
  request<T>(path, { method: "POST", body });

export function errorMessage(err: unknown) {
  return err instanceof Error ? err.message : "An unexpected error occurred. Please try again.";
}
