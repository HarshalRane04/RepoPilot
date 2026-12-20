import type {
  EvalReport,
  PullRequestSummary,
  RepositoryResponse,
  RunSummary
} from "../../lib/api.ts";

export type View =
  | "landing"
  | "connect"
  | "setup"
  | "dashboard"
  | "new-task"
  | "repositories"
  | "repository-detail"
  | "issues"
  | "issue-detail"
  | "agent-runs"
  | "run-trace"
  | "pull-requests"
  | "pull-request-detail"
  | "integrations"
  | "security"
  | "security-detail"
  | "evaluations"
  | "audit-logs"
  | "settings"
  | "profile";

export const SETTINGS_TABS = ["GitHub", "Models", "Policies", "Tool Permissions", "Cost Limits", "Display"] as const;
export type SettingsTab = (typeof SETTINGS_TABS)[number];

export type ConsoleRoute = {
  view: View;
  entityId: string | null;
  settingsTab: SettingsTab | null;
};

const TOP_LEVEL_VIEWS = new Set<View>([
  "landing",
  "connect",
  "setup",
  "dashboard",
  "new-task",
  "repositories",
  "issues",
  "agent-runs",
  "pull-requests",
  "integrations",
  "security",
  "evaluations",
  "audit-logs",
  "settings",
  "profile"
]);

const LEGACY_DETAIL_VIEWS = new Set<View>([
  "repository-detail",
  "issue-detail",
  "run-trace",
  "pull-request-detail",
  "security-detail"
]);

