import type { Draft } from "./drafts.ts";

export type Provider = "linear" | "slack" | "github" | "jira" | "gitlab" | "sentry";
export type ReportSource = { url: string; label: string; provider: Provider };
export type InspectedReport = ReportSource & {
  can_read: boolean;
  can_use_installation: boolean;
  saved: boolean;
  related: Array<{ id: string; number: number; title: string; owner: string; name: string; repository_id: string }>;
};
export type Report = { url: string; text: string; title: string; state: string; updated: string; truncated: boolean };
export type Reader = Exclude<Provider, "github">;
export type Connections = { local_owner: boolean } & Record<Reader, boolean>;
export const publicReader = (id: Provider) => id === "github" || id === "jira" || id === "gitlab";
export const examples = {
  linear: "https://linear.app/team/issue/DEV-123",
  slack: "https://team.slack.com/archives/…",
  github: "https://github.com/owner/repo/issues/123",
  jira: "https://team.atlassian.net/browse/DEV-123",
  gitlab: "https://gitlab.com/team/project/-/issues/123",
  sentry: "https://team.sentry.io/issues/123/",
} as const;
export const names = {
  linear: "Linear", slack: "Slack", github: "GitHub", jira: "Jira Cloud", gitlab: "GitLab", sentry: "Sentry",
} as const;

// These are the canonical forms returned by the API. Never render arbitrary
// values from browser draft storage as links.
export function reportSource(url?: string | null): ReportSource | null {
  if (!url || /[\s\\]/.test(url) || url.length > 1024) return null;
  const linear = url.match(/^https:\/\/linear\.app\/[\w-]+\/issue\/([A-Z0-9_]+-\d+)$/);
  if (linear) return { url, provider: "linear", label: linear[1] };
  if (/^https:\/\/[a-z0-9-]+\.slack\.com\/archives\/[CG][A-Z0-9]+\/p\d{16}(?:\?thread_ts=\d{10}\.\d{6}&cid=[CG][A-Z0-9]+)?$/.test(url)) {
    return { url, provider: "slack", label: url.includes("thread_ts=") ? "Slack reply" : "Slack message" };
  }
  const github = url.match(/^https:\/\/github\.com\/([\w-]+\/[\w.-]+)\/issues\/(\d+)$/);
  if (github) return { url, provider: "github", label: `${github[1]}#${github[2]}` };
  const check = url.match(/^https:\/\/github\.com\/([a-z0-9][a-z0-9-]{0,38}\/(?!\.{1,2}\/)[a-z0-9_.-]{1,100})\/pull\/([1-9]\d{0,9})\/checks(?:\?check_run_id=[1-9]\d{0,18})?$/);
  if (check) return { url, provider: "github", label: `${check[1]}#${check[2]} · Checks` };
  const jira = url.match(/^https:\/\/[a-z0-9-]+\.atlassian\.net\/browse\/([A-Z0-9_]+-\d+)$/);
  if (jira) return { url, provider: "jira", label: jira[1] };
  const gitlab = url.match(/^https:\/\/gitlab\.com\/([\w.-]+(?:\/[\w.-]+)+)\/-\/issues\/(\d+)$/);
  if (gitlab) return { url, provider: "gitlab", label: `${gitlab[1]}#${gitlab[2]}` };
  const sentry = url.match(/^https:\/\/(?:[a-z0-9-]+\.)?sentry\.io\/(?:organizations\/[a-z0-9-]+\/)?issues\/(\d+)\/$/);
  return sentry ? { url, provider: "sentry", label: "Sentry " + sentry[1] } : null;
}

export function mergeReport(draft: Draft, url: string, excerpt?: Pick<Report, "title" | "text">) {
  if (!reportSource(url)) throw new Error("Check the original source link.");
  const incoming = excerpt?.text.trim() || "";
  const prompt = incoming ? [draft.prompt.trimEnd(), incoming].filter(Boolean).join("\n\n") : draft.prompt;
  if (prompt.length > 8000) throw new Error("Shorten the excerpt to keep the task within 8,000 characters.");
  const title = draft.title.trim() ? draft.title : excerpt?.title.trim() || "";
  return { title, prompt, referenceUrl: url };
}

// A lone link can be inspected locally. Query parameters are discarded before
// autosave except the timestamp used to identify a Slack reply.
export function reportCandidate(value: string): string {
  const text = value.trim();
  const slack = /^https:\/\/[a-z0-9][a-z0-9-]{0,62}\.slack\.com\/archives\/\S+$/i.test(text);
  if (!slack && !/^https:\/\/(?:linear\.app\/[^/]+\/issue\/|github\.com\/[^/]+\/[^/]+\/issues\/|[\w-]+\.atlassian\.net\/browse\/|gitlab\.com\/\S+\/-\/(?:issues|work_items)\/|(?:[\w-]+\.)?sentry\.io\/(?:organizations\/[\w-]+\/)?issues\/)\S+$/i.test(text)) return "";
  const path = text.split(/[?#]/)[0];
  if (!slack) return path;
  let params: URLSearchParams;
  try {
    params = new URL(text).searchParams;
  } catch {
    return "";
  }
  const selected = new URLSearchParams();
  // Keep malformed identifiers visibly invalid so a reply cannot become a different message.
  for (const [key, pattern] of [["thread_ts", /^[1-9]\d{9}\.\d{6}$/], ["cid", /^[CG][A-Z0-9]{7,23}$/]] as const) {
    for (const field of params.getAll(key)) selected.append(key, pattern.test(field) ? field : "invalid");
  }
  return path + (selected.size ? "?" + selected : "");
}
