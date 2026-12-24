# Contributing To RepoPilot AI

Thanks for helping improve RepoPilot AI. This project is intentionally safety-first: agent behavior must remain human-approved, audited, policy-checked, and sandboxed.

## Development Workflow

1. Create or update an issue that explains the change.
2. Keep changes scoped to one feature, fix, or documentation update.
3. Add or update tests for behavior changes.
4. Run the relevant checks before opening a PR.
5. Do not commit local secrets, runtime stores, generated dependency folders, or build artifacts.

## Local checks

Use Docker with Compose v2, Python 3.12, Git and Make. Node.js 22.18+ and npm are needed for the optional MCP tests. [Local setup](Docs/QUICKSTART.md) explains alternate ports, storage and authentication.

For Python development outside Docker, activate a Python 3.12 virtual environment and run `python -m pip install -r requirements.txt` from the repository root. This installs the shared contracts in editable mode along with API and test dependencies. Keep `apps/api/requirements.txt` usable from its own directory so Docker and Dependabot can resolve the same runtime packages.

```sh
make dev
make api-lint api-test
make web-test web-typecheck web-build
make connector-test
make ui-truth-guard
```

`make dev` mounts web and API source read-only for hot reload. Changes to tests and support scripts stay outside the running API container. Restart the worker and scheduler with `docker compose restart worker beat` after changing task code. Run `make migrate` after adding a migration. Rerun `make dev` for dependency changes or a new sandbox build.

Use `make start-local` to run the production web build. In an isolated installation with synthetic data, also run `make workspace-smoke` and `make connector-smoke`. Those tests create persistent tasks. See the [verification record](Docs/VERIFICATION.md) for coverage and limits. `make migration-verify` creates a temporary database, runs the migration round trip on it and removes it. Run this on local Postgres with database-creation privileges.

Keep the reported problem reproducible. Include the relevant screen, command or input, the outcome before the change and a behavioral test. For agent, GitHub or provider work, identify which calls ran against a fixture and which reached a live service. Avoid screenshots with credentials, customer code, private links or identifying logs.

## Safety Requirements

- Do not bypass `ToolExecutor` for model-triggered actions.
- Do not add raw shell execution paths for the model.
- Do not allow code writes before human plan approval.
- Bind generated diffs to approved plan hashes.
- Keep GitHub writes behind `GITHUB_WRITES_ENABLED=true`, configured credentials, validation evidence, and security gates.
- Redact secrets from logs, traces, prompts, audit metadata, and test fixtures.

## Pull Request Expectations

Every PR should include:

- Summary of the user-visible behavior.
- Tests or verification commands run.
- Security impact notes for auth, sandbox, model, GitHub, or file-system changes.
- Documentation updates when workflows or configuration change.
