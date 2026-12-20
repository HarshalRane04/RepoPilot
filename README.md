# RepoPilot

[![CI](https://github.com/HarshalRane04/RepoPilot/actions/workflows/ci.yml/badge.svg)](https://github.com/HarshalRane04/RepoPilot/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

**Check a change before you trust it.** RepoPilot is a self-hosted workspace for reviewing work from your editor, a coding agent or a GitHub pull request. On a trusted local project you can run the same check on the original, on a proposed patch and, when a test changed, on the original with just the new tests. Open the failure, inspect the exact diff and bring the reviewed edit back to Git.

![RepoPilot showing a failed original test, a passing patch and the remaining review work](Docs/assets/readme/compare.jpg)

*A local example charged $5 when shipping should be free. A local MCP client proposed a one-line fix. The same four tests ran on both versions. FEE-50 is an example Linear reference.*

[Field tests on boltons, python-semver and RepoPilot](Docs/FIELD_TESTS.md) · [Reproduce a startup regression](Docs/VERIFICATION.md#repopilot-reviewed-its-own-startup-fix)

## Start locally

From this checkout with Docker Compose v2, Git, Make and Python 3.10+ installed, run

```sh
make start-local
```

Open [RepoPilot](http://localhost:3001). Choose **New task → Try a sample → Create plan**. Inspect the proposed change to `pagination.py` and choose **Approve & run**. In **Checks**, choose **Run on original**. The sample exercises the real queue, worker, sandbox and database. Expect three failures on the original and seven passes on the patch.

A fresh local stack requires no API key or GitHub installation. Keep it on loopback. Local owner access assumes a trusted machine. Use **only code you trust**. Tests and package scripts can run code. [Setup, upgrade and troubleshooting](Docs/QUICKSTART.md) · [Security boundaries](Docs/SECURITY.md)

## Start from the work you already have

| I have… | Start here |
| --- | --- |
| An edit in my working tree | Preview the Git selection below. Choose the working tree, staged files or a committed range. |
| A failing test that I haven’t committed | Preview `--worktree --with-untracked tests/test_regression.py`. Attach a report, name the file to fix and use **Run original check**. |
| A patch that still fails | In **Checks**, use **Fix this patch** or **Repair with agent**. Share only the selected lines and planned files. Review the whole correction before running it. |
| A feature request for a coding agent | Use **Connect agent** for one task. Choose the brief, optional failure lines, planned files and whether the tool can return a proposal. Approval stays in RepoPilot. |
| Several runs in flight | Open **Agents** to focus on a run or compare stages, current commands, blockers and elapsed time. Save the filter you use each morning. |
| An existing GitHub pull request | Paste its URL into **New task**. Review files, check results and notes at a recorded revision. Refresh to see what needs another look. Compare a failing job with its base and [record what you reproduced](Docs/QUICKSTART.md#investigate-a-github-check). GitHub access stays read-only for this workflow. |

![The Agents workspace showing stage timings, current activity and the next action](Docs/assets/readme/agents.jpg)

### Check your own edit

From the RepoPilot directory, replace `/path/to/project` with a trusted Git checkout or package folder.

```sh
python3 scripts/repopilot.py /path/to/project --projects
python3 scripts/repopilot.py /path/to/project --review
```

The preview lists files and suggested checks without uploading code. Mixed Python and JavaScript edits can run both suites. To choose an explicit order, repeat `--check`, for example `--check pytest --check "npm test"`. Review the selection before adding `--send` to import into the local API. Alternatively, save a private export outside the repository with `--output /path/to/new-file.json` and choose **Import code → Choose JSON export**. Importing a proposal never approves it.

Review the changed files, run the check and inspect the scan. Mark each inspected file **Viewed file** and choose **Finish local review**. **Bring back to Git** provides a preview command for a Git export. It accounts for edits already in your checkout. File updates require an explicit `--apply`.

[Checkout examples and limits](Docs/QUICKSTART.md#review-an-existing-git-change) · [Slack, Linear, GitHub, Codex, Claude Code, Cursor and VS Code](Docs/INTEGRATIONS.md)

### Reproduce a bug with a coding tool

1. Start with the failing code and test in one snapshot. Use **Only modify** followed by an exact repository-relative path and specify a check, for example `Only modify src/semver/version.py. Validate with python -m pytest.`
2. Run the original check. If fixture setup fails, inspect the selected files and use **Try another snapshot** after importing a better selection.
3. Open **Connect agent**. Choose a CLI, review which data to share, and use **Test connection and sign-in**. For a one-time proposal, opt in to the brief, files and proposal, then choose a model available in the CLI.
4. Follow the session in **Agents**. Inspect the cumulative change and approve the check in RepoPilot. A passing check covers only the selected test scope. Use **Edit patch** to address a review finding, even after a green run.

See [report readers and agent permissions](Docs/INTEGRATIONS.md) and [review a checkout against a connected GitHub repository](Docs/GITHUB_APP_SETUP.md#review-a-checkout-on-an-indexed-repository).

## Review an existing pull request

Choose **Reviews → Open GitHub PR**, paste a GitHub pull request URL and choose a file order. Try **Tests first** to see the new behavior, then inspect source and checks. View the full diff or move between sections with `[` and `]`. Search by text to narrow a large change. Add private notes to either side of a line. RepoPilot tries to recover missing text from GitHub’s full diff at the same revision. Review any remaining gaps and masked lines on GitHub.

If a check fails, open **Checks → Compare with base**. Inspect both dates and the failed step when available. **Draft task** carries the evidence into a trusted snapshot of the PR head. You can [read the commit from a local clone](Docs/QUICKSTART.md#investigate-a-github-check) while keeping your current branch and edits.

Open **Shortcuts** in the sidebar to review the key bindings or turn single-key shortcuts off.

![Flask review with a recovered lockfile diff and notes on both sides of the test change](Docs/assets/readme/review.jpg)

## What runs where

- The built-in planner can apply an exact replacement or replay supplied edits. Free-form requests can identify candidate files and require a concrete change. Configure a supported model for generated edits, or keep using your existing coding tool.
- Local imports support 200 text files, 100 KB each, 650 KB total and up to five changed files per proposal. The isolated runner includes Python and Node tooling and has no network for dependency downloads. A green result covers the selected files and commands.
- Local reviews stay local. Publishing a draft to GitHub requires a configured installation, write mode, a reviewed patch and a separate confirmation. RepoPilot never merges for you.
- Provider-backed planning, GitHub requests and optional private report reads have separate data boundaries. Review [integrations](Docs/INTEGRATIONS.md) before connecting accounts.

## Develop and verify

```sh
make dev
make api-lint api-test
make web-typecheck web-test web-build
make connector-test
```

For a disposable installation use `make workspace-smoke` and `make connector-smoke` after starting the services and installing the connector dependencies. They create synthetic work and execute isolated checks. `make down` stops the stack and retains named volumes.

[Verification results](Docs/VERIFICATION.md) · [Documentation](Docs/README.md) · [Developer research and product decisions](Docs/DEVELOPER_RESEARCH.md) · [Linear analysis](Docs/LINEAR_AND_CONNECTORS.md) · [Contributing](CONTRIBUTING.md) · [MIT license](LICENSE)
