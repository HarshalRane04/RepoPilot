export type SessionResponse = {
  username: string;
  role: string;
  mode: string;
  github_user_id?: string | null;
  email?: string | null;
};

export type RepositoryResponse = {
  id: string;
  canonical_id?: string;
  alias_ids?: string[];
  installation_id?: string;
  installation_ids?: string[];
  source_mode?: "github_app" | "oauth_discovery" | "local";
  source_modes?: Array<"github_app" | "oauth_discovery" | "local">;
  acquirable?: boolean;
  owner: string;
  name: string;
  default_branch: string;
  last_indexed_sha: string | null;
  issue_count: number;
  index_id?: string | null;
  index_status?: string | null;
  indexed_at?: string | null;
  content_fingerprint?: string | null;
  chunker_version?: string | null;
  indexed_file_count?: number;
  code_chunk_count?: number;
  test_file_count?: number;
  language?: string | null;
  framework?: string | null;
  embedding_provider?: string | null;
  embedding_model?: string | null;
  embedding_dimensions?: number | null;
  index_stale?: boolean;
  snapshot?: boolean;
  is_sample?: boolean;
  base_sha?: string | null;
  worktree_count?: number;
  git_links?: Record<string, string>;
  omitted_config_count?: number;
  indexed_repository_id?: string | null;
};

export type ActivityItem = {
  source: string;
  action: string;
  status: string;
  created_at: string;
  entity_type: string;
  entity_id: string | null;
  metadata: Record<string, unknown>;
};

export type AuditLogItem = {
  id: string;
  actor_type: "user" | "agent" | "system" | "github";
  actor_id: string | null;
  action: string;
  entity_type: string;
  entity_id: string | null;
  result: string;
  risk_score: number | null;
  created_at: string;
  metadata: Record<string, unknown>;
};

export type AuditLogPage = {
  items: AuditLogItem[];
  total: number;
  limit: number;
  offset: number;
  has_more: boolean;
  is_complete: boolean;
};

export type ActivitySummaryResponse = {
  plans_approved: number;
  pull_request_records: number;
  agent_runs: number;
  reviewed_security_findings: number;
};

export type RunSummary = {
  id: string;
  issue_id: string | null;
  plan_id: string | null;
  state: string;
  model_used: string | null;
  total_tokens: number;
  total_cost: number;
  cost_currency?: "USD";
  cost_reported?: boolean | null;
  started_at: string;
  completed_at: string | null;
  latest_step: string | null;
  latest_step_status: string | null;
  validation_statuses: string[];
};

export type AgentRunDetailResponse = {
  id: string;
  issue_id: string | null;
  plan_id: string | null;
  state: string;
  model_used: string | null;
  total_tokens: number;
  total_cost: number;
  cost_currency?: "USD";
  started_at: string;
  completed_at: string | null;
  steps: Array<{
    id: string;
    step_name: string;
    status: string;
    output_json: Record<string, unknown> | null;
    error: string | null;
    created_at: string;
  }>;
  validation_results: Array<{
    id: string;
    command: string;
    status: string;
    duration_ms: number | null;
    parsed_summary: string | null;
    log_uri?: string | null;
    evidence_hash?: string | null;
    patch_hash?: string | null;
    sandbox_backend?: string | null;
  }>;
};

export type EvalReport = {
  id: string;
  benchmark_version: string;
  metrics: Record<string, unknown>;
  report_uri: string | null;
  created_at: string;
};

export type IntegrationStatus = {
  name: string;
  state: "configured" | "verified" | "unverified" | "placeholder" | "missing" | "disabled";
  mode?: string | null;
  required_for_production: boolean;
  detail: string;
  next_step: string;
};

export type ReadinessResponse = {
  environment: string;
  release_profile: string;
  production_ready: boolean;
  github_writes_enabled: boolean;
  local_record_mode: boolean;
  github_mode: string;
  model_mode: string;
  integrations: IntegrationStatus[];
  blockers: string[];
  warnings: string[];
};

