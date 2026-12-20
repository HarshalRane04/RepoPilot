# RepoPilot architecture

RepoPilot is a single-tenant workspace for capturing work, reviewing a proposed change and inspecting what ran. Start with the [walkthrough](DEMO_SCRIPT.md). [Verification](VERIFICATION.md) distinguishes tested local paths from credentialed ones.

## From source to evidence

```mermaid
flowchart LR
    G["Git selection or folder"] --> S["Local snapshot"]
    H["Installed GitHub repository"] --> S
    T["Report or request"] --> P["Versioned plan"]
    S --> P
    P -->|explicit original check| B["Baseline log"]
    B --> P
    A["Editor or MCP client"] -->|proposal| P
    P -->|review and approve| R["Worker and isolated copy"]
    R --> V["Patch, checks and scan"]
    V --> D["Human review"]
    S -->|optional comparison| D
    D -->|local| E["Export or reviewed Git correction"]
    D -->|separate confirmation| F["GitHub draft and CI"]
    X["Existing GitHub pull request"] --> Y["Read-only revision and personal notes"]
```

### 1. Select the work

The Next.js app in `apps/web` renders one `/workspace` bootstrap with identity, runtime facts, repository summaries, finding count and a queue page. The browser revalidates on focus and refreshes active work more often. SWR keys include the relevant filters and resource identity. Full plans, traces, patch text and logs load on demand. Browser-local drafts and saved views are distinct from server records.

`apps/api/app/api/routes/workspace.py` computes counts, latest state and the visible page together. Latest runs, plans, events, dispatches and pull requests have deterministic ordering. The queue filters before pagination. Proposal details are projected for visible rows. `run_scope.py` distinguishes planned, proposed and recorded paths and attaches commands for the latest patch. The focused timeline is a summary. Completion and export always use the review service.

`report_links.py` validates one reference and `report_reader.py` supports selected, bounded reads. Storing a reference is separate from sending text to a planner. Existing GitHub PRs go through `saved_pulls.py` and `pull_reader.py`. Their file reviews belong to a reader and revision. They do not start an implementation run.

### 2. Establish source and intent

`scripts/repopilot.py` reads local Git objects, the index or named working files. The browser folder picker inventories names and sizes before reading the selected files. The server accepts bounded text and validates paths. Neither route gives the API a user-specified host checkout to write into. `local_projects.py` builds a private snapshot. Installed GitHub source uses `repository_workspace.py` and the indexer. The index stores retrieval chunks, provider metadata and content identity. The API avoids fetching embeddings to show a list of repositories.

An issue can have sequential plan versions and more than one run. `planning.py`, `plan_contract.py`, `change_review.py` and `source_identity.py` separate task text, selected files, proposed edits, test intent, project directory, policy and indexed revision. A free-form task can wait for edits. Corrections produce another decision while preserving older evidence. A retry of an eligible run can retain its approved plan. State transitions appear in `agent_steps`. See `GET /settings/state-machine`.

`integrations/mcp` is an optional stdio process on the operator's machine. The API exposes a projection for one local task. The client can request only the capabilities chosen at launch. A proposal uses the same plan revision path as supplied edits. The connector has no approval, dispatch, merge or publication tool. See [integration boundaries](INTEGRATIONS.md).

### 3. Run a check

PostgreSQL with pgvector is authoritative for issues, plans, runs, verified deliveries, checks, artifacts, reviews and the audit trail. Redis and Celery transport work. API and worker must agree on the execution contract. Beat handles scheduled maintenance and recovery. `/ready` checks service dependencies including worker reachability. `/settings/readiness` covers a broader operational configuration.

`run_orchestrator.py` dispatches an approved run. `implementation_agent.py` resolves allowed paths and commands and delegates model tools through the executor. An exact replacement or submitted edit can execute without a generation call. Source and approval identity are checked again before work. Edits happen on a copy. The runner receives bounded requests over an authenticated Unix socket. The default Compose runner has no network, a read-only root, constrained temporary storage and a non-root user. Trusted inputs are still required.

| Question | Persisted evidence |
| --- | --- |
| Does the original already fail? | `original_check.py` records a separately authorized source check before edits. |
| Did this patch pass? | `ValidationResult` records the command, status, backend, duration, log and patch identity. A complete suite and matching scan are checked independently. |
| Does the new test detect the bug? | `check_comparison.py` can replay a chosen check on clean source or source with just the recognized changed tests. Those results never count as a passing patch check. |
| What if the task changed? | The run, plan, source, validation and patch identity used for display or replay must still match. A later plan cannot silently repurpose a previous approval. |

### 4. Review and return

`review_patch.py` reconstructs the recorded change and `review_evidence.py` checks the patch, suite, scan and review progress. Local review can finish without GitHub. The Git return helper validates the base and existing paths, skips files already correct and previews any residual patch. Applying that correction is explicit. No Git commit is made.

For an installed target in write mode, `draft_pr.py` rechecks the current base, approval, reviewed patch, proof and confirmation hash before publication. `pull_ci.py` separates trusted CI for the published revision from manually supplied evidence. Publication, CI success and merge are different events.

## Storage and operation

The source Compose file and image-based variant define the web app, API, worker, scheduler, Postgres, Redis, runner and a one-shot volume initializer. Use `make dev` only for development mounts. Run copies, repository source, artifacts, database and encrypted runtime credentials have different retention requirements. See [operations](RUNBOOK.md), [security](SECURITY.md) and [deployment](DEPLOYMENT_GUIDE.md).