export function parseConsoleHash(hash: string): ConsoleRoute {
  const rawPath = hash.replace(/^#/, "").split("?", 1)[0]?.replace(/^\/+|\/+$/g, "") ?? "";
  const segments = rawPath.split("/").filter(Boolean).map(safeDecode);
  const first = segments[0] ?? "dashboard";

  if (first === "settings") {
    return { view: "settings", entityId: null, settingsTab: settingsTabFromSlug(segments[1]) };
  }
  if (first === "repositories" && segments.length > 1) {
    return { view: "repository-detail", entityId: segments[1] || null, settingsTab: null };
  }
  if (first === "issues" && segments.length > 1) {
    return { view: "issue-detail", entityId: segments[1] || null, settingsTab: null };
  }
  if (first === "runs" && segments.length > 1) {
    return {
      view: segments[2] === "trace" ? "run-trace" : "agent-runs",
      entityId: segments[1] || null,
      settingsTab: null
    };
  }
  if (first === "pull-requests" && segments.length > 1) {
    return { view: "pull-request-detail", entityId: segments[1] || null, settingsTab: null };
  }
  if (first === "security" && segments.length > 1) {
    return { view: "security-detail", entityId: segments[1] || null, settingsTab: null };
  }

  if (TOP_LEVEL_VIEWS.has(first as View)) {
    return { view: first as View, entityId: null, settingsTab: null };
  }
  if (LEGACY_DETAIL_VIEWS.has(first as View)) {
    // Keep old bookmarks deterministic: a legacy detail hash is a missing-ID
    // route, never permission to substitute the first entity in a collection.
    return { view: first as View, entityId: null, settingsTab: null };
  }
  return { view: "dashboard", entityId: null, settingsTab: null };
}

export function consoleHash(
  view: View,
  options: { entityId?: string | null; settingsTab?: SettingsTab | null } = {}
): string {
  const entityId = options.entityId ? encodeURIComponent(options.entityId) : null;
  switch (view) {
    case "repository-detail":
      return entityId ? `repositories/${entityId}` : "repository-detail";
    case "issue-detail":
      return entityId ? `issues/${entityId}` : "issue-detail";
    case "agent-runs":
      return entityId ? `runs/${entityId}` : "agent-runs";
    case "run-trace":
      return entityId ? `runs/${entityId}/trace` : "run-trace";
    case "pull-request-detail":
      return entityId ? `pull-requests/${entityId}` : "pull-request-detail";
    case "security-detail":
      return entityId ? `security/${entityId}` : "security-detail";
    case "settings":
      return `settings/${settingsSlug(options.settingsTab ?? "GitHub")}`;
    default:
      return view;
  }
}

export function settingsSlug(tab: SettingsTab): string {
  return tab.toLowerCase().replace(/\s+/g, "-");
}

export function settingsTabFromSlug(slug: string | undefined): SettingsTab | null {
  if (!slug) return null;
  const normalized = slug.toLowerCase();
  return SETTINGS_TABS.find((tab) => settingsSlug(tab) === normalized) ?? null;
}

export function repositoryMatchesId(repository: RepositoryResponse, repositoryId: string | null | undefined): boolean {
  if (!repositoryId) return false;
  return repository.id === repositoryId || (repository.alias_ids ?? []).includes(repositoryId);
}

export function latestRepositoryIndexTimestamp(repositories: RepositoryResponse[]): string | null {
  const timestamps = repositories
    .map((repository) => repository.indexed_at ?? null)
    .filter((value): value is string => Boolean(value))
    .filter((value) => Number.isFinite(new Date(value).getTime()))
    .sort((left, right) => new Date(right).getTime() - new Date(left).getTime());
  return timestamps[0] ?? null;
}

export function boundedSearchQuery(value: string, maxLength = 120): string {
  return value.slice(0, Math.max(0, maxLength));
}

export function isCommandSearchShortcut(event: {
  key: string;
  metaKey?: boolean;
  ctrlKey?: boolean;
  altKey?: boolean;
}): boolean {
  return !event.altKey && (Boolean(event.metaKey) || Boolean(event.ctrlKey)) && event.key.toLowerCase() === "k";
}

export function providerHasConfiguredApiKey(
  configuredProviderIds: readonly string[] | null | undefined,
  providerId: string | null | undefined
): boolean {
  if (!providerId) return false;
  const normalizedProviderId = providerId.trim().toLowerCase();
  return Boolean(
    normalizedProviderId
    && configuredProviderIds?.some((candidate) => candidate.trim().toLowerCase() === normalizedProviderId)
  );
}

export function formatUsd(value: number): string {
  if (!Number.isFinite(value) || value < 0) return "Unavailable";
  return new Intl.NumberFormat("en-US", {
    style: "currency",
    currency: "USD",
    currencyDisplay: "symbol",
    minimumFractionDigits: 2,
    maximumFractionDigits: 8
  }).format(value);
}

export function formatUsdPerToken(value: string | null | undefined): string | null {
  if (value === null || value === undefined || value.trim() === "") return null;
  const numeric = Number(value);
  if (!Number.isFinite(numeric) || numeric < 0) return null;
  return `${formatUsd(numeric)}/token`;
}

function safeDecode(value: string): string {
  try {
    return decodeURIComponent(value);
  } catch {
    return value;
  }
}

export type EvidencePresentation = {
  state: "not_run" | "pending" | "passed" | "failed" | "incomplete" | "unknown";
  label: string;
  tone: "success" | "danger" | "warning" | "neutral";
  passed: boolean;
};

export function validationEvidencePresentation(pr: Pick<PullRequestSummary, "current_patch_hash" | "validation_evidence"> | null | undefined): EvidencePresentation {
  const evidence = pr?.validation_evidence;
  if (!pr || !evidence) return evidencePresentation("unknown", "Unknown");
  if (!pr.current_patch_hash || evidence.patch_hash !== pr.current_patch_hash) {
    return evidencePresentation("incomplete", "Incomplete");
  }
  if (
    evidence.status === "passed"
    && evidence.total > 0
    && evidence.passed === evidence.total
    && evidence.failed === 0
    && evidence.pending === 0
    && evidence.incomplete === 0
  ) {
    return evidencePresentation("passed", "Passed");
  }
  return evidencePresentation(evidence.status === "passed" ? "incomplete" : evidence.status, evidenceLabel(evidence.status === "passed" ? "incomplete" : evidence.status));
}

export function securityEvidencePresentation(pr: (Pick<PullRequestSummary, "current_patch_hash" | "security_scan"> & {
  security_findings: { status: string }[];
}) | null | undefined): EvidencePresentation {
  const scan = pr?.security_scan;
  if (!pr || !scan) return evidencePresentation("unknown", "Unknown");
  if (!pr.current_patch_hash || scan.patch_hash !== pr.current_patch_hash) {
    return evidencePresentation("incomplete", "Incomplete");
  }
  if (scan.finding_count !== pr.security_findings.length) {
    return evidencePresentation("incomplete", "Incomplete");
  }
  const openFindings = pr.security_findings.filter((finding) => finding.status.toLowerCase() === "open");
  if (openFindings.length > 0) {
    return evidencePresentation("failed", `${openFindings.length} open`);
  }
  if (scan.status === "passed" && scan.completed) {
    return evidencePresentation("passed", "Clear");
  }
  return evidencePresentation(scan.status === "passed" ? "incomplete" : scan.status, evidenceLabel(scan.status === "passed" ? "incomplete" : scan.status));
}

export type CIAnalysisConclusion = "success" | "failure" | "cancelled" | "skipped" | "pending" | "unknown";

export function ciAnalysisConclusion(status: string | null | undefined): CIAnalysisConclusion {
  const normalized = (status ?? "").trim().toLowerCase();
  if (["passed", "success", "succeeded"].includes(normalized)) return "success";
  if (["failed", "failure", "error", "timed_out"].includes(normalized)) return "failure";
  if (normalized === "cancelled") return "cancelled";
  if (normalized === "skipped") return "skipped";
  if (["pending", "queued", "running", "in_progress"].includes(normalized)) return "pending";
  return "unknown";
}

export type CompletedRunStatistics = {
  completedCount: number;
  excludedCount: number;
  averageDurationMs: number | null;
  averageRuntimeLabel: string;
  averageCost: number | null;
};

export function completedRunStatistics(runs: RunSummary[]): CompletedRunStatistics {
  const completed = runs.flatMap((run) => {
    if (!run.completed_at) return [];
    const startedAt = new Date(run.started_at).getTime();
    const completedAt = new Date(run.completed_at).getTime();
    if (!Number.isFinite(startedAt) || !Number.isFinite(completedAt) || completedAt < startedAt) return [];
    const known = run.cost_reported === true || (run.cost_reported === undefined && run.total_cost > 0);
    return [{ durationMs: completedAt - startedAt, cost: known && Number.isFinite(run.total_cost) && run.total_cost >= 0 ? run.total_cost : null }];
  });
  const averageDurationMs = completed.length
    ? Math.round(completed.reduce((sum, item) => sum + item.durationMs, 0) / completed.length)
    : null;
  const costs = completed.flatMap((item) => item.cost === null ? [] : [item.cost]);
  return {
    completedCount: completed.length,
    excludedCount: runs.length - completed.length,
    averageDurationMs,
    averageRuntimeLabel: averageDurationMs === null ? "Unavailable" : durationLabel(averageDurationMs),
    averageCost: costs.length ? costs.reduce((sum, value) => sum + value, 0) / costs.length : null
  };
}

export type EvaluationEvidenceModel = {
  historical: {
    available: boolean;
    benchmarkVersion: string | null;
    generatedAt: string | null;
    benchmarkTaskCount: number | null;
    fixtureRepositoryCount: number | null;
  };
  live: CompletedRunStatistics & {
    connectedRepositoryCount: number;
  };
};

export function evaluationEvidenceModel(
  report: EvalReport | null | undefined,
  connectedRepositoryCount: number,
  runs: RunSummary[]
): EvaluationEvidenceModel {
  const metrics = report?.metrics ?? {};
  return {
    historical: {
      available: Boolean(report),
      benchmarkVersion: report?.benchmark_version ?? null,
      generatedAt: report?.created_at ?? null,
      benchmarkTaskCount: nonNegativeMetric(metrics.benchmark_task_count),
      fixtureRepositoryCount: nonNegativeMetric(metrics.fixture_repository_count)
    },
    live: {
      connectedRepositoryCount: Math.max(0, Math.trunc(connectedRepositoryCount)),
      ...completedRunStatistics(runs)
    }
  };
}

function evidencePresentation(state: EvidencePresentation["state"], label: string): EvidencePresentation {
  return {
    state,
    label,
    tone: state === "passed" ? "success" : state === "failed" ? "danger" : state === "unknown" ? "neutral" : "warning",
    passed: state === "passed"
  };
}

function evidenceLabel(state: EvidencePresentation["state"]): string {
  if (state === "not_run") return "Not run";
  if (state === "pending") return "Pending";
  if (state === "failed") return "Failed";
  if (state === "incomplete") return "Incomplete";
  if (state === "passed") return "Passed";
  return "Unknown";
}

function durationLabel(durationMs: number): string {
  const seconds = Math.round(durationMs / 1000);
  const hours = Math.floor(seconds / 3600);
  const minutes = Math.floor((seconds % 3600) / 60);
  const remainder = seconds % 60;
  return hours > 0 ? `${hours}h ${minutes}m ${remainder}s` : `${minutes}m ${remainder}s`;
}

function nonNegativeMetric(value: unknown): number | null {
  return typeof value === "number" && Number.isFinite(value) && value >= 0 ? value : null;
}