export type InstallationResponse = {
  id: string;
  canonical_id?: string;
  alias_ids?: string[];
  github_installation_id: string;
  github_installation_ids?: string[];
  account_name: string;
  repository_count: number;
  created_at: string;
  source_mode?: "github_app" | "oauth_discovery" | "local";
  source_modes?: Array<"github_app" | "oauth_discovery" | "local">;
};

export type IssueResponse = {
  id: string;
  repository_id: string;
  number: number;
  title: string;
  body_text?: string | null;
  reference_url?: string | null;
  triage?: {
    acceptance_criteria?: string[];
    missing_information?: string[];
    recommended_action?: string;
    suggested_comment?: string;
    evidence?: { reasoning_summary?: string };
  } | null;
  issue_type: string | null;
  complexity: string | null;
  risk_score: number;
  status: string;
  created_at: string;
  repository?: Pick<RepositoryResponse, "id" | "owner" | "name" | "default_branch" | "last_indexed_sha">;
  plan?: {
    id: string;
    approval_status: string;
    version: number;
    approved_at: string | null;
    plan: ImplementationPlanPayload;
  };
  run?: {
    id: string;
    state: string;
    total_tokens: number;
    total_cost: number;
    cost_currency?: "USD";
    started_at: string;
    completed_at: string | null;
  };
};

export type CheckFinding = {
  outcome: "both" | "head" | "unreproduced" | "inconclusive";
  snapshot: string;
  run: string;
  notes: string;
  reviewer: string;
  recorded_at: string;
};

export type ImplementationPlanPayload = {
  check_finding?: CheckFinding;
  submitted_via?: "mcp";
  coding_client?: "codex" | "claude";
  agent_repair?: { run: string; digest: string };
  summary?: string | null;
  files_to_inspect?: string[];
  files_to_modify?: string[];
  tests_to_add?: string[];
  commands_to_run?: string[];
  working_directory?: string;
  intended_changes?: string[];
  validation_strategy?: string[];
  assumptions?: string[];
  context_citations?: string[];
  risk_notes?: string[];
  rollback_plan?: string | null;
  context?: SourceContext;
  source?: SourcePin;
  proposal?: ImportScope & { revised_from?: ImportScope; kind?: "supplied" | "exact" | "connected"; run_id?: string; patch_hash: string; changed_files: ChangedFile[] };
  execution_blocker?: string;
  execution_model?: { provider: string; model: string };
  policy_decision?: PolicyDecision;
  approval_policy_decision?: PolicyDecision;
  requires_human_approval?: boolean;
  plan_hash?: string | null;
  approved_plan_hash?: string | null;
  [key: string]: unknown;
};

export type PromptSubmitPayload = {
  repository_id?: string;
  title: string;
  prompt: string;
  auto_plan: boolean;
  request_id?: string;
};

export type PromptSubmitResponse = {
  plan_error?: string | null;
  status: string;
  issue: {
    id: string;
    number: number;
    title: string;
    status: string;
    risk_score: number;
    issue_type: string | null;
  };
  run: {
    id: string;
    state: string;
  };
  plan: {
    plan_id: string;
    run_id: string;
    plan: ImplementationPlanPayload;
  } | null;
};

