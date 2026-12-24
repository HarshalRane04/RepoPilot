# Field tests on real projects

20 December 2026 UTC · Local source build · Real model calls and one public draft

The working question was whether a developer could start with a failing report, try a small change from a coding tool, see exactly what failed and get a reviewed patch back without losing local work. The exercises used historical public revisions with reproducible regressions. No change was sent to boltons or python-semver.

## Reproducing four bugs

Each row used a disposable Git checkout. The starting snapshot included the regression test. In the table, a failure count refers to the original implementation with that test present. Each correction changed one source file. The checks ran in RepoPilot’s offline runner, followed by a separate comparison on much larger copies of the original repositories.

| Report and starting revision | Source of the change | Selected tests in RepoPilot | Wider run with the same regression |
| --- | --- | --- | --- |
| [boltons #500](https://github.com/mahmoud/boltons/issues/500) · [59bd0fb](https://github.com/mahmoud/boltons/tree/59bd0fbc60352f5fe1ca96b758f363fb67729a66) | Codex clamped an invalid end-of-month date. Three new tests covered leap years, reverse steps and year increments. | 3 failed, 13 passed → 16 passed | 3 failed, 734 passed → 737 passed |
| [boltons #505](https://github.com/mahmoud/boltons/issues/505) · [2061906](https://github.com/mahmoud/boltons/tree/2061906940c5630f459c22fb18d1165113361fa7) | GPT-5.4 nano called the descriptor on `type` when traversing subclasses. [Regression source](https://github.com/mahmoud/boltons/commit/f898d8f81aa85a3a7c3b187b5d45b329bc471a72). | 1 failed, 3 passed → 4 passed | 1 failed, 710 passed → 711 passed |
| [python-semver #529](https://github.com/python-semver/python-semver/issues/529) · [72aba3e](https://github.com/python-semver/python-semver/tree/72aba3e5f24239a1e7e6494d4a0845c59e33559e) | Codex rejected slices containing undefined version components. [Regression source](https://github.com/python-semver/python-semver/commit/011d37aced80bd24b6744717132b0126aa537967). | 7 failed, 53 passed → 60 passed | 7 failed, 693 passed → 700 passed |
| [python-semver #531](https://github.com/python-semver/python-semver/issues/531) · [72734e6](https://github.com/python-semver/python-semver/tree/72734e6af3e0b30ce131e5e9147af342d7f9b462) | Two Codex proposals and a manual edit preserved conversion behavior and caught negative fractions. [Regression source](https://github.com/python-semver/python-semver/commit/0358e494c8ce847b5ca2864fd796ae81a7b499de). | 16 failed, 127 passed → 143 passed | 16 failed, 652 passed → 668 passed |

**Scope of the wider runs.** The saved patches were applied to separate copies of each base with the same test edits. The harness verified that the source file actually changed. All four reviewed source files returned through the checkout helper matched their independently patched copies byte for byte. Tests ran without a network in disposable Linux arm64 containers on Python 3.12 and pytest 9.1.1. The boltons runs used `python -m pytest --doctest-modules boltons tests`. The python-semver runs used the project’s `.pytest.ini`, including docs and coverage with pytest-cov 7.1.0. Without the optional backend, the patched suites passed 699 and 667 tests with one skip each. Installing `fast-semver-rs-backend==0.1.1` during image construction resolved both skips. Each run still emitted 34 warnings. These figures describe the same revisions under different conditions and should not be added together. They cover one platform and interpreter.

## What changed after using the product

### The wrong starting files can make a patch look better than it is

For #529, 48 original tests passed before the failing cases were introduced. Running the added tests against the original exposed seven failures. The new checkout mode can carry a modified test or specifically named untracked regression into the starting snapshot. The separate review workflow keeps a proposed test in the diff and can run that test on the old implementation.

For #531 the first import missed `tests/conftest.py`. Pytest produced three setup errors alongside 16 failures and 124 passes. A long list of related failures obscured the missing fixture. The output now retains setup diagnostics and the end of the test report. The picked files can be corrected and the request reused through **Try another snapshot**.

The fixture required two symlinked helpers. `--git-link` now supports selected, tracked, in-tree file links backed by the corresponding Git blobs. The helper copies and their targets are read-only in RepoPilot. The corrected selection contained 14 files and omitted project configuration. A follow-up change counts hidden `.pytest.ini` files in the omission warning. The 143 selected tests and the independent configured suite answer different questions.

### A repair needs the version that actually failed

The first #531 correction fixed the original negative fractions, but four tests covering non-finite inputs still failed. Under **Checks → Repair with agent** the operator previewed four diagnostic lines and selected the failed copy of the planned file. A one-time Codex session read the selected lines and returned a new cumulative patch. The first attempt remained available. Access tied to the old failure expired. The new proposal needed a fresh approval and passed all 143 tests.

A further probe with a stateful `__int__` showed that this green version performed the conversion twice. An edit through **Edit patch** converted each input once before comparing signs. The final version returned `7.0.0` with one conversion, passed the selected checks again and cleared the workspace scan.

I also replayed all four attempts on the full historical copy, with the optional backend installed. The same 668-test suite recorded 16, four, zero and zero failures respectively. An independent counter returned 7 on its first conversion and 8 on its second. Passing it to major, minor and patch in separate calls produced `8.0.0`, `0.8.0` and `0.0.8` on v3. The v4 edit produced `7.0.0`, `0.7.0` and `0.0.7`. The counter check ran separately from the 668 tests.

**Finish local review** and `--receive` brought the result back to the disposable checkout. A second application found nothing left to change. The Git index, untracked test, links and targets were preserved. A separate checkout drift test refused to overwrite a new local edit.

### Rechecking a revision should not require re-reading the whole patch

After the v4 edit on #531, history called the passing v3 run stopped. Switching attempts always opened Activity. The product now identifies a superseded patch separately from a run stopped by its operator. Switching attempts keeps the selected tab.

**Changes → Compare attempts** reconstructed the two file trees from verified records on the same snapshot. The browser showed the failed v2 and passing v4 results side by side. The v2 link led to four failures and 139 passes. Back and reload restored the selected comparison, with both run IDs in its local link. The v3 to v4 view isolated the manual correction between two passing attempts. File review, notes and approval still belong to each full patch. The comparison fit 390 px and 820 px layouts without horizontal page scrolling.

### Short edits reduced retries and made the result inspectable

On an earlier metaclass attempt the model spent 21,636 implementation tokens and produced a malformed diff. A full-file retry dropped documentation. Switching to numbered line replacements produced a tested patch in 4,537 implementation tokens on the next attempt. These were different attempts on the same problem. The token difference is specific to these attempts.

A separate direct OpenAI run on #505 used `gpt-5.4-nano` at low effort. It consumed 847 input and 280 output tokens in triage and 3,000 input and 454 output tokens in implementation, 4,581 total. No price was returned. The app distinguishes missing prices from reported zeroes. Removing a saved provider key returns planning to local mode.

## One public draft

[RepoPilot PR #30](https://github.com/HarshalRane04/RepoPilot/pull/30) exercises a verified change against the public base `7c6b620`. The policy omitted planned test files from risk and file counts. Two of three focused tests failed before the correction. All three and the public checkout’s 357 API tests passed after it. The initial draft contained only the policy change and its tests. The results below describe that revision.

The GitHub App listed the installed repository, connected it and acquired 308 indexed files. The checkout helper sent the selected change against that revision. After review and explicit publication, GitHub returned [commit 1955c11](https://github.com/HarshalRane04/RepoPilot/commit/1955c11f28d27cbf622e7291bcf1b4875d85a187). The draft stayed open and unmerged. Eight of nine observed check runs passed. [Scanner posture](https://github.com/HarshalRane04/RepoPilot/actions/runs/50652726769/job/156297708332) failed in the dependency audits. The App did not have full commit-status visibility. Incomplete results cannot establish success.

### A green base can be months older than the failure

The public reader found the same head, eight passing checks and one failure. Of the nine head checks, six could be paired with a unique base result. Two analysis jobs had multiple possible matches. One check had none. [The base scanner](https://github.com/HarshalRane04/RepoPilot/actions/runs/29857215011/job/88724428557) passed on 21 July 2026 at 18:27 UTC. [The draft run](https://github.com/HarshalRane04/RepoPilot/actions/runs/50652726769/job/156297708332) failed on 20 December at 16:51 UTC in **Capture scanner posture and versions**.

I exported the Git trees of `7c6b620` and `1955c11` and reran the scanner on both on 20 December with identical dependency inputs. Semgrep passed on both. pip-audit and npm audit failed on both. This reproduces a problem on the base under the current conditions. It does not establish what the hosted runner saw in July.

The first check handoff lost its source URL and asked for more details. A later one suggested pytest for a scanner job because it found a Python file. Running it against six selected files collected zero tests and blocked. The updated handoff preserves the exact check link, the failed step and both dates when available. `--commit` selected the six files from the draft without switching branches or using the checkout’s older local edits. **Investigate first** leaves the local command empty. **Revise** can remove a command from an earlier plan. Its original zero-test output remained available read-only after revision. **Record finding** moved the investigation to Done without creating a patch, changing the CI badge, granting approval or starting a worker. The check and the finding linked back to each other.

A separate four-file dependency update was tested locally against that draft head. Semgrep, pip-audit and npm audit passed there, along with 357 API tests, 20 web tests, TypeScript and the production build. That public-base web build needed network access for fonts. The dependency change was subsequently [pushed to the same draft](https://github.com/HarshalRane04/RepoPilot/commit/819c39a45a678f6ec8a33effe3cef5a45fb2dc45) before integrating the rest of the workspace.

On the [combined revision](https://github.com/HarshalRane04/RepoPilot/commit/8362b3d63f709b197d997db1b49baab2195a3503), [all six CI jobs passed](https://github.com/HarshalRane04/RepoPilot/actions/runs/50685645804), including the dependency audits. Both [CodeQL analysis jobs](https://github.com/HarshalRane04/RepoPilot/actions/runs/50685645600) finished successfully, yet GitHub’s separate code scanning check reported 19 new findings. This is another reason to check the complete set of results for the exact revision. [PR checks](https://github.com/HarshalRane04/RepoPilot/pull/30/checks) show the latest run.

### Reviewing the combined draft

Opening [revision 6d78324](https://github.com/HarshalRane04/RepoPilot/commit/6d783248d245c4434c1d8015997942ce96d56e24) in the public PR reader returned HTTP 413. The 336 changed files exceeded the 300-file limit, which also blocked requests for CI status alone. The updated reader loaded all 336 file entries in four pages. It displayed 1,999,617 bytes of patch text after masking, flagged 41 files without an inline patch and identified 32 masked patches. A file entry alone does not establish complete review. Check-only requests now skip the file download and its limit. The [integration guide](INTEGRATIONS.md) describes the bounds.

## Connector evidence

| Surface | Exercised | Remaining boundary |
| --- | --- | --- |
| Codex CLI 0.145.0 | Real MCP proposals and a repair using `gpt-5.6-luna` with an existing signed-in account. The CLI had read-only execution and no shell access for these requests. | The direct key’s billing mode rejected Codex CLI use. A successful call from the app to OpenAI did not establish CLI account access. |
| Claude Code 2.1.90 | The installed client connected to the local server. A Haiku request stopped at sign-in. The real CLI completed two proposal rounds against a scripted local gateway. | No live Claude-generated change or model comparison. |
| GitHub | Public reads, installation discovery, selected repository access, an App issue read, a draft write and refresh against the published head. | Private installations, hosted OAuth and complete status permissions remain unverified. |
| GitLab.com and Jira Cloud | Live public work item and issue previews, including Jira FRGE-1007. | Credentialed reads used controlled responses. |
| Slack, Linear and Sentry | Link validation, scoped reader behavior, response filtering and failure handling with test data. | No authorized live workspace or Sentry issue was available. No posts or status updates. |
| Cursor, VS Code and other MCP clients | Generated configuration and local SDK transport. | No end-user editor sessions verified. |

### What the Claude test proves

An isolated Claude Code process used Anthropic’s [gateway configuration](https://code.claude.com/docs/en/llm-gateway) and [streaming protocol](https://platform.claude.com/docs/en/build-with-claude/streaming). A loopback test server supplied predetermined tool calls and edits. On boltons #505 the CLI read the selected failure and source lines, proposed a patch and stopped for approval. The first patch still had one failing test. The repair reused the failed copy and required approval again. All four tests and the scan passed on the second patch. The CLI, MCP exchange, worker and checks were real. The local script chose the edits. These results do not measure Claude’s coding ability.

A repeatable version uses a small synthetic fixture through `make connector-claude-smoke`. The connection checker now tests the smaller one-time tool list, verifies the exact failure selection without returning log text and reports CLI login separately. A changed selection was rejected before creating a coding session.

### Scope of the report-reader tests

A disposable API routed outbound report reads into controlled responses. In the browser I checked a Linear link, trimmed an excerpt, reloaded it, replaced the link with a Slack reply and appended just the selected text. The original title and text survived. The reader omitted the parent and attachments. Another Slack workspace could not reuse the credential. Same-workspace reuse worked for both readers. After disconnect and reload both showed that a key was required.

A follow-up test supplied a group DM with a channel-shaped identifier. The earlier reader went directly to history or replies after checking the workspace. It also logged the channel ID and timestamp through HTTPX. The reader now checks [conversation type](https://docs.slack.dev/reference/methods/conversations.info/) before requesting any text, rejects uncertain metadata and filters ordinary outbound request URLs out of the API logs. Tests cover both modern and legacy IDs, one missing scope and an unrelated message at a different timestamp. These are controlled responses. Access to a live Slack workspace remains unverified.

I exercised the same save, reuse and removal cycle through the API for GitLab, Jira and Sentry. Sentry included the summary and event count and excluded the event body. These checks used synthetic credentials. The API showed all five saved readers disconnected at the end. See the [Slack reply API](https://docs.slack.dev/reference/methods/conversations.replies/) and [Linear GraphQL documentation](https://linear.app/developers/graphql) for live account requirements.

## Local verification after the field fixes

| Test | Result |
| --- | --- |
| `make api-test api-lint ui-truth-guard` | 1,039 API and service tests passed, Ruff and UI copy checks passed. |
| `make web-test web-typecheck web-build` | 102 logic tests, 11 DOM tests, TypeScript and the production build passed. |
| `make connector-test` | 14 connector protocol and native-client tests passed. |
| Disposable Compose stack | All seven service checks, migration round trip, six local workflows, connector and installed Claude CLI smoke tests passed. The six workflows took 13.7 seconds in the first field run and 12.8 seconds after the Slack changes. Both exclude build and startup. |
| Scripted model transport | Success, refused scope expansion, repair, cancellation and provider outage passed. A linked check investigation made zero model calls. Its repeated save returned the same note. Changing the note, approving or executing the completed attempt was refused. |

The same synthetic benchmark as [the initial measurements](VERIFICATION.md) returned 33,031 bytes for the workspace and 1,338,183 bytes for the full issues endpoint with 100 tasks. Both median in-process times rounded to 7.7 ms across seven samples. The workspace fetches a summary page, while the full issues endpoint includes detailed plans. This measures initial payload size. No claim about production latency follows from it.

Use the [quickstart](QUICKSTART.md) to reproduce a local task and [integration guide](INTEGRATIONS.md) for data-sharing controls. See [verification](VERIFICATION.md) for the clean-stack commands and the previous measurement baseline.
