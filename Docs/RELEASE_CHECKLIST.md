# RepoPilot AI v1.0 Release Checklist

RepoPilot v1.0 is release-ready only when local controls, credentialed GitHub proof, model/eval proof, browser QA, and deployment documentation are all complete.

## Required Local Evidence

- Docker Compose starts the API, web, worker, scheduler, sandbox runner, Postgres and Redis.
- Migrations apply cleanly from a fresh database.
- Check both API liveness and readiness. Confirm readiness degrades when the worker is unavailable and recovers after restart.
- The workspace loads at `http://localhost:3001` and can reach its API.
- Run the six [local workflows](VERIFICATION.md#what-the-workflow-tests-establish) and the task-scoped MCP tests in a disposable stack. Keep these separate from credentialed evidence.
- Webhook delivery is verified, deduped, stored, queued, and processed.
- Repository indexing returns cited context and skips secret-like files.
- Issue planning stops at human approval.
- Approved runs execute implementation in isolated workspaces.
- Validation evidence, security findings, PR evidence, run trace, and audit records are persisted.
- Patch diffs, validation logs, and large tool outputs are artifact-backed with `ArtifactRecord` metadata instead of unbounded inline blobs.
- Security finding lifecycle actions require review reasons.
- CI failure can create a fresh waiting revision plan.
- Fixture-backed eval report contains at least 20 tasks with per-task outcomes plus observed plan-quality, context-precision, patch-quality, human-edit-distance, and provider-comparison gate status. The local report is generated at `Docs/eval-reports/v1-local-latest.md` with `make eval-report`; the directory is intentionally git-ignored.
- Source-boundary manifest is generated with `make source-boundary-manifest`; the local report is generated at `Docs/release-artifacts/source-boundary-manifest.md`.
- Credential readiness snapshot is generated with `make readiness-snapshot`; the local report is generated at `Docs/release-artifacts/credential-readiness-snapshot.md`.
- Release readiness is checked with `REPOPILOT_RELEASE_PROFILE=production`; this profile must not report ready while GitHub write mode is disabled, while the runtime secret store uses the local managed key file, or while model fallback is enabled outside local mode.
- Aggregate credential smoke summary is generated with `make credential-smoke`; the local report is generated at `Docs/release-artifacts/credential-smoke-summary.md`.
- Executed scanner evidence is generated with `make security-scanner-snapshot-strict`; the local report at `Docs/release-artifacts/security-scanner-snapshot.md` must show passing Semgrep, pinned-transitive `pip-audit`, `npm audit`, and CodeQL evidence matching the clean source revision, plus the scanned source fingerprint.
- Non-local releases set `REPOPILOT_RELEASE_SOURCE_FINGERPRINT` to that strict scanner fingerprint so readiness cannot accept evidence from different source bytes.
- Source-boundary hygiene report is generated with `make release-hygiene`; the local report is generated at `Docs/release-artifacts/source-boundary-hygiene.md`.
- Verify the [walkthrough](DEMO_SCRIPT.md) on the candidate build. To illustrate the flow, `make release-gifs` uses FFmpeg to assemble the checked-in screenshots under `Docs/assets/walkthrough/` and writes the GIF and manifest to the ignored `Docs/release-artifacts/` directory. Record the actual test run separately.
- Deployment validation report is generated with `make deployment-validate`; the local report is generated at `Docs/release-artifacts/deployment-validation.md`.
- Local runtime deployment smoke report is generated with `make deployment-smoke`; the local report is generated at `Docs/release-artifacts/deployment-runtime-smoke.md`.
- Release workflow evidence uploads include deterministic eval, source-boundary, credential-smoke, executed scanner, and deployment-validation artifacts before image builds.
- Release workflow image artifacts include GHCR image names, tags, source SHA, workflow URL, and API/web/sandbox digests.
- GHCR packages are visible to intended installers, and a fresh host can run `make ghcr-start-local` with the selected release tag.
- Strict release verification is run with `make release-verify` after credentials and runtime services are available; this gate must fail if credential smoke is blocked, runtime smoke fails, scanner blockers remain, or hygiene/deployment validation reports warnings or failures.

## Required Credentialed Evidence

- GitHub App installation-token verification succeeds.
- Live credential collection follows `Docs/CREDENTIAL_HANDOFF.md`.
- `make credential-smoke` passes after runtime secrets are saved, proving GitHub OAuth, GitHub App, and model-provider smoke gates together.
- `REPOPILOT_RUNTIME_SECRETS_KEY` is supplied by the deployment secret manager, not the local managed key file.
- `ALLOW_MODEL_FALLBACK=false` for non-local release candidates so missing, failing, or unsupported live model providers fail closed.
- Repository sync uses a real installation.
- `/repopilot status` and `/repopilot approve` enforce collaborator permissions.
- A disposable demo issue produces a real branch, commit, and draft PR.
- `GITHUB_WRITES_ENABLED=false` blocks the same write path.
- CodeQL alert fetch is proven against a repository with code-scanning enabled. For private repositories, enable GitHub Advanced Security/code scanning and set the repository variable `CODEQL_ENABLED=true` before expecting the CodeQL workflow to upload results.
- Live model provider verification succeeds without storing raw secrets.
- Provider-backed triage/planning/retrieval/patch eval metrics are recorded, including observed plan-quality pass rate, context precision, observed patch-quality pass rate, human edit distance, provider/model ranking, cost, and latency. The planning-only provider harness can be run with `make provider-planning-eval`, but patch/retrieval/live-CI proof still needs separate evidence.

## Required Browser Evidence

- Current local static evidence should be regenerated under the git-ignored `Docs/release-artifacts/` workspace for Inbox on desktop and mobile, approval, Agents, original and patch results, Git return, pull request review, integrations, security, evaluations and settings.
- Current local GIF evidence should be regenerated under the git-ignored `Docs/release-artifacts/` workspace for the plan-to-PR and governance visual flows; continue collecting credentialed live-state captures after GitHub/model verification.
- Desktop screenshots of the Inbox and Agents views.
- Desktop screenshot of plan review and run trace.
- Desktop screenshot of security/eval surfaces.
- Mobile screenshot of primary navigation and run detail.
- No text overflow, incoherent overlap, or false production-ready labels.

## Verification Commands

Use a fresh checkout and a disposable installation. Keep evidence generated by these commands private. Configure scan and readiness inputs as described in the [deployment guide](DEPLOYMENT_GUIDE.md).

```sh
make start-local
docker compose config --quiet
make api-lint api-test migration-verify
make web-test web-typecheck web-build
make connector-test workspace-smoke connector-smoke
make ui-truth-guard
make source-boundary-manifest
make readiness-snapshot
make credential-smoke
make security-scanner-snapshot
make release-hygiene
make deployment-validate
make deployment-smoke
```

For a tagged release, set `REPOPILOT_IMAGE_TAG` and verify `make ghcr-config` before pulling the images. Collect current browser evidence separately. Local readiness, successful static checks and credentialed operations are distinct gates.

Strict release gate after live credentials and Docker runtime are ready:

```bash
make release-verify
```

## Hygiene Gates

- No `.secrets`, `.DS_Store`, `.pytest_cache`, `__pycache__`, `*.egg-info`, or `tsconfig.tsbuildinfo` files remain after cleanup.
- `make release-hygiene` reports no failed findings before final packaging.
- `make deployment-validate` reports no failed findings before release packaging.
- `apps/web/node_modules` and `apps/web/.next` may appear while the web service is running; they must be ignored Docker mount points backed by named volumes.
- `.dockerignore` excludes local secrets, generated web artifacts, dependency folders, docs/images, and local tool artifacts.
- Local `agent_artifacts` storage is either intentionally retained for review or governed by the scheduled artifact-retention task; keep `REPOPILOT_ARTIFACT_RETENTION_DRY_RUN=true` for release evidence review and set it to `false` only when expired local files may be deleted.
- Released-image rollbacks use the previous GHCR digest from the `release-images-*` artifact, not an unverified mutable tag.
- No stale duplicate README or internal planning draft remains in the source boundary.
- A deliberate baseline commit exists before the v1.0 tag.

## Release Claims

- No autonomous merges.
- No source checkout mutation during generated patch execution.
- No real GitHub writes unless write mode, credentials, permission checks, approved plan hash, validation evidence, and clean blocking-security gates are present.
- Draft PR summaries are evidence-backed and contain no invented validation/security claims.
- Every state transition, tool call, write, validation result, security finding, PR record, LLM trace, and eval report is auditable.

## Tag Gate

Tag `v1.0.0` only after all local evidence, credentialed evidence, browser evidence, and hygiene gates pass.