export type PullRequestSummary = {
  pr_id: string;
  run_id: string;
  pr_number: number;
  url: string;
  pr_mode: "local_record" | "real_github";
  is_local_record: boolean;
  github_url: string | null;
  status: string;
  ci_status: string | null;
  risk_score: number;
  created_at: string;
  issue: {
    id: string;
    number: number;
    title: string;
    status: string;
  } | null;
  repository: {
    id: string;
    owner: string;
    name: string;
    default_branch: string;
  } | null;
  plan: {
    id: string;
    approval_status: string;
    summary?: unknown;
    rollback_plan?: unknown;
    files_to_modify: string[];
    tests_to_add: string[];
    risk_notes: string[];
  } | null;
  current_patch_hash: string | null;
  changed_files: string[];
  planned_files: string[];
  validation_results: Array<{
    command: string;
    status: string;
    duration_ms: number | null;
    parsed_summary: string | null;
    log_uri?: string | null;
    evidence_hash?: string | null;
    patch_hash?: string | null;
    sandbox_backend?: string | null;
  }>;
  validation_evidence?: {
    status: "not_run" | "pending" | "passed" | "failed" | "incomplete" | "unknown";
    patch_hash: string | null;
    total: number;
    passed: number;
    failed: number;
    pending: number;
    incomplete: number;
    reason?: string | null;
  };
  security_findings: Array<{
    tool: string;
    severity: string;
    file_path: string | null;
    description: string;
    status: string;
    status_reason?: string | null;
    patch_hash?: string | null;
  }>;
  security_scan?: {
    status: "not_run" | "pending" | "passed" | "failed" | "incomplete" | "unknown";
    completed: boolean;
    patch_hash: string | null;
    finding_count: number;
    scanned_files: number | null;
    completed_at: string | null;
    sources: string[];
  };
};

export type SecurityFindingResponse = {
  id: string;
  run_id: string;
  tool: string;
  severity: string;
  file_path: string | null;
  description: string;
  status: string;
  status_reason?: string | null;
  status_actor?: string | null;
  status_changed_at?: string | null;
  run: {
    id: string;
    state: string;
    started_at: string;
    completed_at: string | null;
  } | null;
  issue: {
    id: string;
    number: number;
    title: string;
    status: string;
  } | null;
  repository: {
    id: string;
    owner: string;
    name: string;
  } | null;
  pull_request: {
    id: string;
    number: number;
    url: string;
    pr_mode: "local_record" | "real_github";
    is_local_record: boolean;
    github_url: string | null;
    status: string;
    ci_status: string | null;
  } | null;
};

export type PolicyResponse = {
  max_files_changed_without_approval: number;
  max_commands_without_approval: number;
  high_risk_patterns: string[];
  allowed_commands: string[];
  blocked_command_fragments: string[];
  max_cost_per_run: number;
  max_tokens_per_run: number;
  max_llm_calls_per_run: number;
  cost_currency: "USD";
};

export type GitHubLoginResponse = {
  status: string;
  authorize_url: string | null;
  next_step: string;
};

export type GitHubOAuthConfigField = {
  name: string;
  configured: boolean;
  secret: boolean;
  source: "environment" | "encrypted_store";
};

export type GitHubOAuthConfigStatus = {
  fields: GitHubOAuthConfigField[];
  encrypted: boolean;
  store_exists: boolean;
  key_source: string;
  store_permissions_ok: boolean;
  key_permissions_ok: boolean;
  updated_at: string | null;
};

export type GitHubAppConfigStatus = GitHubOAuthConfigStatus;

export type GitHubAppVerificationResponse = {
  ok: boolean;
  status: string;
  checked_at: string;
  installation_id: string;
  token_received: boolean;
  detail: string;
};

export type ModelCatalogModel = {
  id: string;
  name: string;
  context_window: string;
  capabilities: string[];
  reasoning_levels: string[];
  is_free?: boolean;
  pricing?: Partial<Record<"prompt" | "completion" | "request" | "image" | "web_search", string>>;
  pricing_currency?: "USD";
  pricing_unit?: "token";
};

export type ModelCatalogProvider = {
  id: string;
  name: string;
  description: string;
  api_key_env: string;
  default_base_url: string;
  docs_url: string;
  models: ModelCatalogModel[];
};

export type ModelCatalogResponse = {
  providers: ModelCatalogProvider[];
};

