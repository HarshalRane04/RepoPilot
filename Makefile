COMPOSE ?= docker compose
COMPOSE_GHCR ?= $(COMPOSE) -f docker-compose.ghcr.yml
PYTHON ?= python3
PROVIDER ?= openrouter
MODEL ?= gemma-4-31b-it:free
TASK_COUNT ?= 5
PROVIDER_REPORT_SUFFIX ?=
API_KEY_ENV ?=
BASE_URL ?=
LOCAL_RUNTIME_SECRET_ENV = REPOPILOT_RUNTIME_SECRETS_KEY_PATH=.local/repopilot-secrets/runtime-secrets.key REPOPILOT_RUNTIME_SECRETS_STORE_PATH=.local/repopilot-secrets/runtime-secrets.json

.NOTPARALLEL: start-local ghcr-start-local
.PHONY: dev web-test-image workspace-smoke connector-test connector-smoke connector-claude-smoke web-test init-local-env start-local bootstrap up down logs migrate migration-verify api-test api-lint web-typecheck web-build ui-truth-guard sandbox-image ghcr-config ghcr-pull ghcr-up ghcr-start-local ghcr-down ghcr-logs ghcr-migrate configure-runtime-secrets eval-report provider-planning-eval provider-retrieval-eval provider-patch-eval provider-applied-patch-eval model-provider-smoke github-app-smoke github-oauth-smoke credential-smoke credential-smoke-strict source-boundary-manifest readiness-snapshot security-scanner-snapshot security-scanner-snapshot-strict release-gifs release-hygiene release-hygiene-strict deployment-validate deployment-validate-strict deployment-smoke deployment-smoke-strict release-verify

init-local-env:
	PYTHONDONTWRITEBYTECODE=1 $(PYTHON) scripts/init_local_env.py

start-local: init-local-env up migrate
	@$(PYTHON) scripts/workspace_smoke.py --api "$$($(COMPOSE) port api 8000)" --web "$$($(COMPOSE) port web 3000)"

# Runs six workflows and keeps the synthetic tasks in the selected local stack.
workspace-smoke:
	@$(PYTHON) scripts/workspace_smoke.py --api "$$($(COMPOSE) port api 8000)" --web "$$($(COMPOSE) port web 3000)" --exercise

connector-test:
	npm ci --prefix integrations/mcp --ignore-scripts
	npm test --prefix integrations/mcp

# Requires a disposable local stack and installed connector dependencies.
connector-smoke:
	node integrations/mcp/tests/smoke.mjs "$$($(COMPOSE) port api 8000)"

# Optional. Exercise the installed CLI with a local scripted Messages endpoint.
connector-claude-smoke:
	node integrations/mcp/tests/claude-smoke.mjs "$$($(COMPOSE) port api 8000)"

bootstrap: start-local

# Opt into hot reload while working on RepoPilot itself.
dev:
	$(MAKE) start-local COMPOSE="$(COMPOSE) -f docker-compose.yml -f docker-compose.dev.yml"

up:
	$(COMPOSE) up -d --build

down:
	$(COMPOSE) down

logs:
	$(COMPOSE) logs -f

migrate:
	$(COMPOSE) exec -T api alembic upgrade head

migration-verify:
	$(COMPOSE) exec -T api python -m app.db.migration_verifier

# Unit tests should behave the same before and after local setup. Mount only their
# inputs. Never pass the running stack's .env, secrets, shared volumes or socket.
API_TEST_INPUTS := apps/api/app apps/api/tests apps/web/app packages services/sandbox_runner scripts .github/workflows Makefile ruff.toml
API_TEST_INPUTS += .github/dependabot.yml apps/api/Dockerfile apps/web/Dockerfile apps/web/package-lock.json integrations/mcp/package-lock.json
API_TEST_RUN = docker run --rm --network none --cap-drop ALL --security-opt=no-new-privileges \
	$(foreach item,$(API_TEST_INPUTS),-v "$(CURDIR)/$(item):/workspace/$(item):ro") \
	-e HOME=/tmp -e RUFF_CACHE_DIR=/tmp/ruff-cache \
	-e PYTHONPATH=/workspace:/workspace/apps/api:/workspace/packages/shared_contracts:/workspace/packages/evals:/workspace/packages/policy_engine:/workspace/packages/llm_client:/workspace/packages/github_client \
	repopilot-api:test

.PHONY: api-test-image
api-test-image:
	docker build -f services/sandbox_runner/Dockerfile -t repopilot-api:test .

api-test: api-test-image
	$(API_TEST_RUN) pytest -p no:cacheprovider apps/api/tests

