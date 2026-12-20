# Sandbox runner

The default [source](../../docker-compose.yml) and [image](../../docker-compose.ghcr.yml) installations use a separate service to run checks. See the [security boundaries](../../Docs/SECURITY.md) before importing code. Use trusted projects only.

## What happens to a command

1. RepoPilot requires approval for a proposed change. **Run original check** separately authorizes one command on the original snapshot before edits. A comparison can also run against the original or the original plus changed tests. Each job carries its own evidence.
2. The API or worker uses [the sandbox client](../../apps/api/app/services/sandbox.py) to send an authenticated request over a private Unix socket. Neither service needs a host Docker socket.
3. The runner rechecks policy, request size, timeout, workspace identity and the selected working directory. It refuses symlinks, paths outside the exact run directory and commands outside the allowed set.
4. Each validation command gets a fresh working copy, home and cache. The service uses a non-root user, a read-only container filesystem, a read-only source volume, limited resources, a scrubbed environment and no network. A local process backend is available for controlled development tests.
5. The API or worker stores bounded results and associates them with the job. A passing command alone cannot approve a patch. Recognized empty or fully skipped suites can block a review.

Build the service with `make sandbox-image`. The [Dockerfile](Dockerfile) includes Python, API dependencies, Node, npm, Git, pytest, Ruff and mypy. Include project-specific dependencies in a separately reviewed image if needed. The bundled runner cannot download dependencies while executing a check.

## Startup and shutdown

The image health probe reads the complete bounded `/health` response. The API checks the runner independently during `/ready`. A service reporting HTTP 200 without a healthy status is unavailable.

On `SIGTERM` the runner stops accepting requests and waits for accepted checks before releasing its socket. Docker can still terminate the container after the configured grace period. Allow long tests to finish before an upgrade. If a check is interrupted, verify the run and collect a fresh result before relying on it.