export type ModelProviderConfigStatus = {
  provider: string;
  provider_name: string;
  model: string;
  model_configured: boolean;
  api_key_configured: boolean;
  configured_api_key_providers: string[];
  base_url: string | null;
  reasoning_level: string | null;
  reasoning_levels: string[];
  reasoning_supported: boolean;
  docs_url: string | null;
  verified: boolean;
  verified_at: string | null;
  status: "configured" | "missing" | "unavailable";
  catalog_available: boolean;
  summary: GitHubOAuthConfigStatus;
};

export type ModelProviderVerificationResponse = {
  ok: boolean;
  provider: string;
  model: string;
  detail: string;
  checked_at: string;
  latency_ms: number;
};

export type SourcePin = { commit_sha: string; repository_id: string; content_fingerprint: string };
export type SourceContext = {
  repository_id: string;
  query: string;
  citations: string[];
  chunks: Array<{
    text: string;
    start_line: number;
    end_line: number;
    file_path: string;
    selection_reason?: string;
    freshness?: { stale: boolean; commit_sha: string };
  }>;
};
export type PolicyDecision = {
  decision: string;
  reason: string;
  blocked_patterns?: string[];
  required_approvals?: string[];
};
export type TaskStatus = "approval" | "ready" | "needs_info" | "needs_plan" | "running" | "queued" | "blocked"
  | "needs_edits" | "investigating" | "investigated" | "local_review" | "ready_for_review" | "publish" | "ci" | "reviewed" | "cancelled" | "rejected" | "closed";
