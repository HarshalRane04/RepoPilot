# RepoPilot AI Runbook

## Local operations

Start from the [quickstart](QUICKSTART.md) and keep the same checkout, Compose project name and port configuration on restart. `make start-local` starts the built web app, migrates the database and checks both the API and the rendered workspace. `make dev` adds bind mounts and hot reload. For image installations, use the [deployment guide](DEPLOYMENT_GUIDE.md).

```sh
docker compose ps
docker compose port web 3000
docker compose port api 8000
curl --fail http://localhost:8000/ready
docker compose exec -T api alembic current
docker compose logs --tail 60 api worker beat sandbox-runner
```

Use the actual published API port. Inspect logs privately. They can include local paths, issue titles and operational details. A successful `/health` means the API process responds. `/ready` also checks the migration head, database, Redis, worker, sandbox and both storage roots. The first web response must include the workspace or require configured OAuth. Credentialed production readiness has additional checks.

| Signal | Next action |
| --- | --- |
| Database rejects a password | Identify the existing Compose project and volume. Recover the matching configuration from a protected backup. Test a clean install from another checkout with a different project name and unused ports. Preserve the original data. |
| Schema behind | Back up first. Run `make migrate` and check `/ready` again. For an image deployment use `make ghcr-migrate`. |
| Workspace unavailable | Verify the web image and `INTERNAL_API_URL` inside its container. Verify the browser's `NEXT_PUBLIC_API_URL`, published port and allowed origins. Do not expose local owner access on the network. |
| Sign-in required | Check the configured OAuth application, callback and owner account. If locked out of local settings, use the protected runtime secret helper. |
| Queued, worker unreachable or version mismatch | Inspect worker logs and Redis, then rebuild API, worker and web together. Reopen the original task before retrying. A lost browser response does not prove a job was lost. |
| Sandbox unavailable | Check `storage-init`, socket permissions, matching runner configuration, disk capacity and the runner logs. Rebuild the runner instead of running code on the host. |
| Unwritable storage | Check free space, volume names and ownership. The one-shot initializer assigns the service account access. Investigate unexpected ownership before touching an existing volume. |
| Checks passed but review is blocked | Inspect the current patch hash, required commands, complete scan and viewed files. A comparison, old attempt or external log cannot substitute for current evidence. |
| An artifact expired | Recover from an authorized backup or repeat the relevant check in a new attempt. Never mark a missing log as a pass. |

