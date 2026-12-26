# RepoPilot

[![CI](https://github.com/HarshalRane04/RepoPilot/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/HarshalRane04/RepoPilot/actions/workflows/ci.yml) [![CodeQL](https://github.com/HarshalRane04/RepoPilot/actions/workflows/codeql.yml/badge.svg?branch=main)](https://github.com/HarshalRane04/RepoPilot/actions/workflows/codeql.yml) [![MIT license](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

RepoPilot is a self-hosted workspace for reviewing code from Git and coding agents. Run the same tests on the original code and each proposed fix, compare the diffs side by side, and download the patch you trust. You can also inspect a GitHub pull request without checking out its branch.

[**Watch the demo (2:16)**](https://harshalrane.me/#repopilot) · [Run locally](#run-locally) · [Check your own edit](#check-your-own-edit) · [Connect an agent](#connect-an-agent) · [Review a GitHub PR](#review-a-github-pr) · [Docs](Docs/README.md)

[![Watch the RepoPilot demo. Two Codex fixes pass all 30 tests. Which one would you ship?](Docs/assets/readme/codex-comparison.jpg)](https://harshalrane.me/#repopilot)

**A failed retry should block a release.** Two Codex fixes pass the same 30 tests. Then the CI provider corrects a result from pass to fail. With that case added as test 31, one fix still says `ship`. The other says `hold`. [Inspect both patches and replay the five runs](Docs/examples/deploy-gate/) with Python, pytest and Git.

## Run locally

Install Docker with Compose v2, Git, Make and Python 3.10 or newer. The first build downloads images and packages. The built-in example needs no API key or GitHub account.

```sh
git clone https://github.com/HarshalRane04/RepoPilot.git
cd RepoPilot
make start-local
```

Open [localhost:3001](http://localhost:3001) and try the included pagination bug.

1. Choose **New task → Try a sample → Create plan**. Check the proposed edit to `pagination.py` and the test command.
2. Choose **Approve & run**. RepoPilot works on an isolated copy.
3. Open **Checks → Run on original**. Expect three failures on the original and seven passes on the patch.
4. Open **Changes**, inspect the diff, mark **Viewed file** and choose **Finish local review**. Download the patch if you want to keep it.

[Illustrated walkthrough](Docs/DEMO_SCRIPT.md) · [Setup and troubleshooting](Docs/QUICKSTART.md) · [Service readiness](http://localhost:8000/ready)

Use `make down` to stop the stack and retain its data. Keep the default local owner workspace on loopback. Only run code you trust. Tests and package scripts can execute code.

## Check your own edit

From the RepoPilot directory, preview a trusted Git checkout or a package inside one.

```sh
python3 scripts/repopilot.py /path/to/project --review
```

The preview lists the selected files and suggested checks. Inspect them for missing tests and private data. Add `--send` to import the proposal into your local workspace, then follow the printed link to review it. The import leaves your checkout untouched.

| What you want to check | Selection |
| --- | --- |
| Tracked working changes against `HEAD` | `--review` |
| Only staged changes | `--staged` |
| A branch against its common ancestor with main | `--base main --head my-branch` |
| An edit plus a new, untracked test | `--review --with-untracked tests/test_regression.py` |

Choose **Run with changed tests** when the patch includes a regression test. If the original fails, inspect the assertion to confirm it matches the bug. After review, **Bring back to Git** previews the remaining changes. Writing them requires `--apply`. [Git workflow and limits](Docs/QUICKSTART.md#review-an-existing-git-change)

## Connect an agent

Use Node.js 22.18+ and npm for the optional [MCP connector](Docs/INTEGRATIONS.md#connect-a-coding-tool-to-a-task). It works with coding tools such as Codex and Claude Code.

1. Install it from the RepoPilot root with `npm ci --ignore-scripts --prefix integrations/mcp`.
2. Open **Connect agent** on a task. Choose the files and failure lines to share, and whether the client may propose a patch. Follow the setup instructions for your client.
3. Inspect the proposal before approving a run. If a check fails, **Repair with agent** starts from the failed version and preserves the earlier attempt.

![The Agents comparison view shows five local tasks, with one blocked on a test, three awaiting review and one reviewed.](Docs/assets/readme/agent-runs.png)

**Agents → Compare** shows where each task stopped. Open a row to inspect the command, timings and output. These five runs use local examples. You can also [attach a report from Slack or Linear](Docs/INTEGRATIONS.md#bring-in-the-right-context).

## Review a GitHub PR

Choose **Reviews → Open GitHub PR** and paste a pull request URL. Start with the tests or source, leave private line notes and mark files as viewed. Refresh after a push to see what needs another look. For a failed job, **Checks → Compare with base** helps you see whether the same check was already failing.

![RepoPilot reviewing the Python changes in Flask PR 6168, with source files first and a separate lockfile indicator.](Docs/assets/readme/pull-request.png)

This [public Flask PR](https://github.com/pallets/flask/pull/6168) was opened read-only. RepoPilot records the revision and flags missing or masked patches for review on GitHub. Opening a PR does not run its code or post your notes. [Investigate a failing check](Docs/QUICKSTART.md#investigate-a-github-check)

## What runs where

- **Local workspace** — Docker runs the web app, API, worker, scheduler, database, queue and offline test runner. The built-in planner can replay edits or apply an exact replacement. Generating a new fix requires a connected coding tool or a configured model.
- **Project scope** — Select up to 200 text files, 100 KB per file and 650 KB total. A proposal can change up to five files. The Python and Node runner cannot download missing dependencies. A passing check covers only the selected code and command.
- **External access** — GitHub, report readers and model providers receive data when you use those connections. GitHub writes start disabled. Publishing a draft requires an installation, a reviewed change and separate confirmation. You decide what to merge.

[Security model](Docs/SECURITY.md) · [Integration permissions](Docs/INTEGRATIONS.md) · [Live and simulated field tests](Docs/FIELD_TESTS.md)

## Contribute

Use `make dev` for hot reload. See [Contributing](CONTRIBUTING.md) for tests and setup, [Architecture](Docs/ARCHITECTURE.md) for how a task runs, and [Developer research](Docs/DEVELOPER_RESEARCH.md) for the problems behind the design.

[Documentation](Docs/README.md) · [Roadmap](Docs/ROADMAP.md) · [Report a security issue](SECURITY.md) · [MIT license](LICENSE)