export type QueueView = "all" | "attention" | "active" | "review" | "waiting" | "done" | "blocked";
export type Task = {
  id: string;
  reference_url?: string | null;
  number: number;
  title: string;
  repository_id: string;
  issue_type: string | null;
  risk_score: number;
  created_at: string;
  updated_at: string;
  status: TaskStatus;
  plan_id: string | null;
  approval_status: string | null;
  version: number | null;
  run_id: string | null;
  state: string | null;
  started_at: string | null;
  completed_at: string | null;
  total_tokens: number | null;
  total_cost: number | null;
  model_used: string | null;
  latest_step: string | null;
  latest_step_status: string | null;
  source_ref?: string | null;
  edit_origin?: "mcp" | "revision" | "staged" | "worktree" | "branch" | "exact" | "supplied" | null;
  current_command?: string;
  blocker?: string;
  failure_stage?: "edits" | "checks" | "ci";
  dispatch: string | null;
  dispatched_at: string | null;
  queued_at?: string;
  stages?: string[];
  pr_id: string | null;
  pr_number: number | null;
  ci_status: string | null;
  local: boolean | null;
};
export type Queue = {
  items: Task[];
  counts: Record<QueueView, number>;
  limit: number;
  offset: number;
  total: number;
};
export type TaskDetail = {
  task: Task;
  issue: IssueResponse;
  history: Array<{
    id: string;
    captured_hash?: string | null;
    coding_client?: "codex" | "claude" | null;
    revised?: boolean;
    plan_id: string | null;
    version: number | null;
    state: string;
    started_at: string;
    completed_at: string | null;
  }>;
};
export type RunEvent = {
  id: string;
  name: string;
  status: string;
  created_at: string;
  latency_ms: number | null;
  duration_ms: string | null;
  reason: string | null;
  phase: string | null;
  transition: string | null;
  file: string | null;
  command: string | null;
  outcome: string | null;
};
export type RunScope = {
  kind: "recorded" | "proposed" | "planned";
  paths: string[];
  count: number;
  additions?: number;
  deletions?: number;
  directory: string | null;
  commands: string[];
  command_count: number;
  command_source?: "plan" | "result";
};
export type Timeline = {
  scope?: RunScope | null;
  id: string;
  issue_id: string | null;
  plan_id: string | null;
  state: string;
  started_at: string;
  completed_at: string | null;
  model: string | null;
  total_tokens: number;
  total_cost: number;
  events: RunEvent[];
  truncated: boolean;
  models: Array<{
    id: string;
    agent_name: string;
    mode: string;
    provider: string;
    model: string;
    created_at: string;
    cost: number;
    cost_reported?: boolean | null;
    input_tokens?: number | null;
    output_tokens?: number | null;
    tokens: number;
    latency_ms: number;
  }>;
};
export type ChangedFile = {
  path: string;
  additions: number;
  deletions: number;
  change_type: string;
};
export type PackagePreview = {
  path: string;
  state: "missing" | "invalid" | "ready";
  changed: boolean;
  scripts: Record<string, string | null>;
};
export type Patch = {
  package?: PackagePreview | null;
  origin: "proposed" | "captured";
  verified: boolean;
  patch_hash: string;
  diff: string;
  artifact_id: string | null;
  changed_files: ChangedFile[];
  warning: string | null;
};
export type AttemptComparison = Pick<Patch, "diff" | "changed_files" | "patch_hash"> & {
  earlier_run_id: string;
  earlier_hash: string;
  run_id: string;
  earlier_validation: string;
  earlier_scan: string;
  same_checks: boolean;
};
export type ComparisonResult = {
  scope_hash?: string;
  source_run_id?: string;
  working_directory?: string;
  job_id: string;
  status: "queued" | "running" | "passed" | "failed" | "blocked" | "interrupted";
  reason: string | null;
  snapshot_hash: string;
  artifact_id: string | null;
  duration_ms: number | null;
  completed_at: string | null;
  test_paths?: string[];
};
export type Review = {
  regression_tests?: string[];
  run_id: string;
  state: string;
  patch: Patch | null;
  progress: { viewed: string[]; notes: Record<string, string>; completed_at: string | null };
  pending_commands: string[];
  scope: string[];
  source: SourcePin | null;
  pr: {
    id: string; number: number; status: string; local: boolean; ci_status: string | null; url: string | null;
    failure?: string | null;
    github?: {
      published_head: string; head: string | null; pr_state: string; checked_at: string;
      checks: { name: string; source: string; status: string; run_id: string | null }[]; warnings: string[];
    } | null;
  } | null;
  validation: NonNullable<PullRequestSummary["validation_evidence"]>;
  scan: NonNullable<PullRequestSummary["security_scan"]>;
  checks: Array<{
    id: string;
    status: string;
    command: string;
    duration_ms: number | null;
    current: boolean;
    comparison?: ComparisonResult | null;
    regression_tests?: string[];
    regression?: ComparisonResult | null;
    summary: string | null;
    backend: string | null;
    artifact_id: string | null;
  }>;
  findings: Array<{
    id: string;
    path: string | null;
    severity: string;
    status: string;
    description: string;
    tool: string;
  }>;
};
export type Workspace = {
  user: SessionResponse;
  repositories: RepositoryResponse[];
  queue: Queue;
  open_findings: number;
  runtime: {
    environment: string;
    provider: string;
    model: string;
    github_writes: boolean;
    sandbox: string;
    local_blocker: string | null;
    queue_enabled: boolean;
  };
};
export type Health = { status: string; checks: Record<string, string>; timestamp: string };
export type Bootstrap = { data: Workspace | null; status: number; message?: string };
export type SourceFile = { path: string; content: string };
export type ImportScope = {
  head_sha?: string;
  excluded_changes?: number;
  checkout?: "staged" | "worktree";
  untracked_paths?: string[];
  omitted_untracked?: number;
  omitted_manifests?: number;
};
export type Project = {
  name: string;
  files: SourceFile[];
  base_sha?: string;
  worktree_paths?: string[];
  git_links?: Record<string, string>;
  omitted_config_count?: number;
  proposal?: ImportScope & { title: string; command: string; additional_commands?: string[]; files: SourceFile[]; added_paths?: string[] };
};
export type SnapshotResult = {
  repository_id: string;
  name: string;
  files: number;
  issue_id?: string;
  title?: string;
  prompt?: string;
};