Use `make down` for a normal shutdown. It retains the database and other named volumes. Protect and back up `.env`, Postgres, repository storage, artifacts and the matching encrypted store and key under `.local/repopilot-secrets`. Test recovery in isolation. For non-local deployment see [key management](DEPLOYMENT_GUIDE.md#secrets).

## Artifact Storage

RepoPilot stores large or review-critical run evidence behind artifact pointers instead of keeping unbounded stdout, stderr, and patch text inline in database JSON fields.

Local defaults:

- `REPOPILOT_ARTIFACT_STORE_ROOT=/tmp/repopilot-artifacts`
- `REPOPILOT_ARTIFACT_INLINE_MAX_BYTES=12000`
- Docker Compose mounts the named volume `agent_artifacts` at `/tmp/repopilot-artifacts` for API, worker, and beat.

Artifact URIs use the local form:

```text
local://artifacts/<run-id>/<artifact-uuid>.<extension>
```

Stored records include artifact type, storage backend, storage key, URI, SHA-256, byte size, content type, metadata, and retention tombstone state. Current artifact-backed evidence includes patch diffs, validation command logs, orchestration results, and large tool outputs. Use `GET /runs/{run_id}/artifacts` to list authorized evidence and `GET /runs/{run_id}/artifacts/{artifact_id}` to download only after checksum verification. Local artifact storage is object-store-ready by contract, but production deployments should replace or back the local filesystem path with durable object storage and define retention rules.

## Credential Placeholders

The repository includes `.env.example` with placeholders for GitHub App, OAuth, model, observability, and security-tool settings. Run `make init-local-env` to create a git-ignored `.env` with local-only Compose values. Local mode is expected to show readiness blockers until real values are provided.

Use `REPOPILOT_RELEASE_PROFILE=oss-demo` for local demos and `REPOPILOT_RELEASE_PROFILE=production` for release candidates. Production profile turns local-record GitHub write mode into a readiness blocker. Keep `ALLOW_MODEL_FALLBACK=false` outside local development so live-provider failures fail closed.

Use `Docs/CREDENTIAL_HANDOFF.md` when you are ready to collect live GitHub/model inputs and run the credentialed smoke sequence.

Do not set `GITHUB_WRITES_ENABLED=true` until all of these are configured for a demo repository:

- `GITHUB_WEBHOOK_SECRET`
- `GITHUB_APP_ID`
- `GITHUB_INSTALLATION_ID`
- `GITHUB_APP_PRIVATE_KEY` or `GITHUB_PRIVATE_KEY_PATH`
- `GITHUB_CLIENT_ID`
- `GITHUB_CLIENT_SECRET`
- `GITHUB_OAUTH_CALLBACK_URL`
- `WEB_APP_URL`
- `SESSION_SECRET_KEY`
- `MODEL_PROVIDER`, `MODEL_NAME`, and `MODEL_API_KEY`

Readiness modes to check before live operation:

- `github_mode=credentials_unverified`: credentials are present but installation-token verification has not passed.
- `github_mode=read_only_verified`: installation-token verification passed and read-only GitHub operations can be smoke tested.
- `github_mode=write_enabled_unverified`: write mode is enabled without branch/commit/draft-PR smoke evidence.
- `github_mode=write_enabled_verified`: write mode has a smoke verification marker.
- `model_mode=mock_model`: deterministic local model mode.
- `model_mode=live_model_unverified`: provider key is configured but provider verification has not passed.
- `model_mode=live_model_verified`: provider verification passed for the configured provider/model.
- `Runtime secret key` integration mode `managed_file_key_nonlocal`: a non-local deployment is still relying on the local managed key file and must set `REPOPILOT_RUNTIME_SECRETS_KEY`.
- `Model fallback policy` integration mode `fallback_enabled_nonlocal`: deterministic fallback is enabled outside local mode and must be disabled before production claims.

## Webhook delivery

Use a selected test installation and the registered webhook path described in [GitHub setup](GITHUB_APP_SETUP.md). Verify the source event, HTTP response and delivery ID in the installation. On the authenticated instance check processing in `/webhooks/events`, the repository, task and audit log. The API stores a minimized event and a payload hash. A successful receipt can precede worker processing. An event with the same delivery ID should not create a second task.

The local signature, deduplication, retry and normalization tests run with `make api-test`. They do not require a public tunnel. Never expose the local development API to test a delivery.

## GitHub Command And CI Event Smoke Shapes

Issue comments beginning with `/repopilot` are normalized and audited. Permission checks use the credentialed GitHub client to inspect the sender's repository role when GitHub App credentials are configured; otherwise commands fail closed or remain local-demo only.

Supported command shapes:

```text
/repopilot approve
/repopilot reject
/repopilot revise <instructions>
/repopilot stop
```

`workflow_run` events with a linked pull request are normalized into CI evidence and routed through the same analyzer as `/prs/{pr_id}/ci`.

Redis/Celery dispatch is enabled by default. If you are running only the API process without Redis for a quick route test, set `ENABLE_QUEUE_DISPATCH=false`; the full local stack should use Redis.

If broker dispatch fails with queueing enabled, check for a stored event marked `enqueue_failed`. A stopped worker can leave a successfully queued event waiting in Redis. Celery Beat requeues eligible persisted deliveries using `WEBHOOK_DISPATCH_RETRY_INTERVAL_SECONDS` and `WEBHOOK_DISPATCH_MAX_RETRIES`; processing failures use bounded Celery retries and expose `retrying` or terminal `failed` state through `/webhooks/events`.

## Workspace Cleanup

RepoPilot keeps generated patches inside isolated run workspaces mounted at `/tmp/repopilot-agent-workspaces`. The API performs a startup cleanup, and the local Compose stack also runs a Celery Beat scheduler that periodically dispatches `repopilot.workspace.cleanup`.

Tune cleanup with:

- `WORKSPACE_CLEANUP_MAX_AGE_SECONDS`: default `86400`.
- `WORKSPACE_CLEANUP_INTERVAL_SECONDS`: default `3600`.

The cleanup task queries non-terminal agent runs and skips their workspace IDs. Terminal or abandoned workspaces older than the configured age are removed from the shared `agent_workspaces` Docker volume.

## Artifact Retention Cleanup

RepoPilot stores large patch, validation, and tool-output evidence under `/tmp/repopilot-artifacts` through `local://artifacts/...` pointers. Celery Beat periodically dispatches `repopilot.artifacts.retention_cleanup`, which uses the same shared `agent_artifacts` Docker volume as the API and worker.

Tune artifact retention with:

- `REPOPILOT_ARTIFACT_RETENTION_MAX_AGE_SECONDS`: default `2592000`.
- `REPOPILOT_ARTIFACT_RETENTION_INTERVAL_SECONDS`: default `86400`.
- `REPOPILOT_ARTIFACT_RETENTION_DRY_RUN`: default `true`.

Keep dry-run enabled for release evidence review. Set `REPOPILOT_ARTIFACT_RETENTION_DRY_RUN=false` only after confirming old local artifact files can be deleted; the database `ArtifactRecord` remains with `deleted_at` set so provenance is retained and later download attempts return `410 Gone`.

## CodeQL SARIF Ingestion

RepoPilot does not run arbitrary CodeQL shell commands inside agent workspaces. Instead, it exposes a guarded SARIF ingestion path for CodeQL output produced by CI.

Check the recommended workflow:

```bash
curl http://localhost:8000/security/codeql/recommendation \
  -H "X-RepoPilot-User: local-owner" \
  -H "X-RepoPilot-Role: owner"
```

Ingest CodeQL SARIF for a run after enabling `CODEQL_ENABLED=true`:

```bash
curl -X POST "http://localhost:8000/security/runs/$RUN_ID/codeql/sarif" \
  -H "X-RepoPilot-User: local-owner" \
  -H "X-RepoPilot-Role: owner" \
  -H "Content-Type: application/json" \
  --data @codeql-sarif-request.json
```

The request shape is:

```json
{
  "source": "github-codeql",
  "fail_on_findings": true,
  "sarif": {
    "version": "2.1.0",
    "runs": []
  }
}
```

High and critical CodeQL findings are persisted as `codeql` security findings and can block draft PR creation while open.

When GitHub App credentials are configured, RepoPilot can also fetch open CodeQL code-scanning alerts for the linked repository and ingest them into the same security-finding lifecycle:

```bash
curl -X POST "http://localhost:8000/security/runs/$RUN_ID/codeql/alerts/fetch" \
  -H "X-RepoPilot-User: local-owner" \
  -H "X-RepoPilot-Role: owner" \
  -H "Content-Type: application/json" \
  --data '{"state":"open","tool_name":"CodeQL","per_page":100,"fail_on_findings":true}'
```

This path is credential-gated through the GitHub App installation token and remains skipped while `CODEQL_ENABLED=false`.

## Verify the complete path

[Repeat the workflow checks](VERIFICATION.md#repeat-the-local-checks) in an isolated stack. They exercise the current API, worker, sandbox and client without permanent changes to an operator's checkout. Keep the synthetic model override isolated from all real work. Restore the normal API and worker settings before testing local mode.

If a failure persists, record the build revision, run ID, failing stage and redacted diagnostic excerpt. Separate source selection, approvals, worker dispatch, sandbox checks, export and external CI in the report. Never attach the full runtime directory or a repository export to a public issue.