api-lint: api-test-image
	$(API_TEST_RUN) ruff check apps/api/app apps/api/tests packages services/sandbox_runner scripts/check_codeql_output.py scripts/repopilot.py scripts/workspace_smoke.py scripts/agent_smoke.py scripts/workspace_benchmark.py

web-test-image:
	docker build --target development -t repopilot-web:test -f apps/web/Dockerfile .

web-test: web-test-image
	docker run --rm --network none repopilot-web:test npm test

web-typecheck: web-test-image
	docker run --rm --network none repopilot-web:test npm run typecheck

# Build the production runner without replacing the live development server.
web-build:
	docker build --target runner -t repopilot-web:verify -f apps/web/Dockerfile .

ui-truth-guard:
	PYTHONDONTWRITEBYTECODE=1 $(PYTHON) scripts/ui_truth_guard.py

sandbox-image:
	$(COMPOSE) build sandbox-runner

ghcr-config: init-local-env
	$(COMPOSE_GHCR) config --quiet

ghcr-pull: init-local-env
	$(COMPOSE_GHCR) pull

ghcr-up: init-local-env
	$(COMPOSE_GHCR) up -d

ghcr-start-local: init-local-env ghcr-pull ghcr-up ghcr-migrate
	@$(PYTHON) scripts/workspace_smoke.py --api "$$($(COMPOSE_GHCR) port api 8000)" --web "$$($(COMPOSE_GHCR) port web 3000)"

ghcr-down:
	$(COMPOSE_GHCR) down

ghcr-logs:
	$(COMPOSE_GHCR) logs -f

ghcr-migrate:
	$(COMPOSE_GHCR) exec -T api alembic upgrade head

configure-runtime-secrets:
	PYTHONDONTWRITEBYTECODE=1 $(LOCAL_RUNTIME_SECRET_ENV) $(PYTHON) scripts/configure_runtime_secrets.py

eval-report:
	env PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=packages/evals:packages/shared_contracts uv run --with-requirements apps/api/requirements.txt python -m repopilot_evals.report --out-dir Docs/eval-reports --report-name v1-local-latest --allow-failed-gates

provider-planning-eval:
	env PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=packages/evals:packages/shared_contracts:packages/llm_client $(LOCAL_RUNTIME_SECRET_ENV) uv run --with-requirements apps/api/requirements.txt python -m repopilot_evals.provider_harness --provider $(PROVIDER) --model $(MODEL) --task-count $(TASK_COUNT) --out-dir Docs/eval-reports --report-name v1-provider-planning$(PROVIDER_REPORT_SUFFIX) --allow-failed-gates $(if $(API_KEY_ENV),--api-key-env $(API_KEY_ENV),) $(if $(BASE_URL),--base-url $(BASE_URL),)

provider-retrieval-eval:
	env PYTHONDWRITEBYTECODE=1 PYTHONPATH=packages/evals:packages/shared_contracts:packages/llm_client $(LOCAL_RUNTIME_SECRET_ENV) uv run --with-requirements apps/api/requirements.txt python -m repopilot_evals.provider_retrieval_harness --provider $(PROVIDER) --model $(MODEL) --task-count $(TASK_COUNT) --out-dir Docs/eval-reports --report-name v1-provider-retrieval$(PROVIDER_REPORT_SUFFIX) --allow-failed-gates $(if $(API_KEY_ENV),--api-key-env $(API_KEY_ENV),) $(if $(BASE_URL),--base-url $(BASE_URL),)

provider-patch-eval:
	env PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=packages/evals:packages/shared_contracts:packages/llm_client $(LOCAL_RUNTIME_SECRET_ENV) uv run --with-requirements apps/api/requirements.txt python -m repopilot_evals.provider_patch_harness --provider $(PROVIDER) --model $(MODEL) --task-count $(TASK_COUNT) --out-dir Docs/eval-reports --report-name v1-provider-patch$(PROVIDER_REPORT_SUFFIX) --allow-failed-gates $(if $(API_KEY_ENV),--api-key-env $(API_KEY_ENV),) $(if $(BASE_URL),--base-url $(BASE_URL),)

provider-applied-patch-eval:
	env PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=packages/evals:packages/shared_contracts:packages/llm_client $(LOCAL_RUNTIME_SECRET_ENV) uv run --with-requirements apps/api/requirements.txt python -m repopilot_evals.provider_applied_patch_harness --provider $(PROVIDER) --model $(MODEL) --task-count $(TASK_COUNT) --out-dir Docs/eval-reports --report-name v1-provider-applied-patch$(PROVIDER_REPORT_SUFFIX) --allow-failed-gates $(if $(API_KEY_ENV),--api-key-env $(API_KEY_ENV),) $(if $(BASE_URL),--base-url $(BASE_URL),)

