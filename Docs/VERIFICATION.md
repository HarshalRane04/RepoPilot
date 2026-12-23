# What was exercised

20 December 2026 · Local source builds · Original reference `7c6b620`

**Scope.** The measurements below describe the initial redesign, through `90440c5`. The [field test record](FIELD_TESTS.md) covers the subsequent CLI, real model, report reader and draft PR work and the latest automated results. Neither round included end-user interviews or production deployment. The numbers describe a specific local system.

The source Compose workflow and the release Compose definition both completed the six local workflows. The latter used local image overrides with pulls disabled. It did not fetch or publish a release from GHCR. The six workflows took 14.0 seconds on one fresh source installation and 12.9 seconds in the corresponding distribution test. After the runner changes they took 12.8 seconds from source and 12.4 seconds with the local images. These timings exclude build, startup, migration, MCP and provider tests. These are local observations.

## Before changing the product

The original code passed 354 API tests. On a clean build its worker and scheduler both exited, while the API reported ready. The browser lost a task draft on navigation, prompted approval without usable source and showed two waiting runs for a single prompt. The [research log](DEVELOPER_RESEARCH.md#ranked-workflow-findings) records reproduction conditions and design decisions.

## Repeat the local checks

Use a fresh checkout, a unique Compose project name, unused ports and an empty volume set. See [setup](QUICKSTART.md). The following operations create synthetic tasks and execute code inside the disposable stack. Use only trusted local inputs.

```sh
make start-local
make migration-verify
make api-lint api-test
make web-test web-typecheck web-build
make connector-test
docker compose exec -T api python - < scripts/workspace_benchmark.py
make workspace-smoke
make connector-smoke
```

For the optional [Claude Code contract test](FIELD_TESTS.md#what-the-claude-test-proves), install the CLI and run `make connector-claude-smoke` on the disposable local stack before activating the simulated worker overlay.

The benchmark must precede the task creation tests. It refuses a populated repository list. The migration verifier creates a temporary database, runs upgrades to the newest revision, downgrades to base, upgrades again and removes its own database. This requires appropriate local database permissions.

### Initial redesign at `90440c5`

| Check | Observation |
| --- | --- |
| Installation | The source build served the production web bundle. Readiness checked database, schema, Redis, sandbox, worker, repository storage and artifact storage. Stopping a worker produced HTTP 503. Recovery restored 200. A disconnected web server still returned its branded HTTP 200 page, so startup now checks the rendered workspace state and test cases cover sign-in configuration. |
| Database | Clean migration and round trip passed through `0017_source_checks`. An earlier local workspace retained its tasks after upgrade. |
| API | Ruff and 784 tests passed in the Docker test environment. The same 784 passed using the CI job’s declared variables in a second local container. Isolated package imports also passed. A prior command failed 31 tests when local host settings leaked into test requests. The current target mounts selected source and test inputs without a network or live Compose settings. |
| Web | 80 logic tests and nine DOM tests passed, plus TypeScript and a production build. |
| Connector | Six protocol tests passed. In isolated home directories Codex CLI 0.145.0 and Claude Code 2.1.90 discovered `task_status` and `check_results` without sending a prompt. Two real local stdio flows used the MCP SDK with a disposable workspace. Cursor and VS Code were checked at the configuration level. |
| Dependencies | Local Python resolution for Linux x86-64 and Python 3.12, including the evaluation package, used `cryptography` 51.0.1. The resolved audit returned no known findings. Both npm lockfiles passed full audits. Local Semgrep with `p/default`, `ui_truth_guard`, release hygiene and deployment validation passed on a clean export. The scanner reported a warning for missing CodeQL evidence. Local scanner results are point-in-time evidence. A fresh release still needs the configured release checks. |

### What the workflow tests establish

1. **Exact edit.** The supplied pagination example runs through PostgreSQL, Redis, Celery, a separate offline runner and local artifact storage. Three failed and four passed before the change. Seven passed after. No model was required. A pre-approval run request was refused.
2. **Nested Node project.** The runner executed `npm test` in `apps/client`, using a CommonJS package and its own working directory. The original failed and the changed version passed.
3. **Git branch.** A committed implementation and a new test travelled together. The existing suite passed on the original, the proposed test exposed the bug on the old implementation and the patch passed. A downloaded patch applied to a clean checkout. Preview left the worktree untouched. Returning a correction rejected drift and a repeat apply was a no-op.
4. **Failure before edits.** An issue without an edit reproduced a shipping bug in a nested Python project. `pytest.ini` selected a nonstandard test name. A single failed assertion and three passes became four passes. The earlier log and job identity survived a revised plan without a second baseline run.
5. **Mixed Python and JavaScript.** A Git export selected both suites. A Python assertion comparing 40 to 30 failed and the npm check remained unrun. After a correction both commands passed. The worker and API reject using a JavaScript test to claim a Python regression. Reusing a request ID with fewer commands also failed.
6. **Empty suite.** An empty Node test command exited successfully. The app blocked completion. Adding a failing CommonJS regression test demonstrated that the original implementation failed and the changed one passed. Additional real runs exercised all-skipped Node and pytest suites and an npm posttest script.

**Across workflows**

- **Review.** Checks, scan, changed files, exported patch and viewed progress were checked against the patch identity. Missing file review or a stale hash prevented completion. The Agents view showed the recorded command `python -m pytest` when the approved shorthand was `pytest`.
- **Agent handoff.** A local client submitted one reviewable revision and the human step remained necessary. A second flow shared only selected failure lines. Old access stopped on revision. A linked Linear ticket in this test was synthetic.

The [worker exercise](../scripts/agent_smoke.py) uses a **simulated model transport** with the actual queue, worker, runner, storage and API. Successful output, an out-of-scope proposal, bad code, correction, a delayed call and an outage were exercised. Only run the test override in a disposable project with no provider credentials.

```sh
docker compose -f docker-compose.yml -f tests/agent_flow/compose.yml up -d --no-deps --wait api worker
python3 scripts/agent_smoke.py --api "$(docker compose port api 8000)"
docker compose up -d --no-deps --wait api worker
```

### RepoPilot reviewed its own startup fix

On this branch `b195149` counted the readiness entries it received. A response from an older API could omit the worker entirely and still pass. `0281bf0` checks that each required entry exists. The new test supplies a response with the worker missing and expects startup to refuse it.

| Executed in the offline runner | Result |
| --- | --- |
| Startup helper at `b195149` and its existing tests | 2 passed |
| Same helper with only the test changes from `0281bf0` | 1 failed, 2 passed. The expected error was never raised. |
| Corrected helper and tests from `0281bf0` | 3 passed |

![The three recorded outcomes, both commits and the scope warning](assets/walkthrough/startup-regression.jpg)

To reproduce from a checkout with those two commits, first preview the selection.

```sh
python3 scripts/repopilot.py . --base b195149 --head 0281bf0 \
  --include scripts/workspace_smoke.py \
  --include scripts/__init__.py \
  --include apps/api/tests/test_workspace_startup.py \
  --check pytest --title "Reject a ready response without a worker check"
```

Check the preview and add `--send` to import into a trusted local installation. Approve, run and compare the original, then the original with the changed test. This selection used three source files, two of them changed. Two package files and seven other changed paths were outside this review. For this helper the isolated test needs only the Python standard library and the runner’s pytest. The run does not cover the whole commit. The full test suite and live local deployment checks are separate. With both files reviewed, the Git preview reported that the committed checkout already matched the patch.

**Deployment behavior.** The old deployment check used fixed ports. On an alternate port pair it reported two connection failures against unrelated addresses. The revised command passed on both selected installations. Pairing one installation's API with the other one's web app correctly failed. `make dev` picked up real API and web edits and their reversals. Test-file edits no longer reloaded the API after the development mounts were narrowed.

### What happens when the runner stops?

The previous idle runner exceeded a three-second stop deadline and exited with code 137. The replacement exited cleanly in 0.28 seconds in the same local check. To test interruption, a disposable Compose stack ran a pytest case with a 1.4-second delay. I confirmed the pytest process was active and issued a Docker stop with a five-second deadline. The API received one passing test, the runner exited with code zero after 1.87 seconds, and the Unix socket was removed. The stack returned to ready after restart. A longer job can outlive the stop grace period.

The old probe returned success for an empty or malformed body and could disconnect before the server finished writing. The new client checks the full bounded response. After restart 120 probes succeeded with no connection errors logged. [Regression tests](../apps/api/tests/test_sandbox_stop.py) exercise both Unix socket shutdown and unhealthy HTTP 200 responses.

### Browser and public data

- At desktop and phone widths, exercised draft recovery, folder selection, incomplete config warnings, task creation, isolated original and patch checks, status navigation, diff inspection, review notes, MCP setup and local handoff. Tested at 375 CSS pixels, including long file names, nested projects, selection, mixed commands and line notes. Disabling single-key shortcuts survived a reload and still allowed button navigation and Ctrl+K. The shared palette has contrast tests covering light and dark text, counts, placeholders and status badges. These were targeted checks. The final desktop reload preserved both commit IDs and all three test outcomes. An additional attempt to resize this last comparison timed out in the browser controls. The earlier narrow-viewport checks used the same web code. Physical device and assistive technology testing remain open.
- On a public [Flask pull request](https://github.com/pallets/flask/pull/6168), GitHub returned 12 changed files. One missing text patch accounted for 429 of 500 changed lines. A second read using GitHub’s full diff recovered all 429 lines across 30 sections. Refreshing the earlier saved review preserved its test-file selection, two note records and an unrelated viewed mark. At a 375 × 811 CSS-pixel viewport, the scrollable review went from about 80,200 pixels with wrapping to about 15,860 without it. Searching `name = "httpx"` found two sections. On the second, the picker opened at new line 546. The full diff and long-line wrapping remain available. Public data can change. [Review notes](DEVELOPER_RESEARCH.md#where-should-i-start-in-a-multi-file-pull-request).
- A separate disposable checkout had different staged and unstaged versions and a new untracked test. Adding the missing test exposed the bug. Applying the reviewed correction changed only the remaining code and preserved the Git index.

## Read-path measurements

The [benchmark](../scripts/workspace_benchmark.py) generates one repository, 250 indexed file paths, 1,500 chunks with 1,536-dimensional embeddings, 100 tasks, approximately 12 KB of duplicated plan context per task and 1,000 events. Both source revisions ran with the same Python runtime against separate fresh PostgreSQL 16/pgvector databases at their respective migration heads. The harness bypasses HTTP, calls route functions and serializes their return values as compact uncompressed JSON. Each run discards one warm-up and measures seven more calls. Times below are the median of three run medians.

| Read | Original time | Changed time | Original bytes | Changed bytes |
| --- | ---: | ---: | ---: | ---: |
| Repository list, pre-existing index format | 199.3 ms | 26.0 ms | 886 | 1,000 |
| Latest 80 runs | 10.9 ms | 2.3 ms | 30,721 | 30,721 |
| Full issue list, retained for compatibility | 6.1 ms | 6.8 ms | 1,336,083 | 1,338,183 |
| Workspace with repository summaries, counts and the first 40 tasks | unavailable | 8.8 ms | — | 32,987 |

The workspace page carries fewer tasks and omits full plans. The difference in payload is a change in what the first screen requests. The compatibility issue route was slightly slower. Real page time also includes the network, JavaScript, rendering and any secondary reads. No production latency or throughput conclusion follows from these values.

**Long history.** For a second empty stack use `docker compose exec -T api python - --history < scripts/workspace_benchmark.py`. This adds 4,900 completed local reviews for 5,000 tasks and 50,000 events. Run only on disposable data because this case refreshes table statistics. Before postponing proposal detail and avoiding remote CI lookups for local reviews, a local run measured 155.6 ms. The repeated case after optimization measured 44.9 ms with 32,993 bytes. Rechecking after replacing five table-statistics calls in the fixture with one literal `ANALYZE` statement yielded 42.7 ms with the same payload size. The fixture also finds an off-page revision and checks that two aliases count one upstream issue while keeping their own local tasks. Absolute timings varied between runs.

## Boundaries still requiring live proof

The [field tests](FIELD_TESTS.md) include a direct model request, signed-in Codex work and one public GitHub App draft with real CI results. Live Claude inference, authenticated Slack, Linear, Sentry, Jira Cloud and GitLab.com reads, private GitHub access, hosted OAuth callbacks and fresh release CodeQL evidence remain unverified. Inspect [connector permissions](INTEGRATIONS.md), [security boundaries](SECURITY.md) and [release requirements](RELEASE_CHECKLIST.md) before shared deployment.
