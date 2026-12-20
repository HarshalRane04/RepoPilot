# Run RepoPilot on your machine

Start with a trusted Python or Node project. Choose a sample, select a folder, review a Git change or open a GitHub PR. The first three use your own Docker stack. Opening a PR reads GitHub.

## Start the workspace

Use this source checkout, Docker with Compose v2, Git, Make and a recent Python 3. Python 3.12 matches the containers. The optional coding-tool connector uses Node.js 22.18+ and npm.

```sh
make start-local
```

The command initializes a private `.env`, builds and starts the services, upgrades the database and checks readiness. The first build needs internet access for packages and images. On success, open [the workspace](http://localhost:3001). The [readiness endpoint](http://localhost:8000/ready) includes the worker. A successful [/health](http://localhost:8000/health) by itself does not prove the queue can run a task.

A **new** installation uses a local owner, the built-in planner, a separate sandbox service, no embedding transfer and disabled GitHub writes. Existing settings and saved credentials take precedence. Check **Settings** before selecting source. Use a trusted machine and leave the bind host on loopback. Any local process with access to the local owner API may have its privileges.

To keep another Compose project separate, choose unused ports **before** starting. Set these values in the same shell for subsequent Make commands. Use a separate checkout for a separate secret store.

```sh
export COMPOSE_PROJECT_NAME=repopilot_second
export REPOPILOT_HOST_WEB_PORT=3012
export REPOPILOT_HOST_API_PORT=8012
make start-local
```

If an older `.env` hard-codes `WEB_APP_URL`, `NEXT_PUBLIC_API_URL` or the GitHub callback address, align those addresses with the ports. Use the same host spelling for web and API. Cookies, origins and browser drafts depend on it.

## Complete one checked change

1. Open **New task** and choose **Try a sample**. The first screen in an empty installation already contains the form. The fixture counts pages incorrectly when the last page is full.
2. Choose **Create plan**. Verify that the only intended file is `pagination.py`. The plan replaces `total // size + 1` with `(total + size - 1) // size`. Inspect the full diff in **Changes**.
3. Choose **Approve & run**. **Approve only** saves the decision for a later run. Watch **Activity** or the **Agents** view. The built-in replacement requires no model call.
4. In **Checks**, inspect the command, working directory, output and scan for this patch. Choose **Run on original**. The original should fail three tests and pass four. The patch should pass all seven. An infrastructure error or a missing dependency is a different problem from an assertion failure.
5. In **Changes**, inspect and mark the file **Viewed file**. Choose **Finish local review**. Use **Download patch** and **Original source** for a portable copy. The original stays unchanged. **Prepare update** shows exactly what you can copy to a thread or review.

## Investigate a bug before editing

Open **Import code → Choose folder**. The picker uses paths and file sizes before opening files. Filter by package, path or kind. **Only matches** replaces the selection, **Add matches** extends it and **Remove matches** subtracts it. Review **Selected** before choosing **Preview**. Hidden paths, likely credential filenames, dependencies, generated output and unsupported formats are filtered. Check the exclusion count. Inspect the preview for private information and confirm that you trust the code before importing.

- A folder preserves paths under its root. Selecting individual files flattens paths. Use the Git helper if you need paths rooted at a larger checkout.
- A snapshot holds at most 200 UTF-8 files, 100,000 bytes each, 650,000 bytes total. Include the runtime code, tests, fixtures and package configuration for the checks you want to run. A proposal can supply up to five edited or added files.
- Keep the nearest package or test configuration. For example, a nested `pytest.ini` can change test discovery. Omitting it can cause a different set of tests to pass at the repository root. If a configuration was excluded, return to the picker and restore it before importing. Confirm the directory, collected tests and assertion in **Checks**.
- The runner is offline. Prefer a small project that works with its installed tools. It cannot fetch missing packages. An npm script runs project code. Treat its input and output as untrusted. See the [runner image](../services/sandbox_runner/Dockerfile) and [security model](SECURITY.md).
- Supported review choices are `pytest`, `python -m pytest`, `ruff check .`, `mypy .`, `npm test`, `npm run lint` and `npm run typecheck`. Choose a script the package actually defines. The server resolves the nearest project directory and rejects edits spanning projects.

Start a task against the snapshot. Include what happened, what you expected and one check. Use **Context** to inspect relevant snippets. In built-in mode a free-form report can yield **Needs edits**. When a waiting plan has one supported command and policy allows it, a local owner can choose **Run original check**. This authorizes only that command against a disposable original copy. Inspect the first failing line, then **Edit files**, **Revise** with a precise replacement or [connect a coding tool](INTEGRATIONS.md).

A replacement example for the sample project is

```text
Modify `pagination.py` only. Replace `total // size + 1` with `(total + size - 1) // size` in `pagination.py`.
Validate with pytest.
```

**Review edits** creates another plan version. Approve the replacement separately. When the task, source identity, snapshot, command and working directory match, **Checks** reuses the earlier original result for comparison. It never counts as a passing patch check. Look at **Attempts** for earlier work.

## Review an existing Git change

Run these commands from the RepoPilot directory. Replace `/path/to/project` with a Git checkout or a nested package. Paths in the patch remain relative to the Git root.

```sh
python3 scripts/repopilot.py /path/to/project --projects
python3 scripts/repopilot.py /path/to/project --review
python3 scripts/repopilot.py /path/to/project --staged
python3 scripts/repopilot.py /path/to/project --base main --head feature
```

| Mode | What will be packaged |
| --- | --- |
| No review flag | Selected files at HEAD. |
| `--review` | Tracked working tree compared with HEAD. Use `--with-untracked tests/test_boundary.py` for a named, non-ignored addition. Repeat to include another. |
| `--staged` | Git index compared with HEAD. Later edits on disk stay out. |
| `--base main` | Committed changes from the unique merge base to HEAD or the specified `--head`. Both refs must exist locally. The helper never fetches them. |

Preview first. No checkout is uploaded by default. Use repeatable `--include` and `--exclude` globs relative to the supplied folder. Quote the globs. Matching is case-sensitive, `*` can span subdirectories and exclusions win. The preview calls out changes outside the selection. Use `--check` to choose the checks and `--title` to name the review. Deletions, mode changes, renames and symlinks cannot be replayed by this importer.

```sh
python3 scripts/repopilot.py /path/to/project --review --include '*.py' --include 'pyproject.toml' --exclude 'generated/*' --check pytest
```

### Check both sides of a mixed change

A Git review suggests `pytest` for Python edits and `npm test` for JavaScript or TypeScript edits. For a mixed change under one project root, inspect both scripts before approving. Override the suggestions with up to three distinct `--check` options, in execution order. The same controls appear in the file editor. `pytest` and `python -m pytest` are the same check.

```sh
python3 scripts/repopilot.py /path/to/project --review --check "npm test" --check pytest
```

Review the matching npm commands, including lifecycle scripts such as `pretest` and `posttest`, in the preview and approval screen. Treat every script, test and configuration file as code. If a script is missing or points at a tool outside the runner, choose another check or use project CI.

The first failed or blocked check stops the run. Remaining checks stay visibly unrun. Recognized empty or fully skipped test summaries can block review even when the process exited successfully. Inspect the raw output and test count. Some tools report no count or have custom output that RepoPilot cannot interpret. Add a real test, restore the expected configuration or correct the selected commands and submit a new version. Comparing a changed test to the original is available only for a matching test command.

### Send a reviewed selection

After inspecting the preview, repeat that exact command with **one** of these suffixes.

- `--send` imports trusted source to the loopback API. With alternate ports add `--port 8012 --web-port 3012`. Open the printed link.
- `--output /private/path/review.json` writes a new private file. Use **Import code → Choose JSON export**. Keep the file out of version control and delete it when done.

In **Changes**, check the source scope and diff. After approval use **Run on original** in **Checks** to compare failures. For a mixed implementation and recognized test-file change, **Run with changed tests** applies only those tests to the original implementation. A failure on that copy can show the test exercises the intended bug. Check the assertion before drawing that conclusion. For a failed local patch, **Fix this patch** opens the captured edits, with links to relevant lines. A correction requires fresh approval and checks.

### Keep track of several attempts

Use **Agents → Focus** to match the repository, short revision and edit origin. Two checkouts can each have their own T-1. The file summary changes from planned to proposed to recorded as evidence arrives. Open **Compare** for stage-by-stage progress. Open the individual run for the exact check, output and files. A completed worker step alone does not prove tests passed. A saved view remembers a filter in the current browser.

### Navigate a review

Use `J` and `K` to move through files, `V` to toggle the viewed mark for the entire file and `]` and `[` to move between sections of a multi-section diff. The first view contains the full diff. **Search sections** filters by literal text in the heading, context or changed lines. Enter and Shift+Enter cycle through matches. Escape returns to the full diff. While focused on a section, notes retain their original or new line number. **Wrap long lines** restores wrapping for unusually long URLs and lockfile entries. **Raw** shows all available patch text.

Open **Shortcuts** in the sidebar to disable single-key shortcuts for this browser. Ctrl+K or ⌘K still opens search. Buttons and menus work independently of these shortcuts.

### Take the change back to your checkout

Finish the local review first. On a supported Git export open **Bring back to Git**. Copy the preview command and supply the Git root. It contains the run ID and full patch hash. Review the remaining paths before adding `--apply` or `--output correction.diff`. Applying updates files without staging or committing them. Matching files are skipped. If an unexpected edit or base change is detected, compare the files and re-import the current state. Do not force the patch onto other work.

For a clean Git copy at the exact base, save the downloaded patch outside it. From the Git root, run `git apply --check --verbose ../change.diff` with the actual filename. Confirm every expected file is listed. Apply only after inspection. A full patch may already be present in the working tree you exported.

## Stop, restart or upgrade

```sh
docker compose ps
make down
make start-local
```

`make down` retains named volumes. Back up Postgres, artifacts, repository data, `.env` and the matching `.local/repopilot-secrets` store and key before upgrading. Protect the key separately from backups of encrypted values. Update all services together. Use `make dev` for source mounts and hot reload while developing RepoPilot. The normal startup uses built images.

| Symptom | Action |
| --- | --- |
| Database rejects the password | A [Compose project name](https://docs.docker.com/compose/how-tos/project-name/) can refer to existing storage. [The Postgres image](https://github.com/docker-library/docs/blob/master/postgres/README.md) initializes credentials only against an empty data directory. Restore the original checkout, configuration and secrets. Preserve the volume. Choose a separate project for a new stack. |
| Page opens but tasks stay queued | Check `/ready` and `docker compose ps`. Inspect `docker compose logs --tail 80 worker api` locally. Rebuild API, worker and web together with `make start-local` if their versions differ. |
| Local import unavailable | Check local owner access, the isolated sandbox, `GITHUB_WRITES_ENABLED=false` and `EMBEDDING_SOURCE_TRANSFER_ENABLED=false`. |
| No runnable edit | A provider-free plan needs a supplied change or one exact replacement. Check the command and scope first. Escalated changes require a narrower plan or separate manual handling. |
| Local tests cannot import a dependency | Recheck the working directory and selected files. Use a self-contained check, a provisioned runner image or your normal CI. A missing dependency does not verify behavior. |
| Readiness for production is blocked | Live credentials and stronger operating controls are separate from local service health. Follow the [deployment guide](DEPLOYMENT_GUIDE.md) and [release checklist](RELEASE_CHECKLIST.md). |

See [integrations](INTEGRATIONS.md), [operations](RUNBOOK.md) and [verification](VERIFICATION.md) for the other paths.
