# RepoPilot AI Deployment Guide

This guide covers a trusted, single-tenant installation. The source checkout supports local imports, a browser workspace, optional connections to coding tools and read-only GitHub reviews. Publishing a draft, connecting a model and sharing a deployment each need separate setup. Check the [verified boundaries](VERIFICATION.md) first.

## Local Docker Compose

The default stack runs these services.

- `api`: FastAPI application and migrations.
- `web`: Next.js operator console on `localhost:3001`.
- `worker`: Celery worker for webhook and run tasks.
- `beat`: Celery Beat scheduler for stale orchestration recovery, stale workspace cleanup, webhook dispatch reconciliation, and local artifact-retention cleanup.
- `storage-init`: one-shot, networkless root task that gives UID/GID `10001` ownership of persistent runtime volumes before non-root services start.
- `sandbox-runner`: authenticated Unix-socket execution service with no network and a read-only root filesystem.
- `postgres`: PostgreSQL with pgvector.
- `redis`: queue broker, result backend, and local cache.

From a source checkout, use `make start-local`. For a first local install the equivalent build and migration sequence is below. `make start-local` also waits for a working application, including a queue worker that answers a probe. `make dev` adds bind mounts and hot reload for contributors.

```sh
make init-local-env
docker compose up -d --build
docker compose exec -T api alembic upgrade head
docker compose ps
```

Keep `GITHUB_WRITES_ENABLED=false` and `EMBEDDING_SOURCE_TRANSFER_ENABLED=false` for local imports. The initializer writes ignored local credentials for a fresh checkout. Inspect a pre-existing deployment's configuration and back up its stores before upgrades. Never substitute a new password for an existing Postgres volume. See [recovery](QUICKSTART.md#stop-restart-or-upgrade).

For images from a published release, set `REPOPILOT_IMAGE_TAG` to that release's tag. No images are published by a local source build. A tag from an older revision can lack these features or require a different migration set. For an exact image digest use the per-service variables below.

```sh
make ghcr-start-local
```

The GHCR Compose file pulls `ghcr.io/harshalrane04/repopilot-api`, `ghcr.io/harshalrane04/repopilot-web`, and `ghcr.io/harshalrane04/repopilot-sandbox` without source bind mounts or development server commands. For immutable production rollouts, set `REPOPILOT_API_IMAGE`, `REPOPILOT_WEB_IMAGE`, and `REPOPILOT_SANDBOX_IMAGE` to digest-pinned references from the release image evidence artifact.

Check the default installation with these commands.

```bash
curl http://localhost:8000/health
curl --fail http://localhost:8000/ready
curl http://localhost:3001/
docker compose ps
make source-boundary-manifest
make security-scanner-snapshot
make deployment-validate
make deployment-smoke
```

The deployment smoke targets resolve the API and web ports from the current Compose project. They require the worker and all other readiness checks, then confirm that the web app loaded the workspace or can start configured sign-in. Use `make deployment-smoke-strict` for a failing exit code on an unhealthy installation. Without Compose you can check the local ports directly, for example `python3 scripts/deployment_validate.py --check-runtime --api 8012 --web 3012`. Neither path completes a browser login or tests a remote proxy.

## Single-VM Deployment

1. Provision a VM with Docker, Docker Compose, enough disk for repository clones, and outbound HTTPS to GitHub/model providers.
2. Put RepoPilot behind TLS through a reverse proxy.
3. Route the web origin to the web service on its internal port 3000. Route a separate API origin to port 8000, including `/webhooks/github` and `/auth/github/callback`. Set `WEB_APP_URL`, `NEXT_PUBLIC_API_URL`, allowed hosts, allowed origins and the registered OAuth callback to the exact deployed values. Disable development header auth before exposing a service to the network. Strip development identity headers at the proxy. Verify sign-in and cookie behavior on the deployed origins.
4. Store `.env` outside source control with restrictive permissions, or use a host secret manager for live values.
   Set `REPOPILOT_RELEASE_PROFILE=production` for release candidates so readiness blocks demo-only local-record and fallback paths.
5. For source builds, run `docker compose up -d --build`; for released images, run `docker compose -f docker-compose.ghcr.yml pull` and `docker compose -f docker-compose.ghcr.yml up -d`.
6. Run `docker compose exec api alembic upgrade head` for source builds or `docker compose -f docker-compose.ghcr.yml exec api alembic upgrade head` for released images.
7. Verify `/settings/readiness` before enabling writes.

## Managed Postgres And Redis

The supplied Compose files wire in their own data services. To use managed services, override the service environment and dependency declarations for API, workers and scheduler together. Merely exporting a URL on the host does not replace an explicit Compose value. Validate the rendered configuration privately, without logging secrets.

- Set `DATABASE_URL` and `ALEMBIC_DATABASE_URL` to the managed Postgres DSNs.
- Enable pgvector before migrations.
- Set `REDIS_URL`, `CELERY_BROKER_URL`, and `CELERY_RESULT_BACKEND` to managed Redis endpoints.
- Require TLS if the provider supports it.
- Keep queue/result databases separate if the provider supports logical Redis DBs or separate instances.