model-provider-smoke:
	PYTHONDONTWRITEBYTECODE=1 $(LOCAL_RUNTIME_SECRET_ENV) uv run --with-requirements apps/api/requirements.txt python scripts/model_provider_smoke.py --allow-blocked

github-app-smoke:
	PYTHONDONTWRITEBYTECODE=1 $(LOCAL_RUNTIME_SECRET_ENV) uv run --with-requirements apps/api/requirements.txt python scripts/github_app_smoke.py --allow-blocked

github-oauth-smoke:
	PYTHONDONTWRITEBYTECODE=1 $(LOCAL_RUNTIME_SECRET_ENV) uv run --with-requirements apps/api/requirements.txt python scripts/github_oauth_smoke.py --allow-blocked

credential-smoke:
	PYTHONDONTWRITEBYTECODE=1 $(LOCAL_RUNTIME_SECRET_ENV) uv run --with-requirements apps/api/requirements.txt python scripts/credential_smoke.py --allow-blocked

credential-smoke-strict:
	PYTHONDONTWRITEBYTECODE=1 $(LOCAL_RUNTIME_SECRET_ENV) uv run --with-requirements apps/api/requirements.txt python scripts/credential_smoke.py

source-boundary-manifest:
	PYTHONDONTWRITEBYTECODE=1 $(PYTHON) scripts/source_boundary_manifest.py

readiness-snapshot:
	PYTHONDONTWRITEBYTECODE=1 $(PYTHON) scripts/readiness_snapshot.py

security-scanner-snapshot:
	PYTHONDONTWRITEBYTECODE=1 SEMGREP_ENABLED=true DEPENDENCY_AUDIT_ENABLED=true CODEQL_ENABLED=true uv run --with semgrep --with pip-audit --with-requirements apps/api/requirements.txt python scripts/security_scanner_snapshot.py --allow-warnings --allow-blockers

security-scanner-snapshot-strict:
	PYTHONDONTWRITEBYTECODE=1 SEMGREP_ENABLED=true DEPENDENCY_AUDIT_ENABLED=true CODEQL_ENABLED=true uv run --with semgrep --with pip-audit --with-requirements apps/api/requirements.txt python scripts/security_scanner_snapshot.py

release-gifs:
	PYTHONDONTWRITEBYTECODE=1 $(PYTHON) scripts/release_gifs.py

release-hygiene:
	PYTHONDONTWRITEBYTECODE=1 $(PYTHON) scripts/release_hygiene.py --json-out Docs/release-artifacts/source-boundary-hygiene.json --md-out Docs/release-artifacts/source-boundary-hygiene.md --allow-warnings --allow-failures

release-hygiene-strict:
	PYTHONDONTWRITEBYTECODE=1 $(PYTHON) scripts/release_hygiene.py --json-out Docs/release-artifacts/source-boundary-hygiene.json --md-out Docs/release-artifacts/source-boundary-hygiene.md

deployment-validate:
	PYTHONDONTWRITEBYTECODE=1 $(PYTHON) scripts/deployment_validate.py --json-out Docs/release-artifacts/deployment-validation.json --md-out Docs/release-artifacts/deployment-validation.md --allow-warnings --allow-failures

deployment-validate-strict:
	PYTHONDONTWRITEBYTECODE=1 $(PYTHON) scripts/deployment_validate.py --json-out Docs/release-artifacts/deployment-validation.json --md-out Docs/release-artifacts/deployment-validation.md

deployment-smoke:
	PYTHONDONTWRITEBYTECODE=1 $(PYTHON) scripts/deployment_validate.py --check-runtime --api "$$($(COMPOSE) port api 8000)" --web "$$($(COMPOSE) port web 3000)" --json-out Docs/release-artifacts/deployment-runtime-smoke.json --md-out Docs/release-artifacts/deployment-runtime-smoke.md --allow-warnings --allow-failures

deployment-smoke-strict:
	PYTHONDONTWRITEBYTECODE=1 $(PYTHON) scripts/deployment_validate.py --check-runtime --api "$$($(COMPOSE) port api 8000)" --web "$$($(COMPOSE) port web 3000)" --json-out Docs/release-artifacts/deployment-runtime-smoke.json --md-out Docs/release-artifacts/deployment-runtime-smoke.md

release-verify: source-boundary-manifest release-hygiene-strict ui-truth-guard credential-smoke-strict security-scanner-snapshot-strict deployment-validate-strict deployment-smoke-strict