## Secrets

Never commit live secrets. Required runtime secrets include:

- `POSTGRES_PASSWORD`
- `REDIS_PASSWORD`
- `SESSION_SECRET_KEY`
- `GITHUB_WEBHOOK_SECRET`
- `GITHUB_APP_ID`
- `GITHUB_INSTALLATION_ID`
- `GITHUB_APP_PRIVATE_KEY` or `GITHUB_PRIVATE_KEY_PATH`
- `GITHUB_CLIENT_ID`
- `GITHUB_CLIENT_SECRET`
- `MODEL_API_KEY`
- `REPOPILOT_RUNTIME_SECRETS_KEY`

Keep `GITHUB_WRITES_ENABLED=false` until credential verification, demo-repo write smoke, validation gates, and security gates pass.
Keep `ALLOW_MODEL_FALLBACK=false` outside local development so provider outages or unsupported adapters fail closed instead of creating deterministic mock-like evidence.
Keep `EMBEDDING_SOURCE_TRANSFER_ENABLED=false` unless the repository owner explicitly approves sending repository paths and selected source/documentation chunks to the configured embedding provider.

## Provider Data Transfer

Live model and embedding modes are explicit opt-in boundaries. When live model calls are configured, RepoPilot may send issue text, selected repository context, prompts, model outputs, CI summaries, and validation/security evidence summaries to the configured provider. When `EMBEDDING_SOURCE_TRANSFER_ENABLED=true`, repository indexing may also send file paths plus selected source, test, documentation, and config chunks to the configured embedding provider.

Keep mock/local embedding mode for repositories whose source must not leave the deployment. RepoPilot redacts traces and stores prompt/response hashes locally, but it cannot control external provider retention once live calls are enabled.

## Storage And Cleanup

- Canonical acquired repositories live under `REPOPILOT_REPOSITORY_WORKSPACE_ROOT`; GitHub archives are bounded by `REPOPILOT_REPOSITORY_ARCHIVE_MAX_BYTES`, `REPOPILOT_REPOSITORY_ARCHIVE_MAX_UNPACKED_BYTES`, and `REPOPILOT_REPOSITORY_ARCHIVE_MAX_ENTRIES`.
- Run workspaces live under `/tmp/repopilot-agent-workspaces` in local Compose and are shared by API/worker/beat through the `agent_workspaces` volume.
- `storage-init` owns repository, run-workspace, artifact, and sandbox-control volumes for the non-root UID before dependent services start.
- Startup cleanup and Celery Beat cleanup remove terminal or abandoned stale workspaces while skipping active run IDs.
- Celery Beat marks only orchestration attempts older than `REPOPILOT_RUN_ORCHESTRATION_STALE_SECONDS` as abandoned; keep this value above the 900-second worker hard limit. The default 960-second lease avoids competing with a live task while recovering worker-loss redeliveries.
- Artifact retention defaults to dry-run; deletion of expired bytes tombstones the database record instead of removing its provenance.
- Web `node_modules` and `.next` are Docker named volumes in local development and should not be treated as source.
- Semgrep and dependency-audit release evidence runs in CI or explicit release commands. Agent runtime tools do not execute scanners as host subprocesses; deterministic patch checks and credentialed CodeQL evidence remain the runtime gates.

## Backups

Back up:

- Postgres database.
- Runtime secret store, if using saved encrypted GitHub/model credentials.
- Configuration `.env` or secret-manager entries.
- Release artifacts and eval reports under `Docs/`.

Do not back up transient run workspaces unless debugging an incident; they may contain generated code and redacted validation logs.

## Observability

- Configure `OTEL_EXPORTER_OTLP_ENDPOINT` for traces.
- Retain API, worker, beat, and web logs.
- Monitor queue depth, webhook `enqueue_failed`/`retrying`/`failed` states, validation failures, scanner failures, model cost, and GitHub API rate limits. Celery Beat reconciles persisted webhook dispatch failures using bounded retry settings.
- Keep LLM trace storage redacted and hash-backed.

## Rollback

1. Set `GITHUB_WRITES_ENABLED=false`.
2. Stop worker and beat if tasks are causing impact.
3. Revert to the previous container image tag or digest. For GHCR deployments, prefer the previous digest from the `release-images-*` workflow artifact.
4. Run Alembic downgrade only if the migration has an explicitly tested downgrade path.
5. Re-enable services after `/health`, `/settings/readiness`, and a local smoke test pass.

## Production Readiness Gate

Do not expose RepoPilot to non-demo repositories until:

- GitHub App credentials are verified.
- Draft PR smoke test passes on a disposable repository.
- Security scanners are configured or explicitly documented as disabled.
- Browser QA screenshots are captured.
- Eval report shows measured quality for the supported Python/TypeScript scope.
- Backup and rollback procedures have been tested.
- `make deployment-validate` passes and `Docs/release-artifacts/deployment-validation.md` is attached to the release evidence.
- `make deployment-smoke` passes against the local API and web endpoints, and `Docs/release-artifacts/deployment-runtime-smoke.md` is attached to the release evidence.
