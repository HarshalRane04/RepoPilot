# GitHub App Setup

Use a GitHub App for installed repository access, signed events and optional draft publication. **Public PR review** and the [local workflow](QUICKSTART.md) do not require one. OAuth signs a person in and discovers repositories. The installation has a separate identity and permissions.

## Create The App

1. Open GitHub Developer Settings and create a new GitHub App.
2. Forward **only** `POST /webhooks/github` from a public HTTPS endpoint to the webhook route. Never expose a development header-authenticated API.
3. Set the webhook secret to the same value as `GITHUB_WEBHOOK_SECRET`.
4. Generate and download a private key for GitHub App token signing.
5. Create an OAuth App or configure the GitHub App's user authorization callback for dashboard login.

## Minimum Local Permissions

Start with a selected disposable repository. Follow [GitHub’s app permissions guide](https://docs.github.com/en/apps/creating-github-apps/registering-a-github-app/choosing-permissions-for-a-github-app) and enable only operations you intend to exercise.

| Operation | Repository access |
| --- | --- |
| Read repository identity, issues and code | Metadata, Issues and Contents read access |
| Inspect pull requests and CI | Pull requests, Checks and Commit statuses read access. Add Actions read access for workflow data when needed. |
| Create a branch, commit and draft PR | Contents and Pull requests write access on the selected target |
| Post an issue comment | Issue write access on the selected target |

Select the events the installation should receive. The issue flow accepts issues and issue comments. For CI include workflow runs, check runs and check suites as applicable. A received event can be ignored if it does not identify an eligible repository, command, pull request or trusted revision.

## Local Environment And Runtime Secrets

Use `.env` for local service wiring and non-secret defaults. Store live GitHub, OAuth, model, and session secrets through the dashboard Settings screen or RepoPilot's encrypted runtime secret store. Do not commit live credentials and do not paste them into public issues, PR comments, screenshots, or logs.

For local Compose, the encrypted store lives under `.local/repopilot-secrets/` and is mounted into the API, worker, and beat containers at `/home/appuser/.repopilot`. The helper below prompts with hidden input for secret values and writes encrypted values locally:

```bash
make configure-runtime-secrets
```

The dashboard Settings screen writes to the same store. Use GitHub Actions repository secrets only for GitHub-hosted workflows that need provider keys, such as provider eval workflows.

Leave the generated signing secrets in place for development. For a local OAuth client at the default ports, use `http://localhost:8000/auth/github/callback` as the registered callback and `http://localhost:3001` as the web application. Check the actual mapped ports. Keep `GITHUB_WRITES_ENABLED=false` while verifying read access. Use a trusted private instance for credential entry.

Save these values through Settings or `make configure-runtime-secrets` before live smoke tests:

- `GITHUB_APP_ID`
- `GITHUB_INSTALLATION_ID`
- `GITHUB_APP_PRIVATE_KEY` or `GITHUB_PRIVATE_KEY_PATH`
- `GITHUB_WEBHOOK_SECRET`
- `GITHUB_CLIENT_ID`
- `GITHUB_CLIENT_SECRET`
- `SESSION_SECRET_KEY`
- `MODEL_PROVIDER`
- `MODEL_NAME`
- `MODEL_API_KEY`

Open the status control in RepoPilot and inspect the authenticated `GET /settings/readiness` response for more detail. Do not paste secret values, state cookies or installation tokens into support logs.

The readiness response now reports `github_mode`:

- `missing_credentials`: GitHub App credentials are absent.
- `credentials_present_installation_missing`: app key material exists but no installation ID is configured.
- `credentials_unverified`: credentials and installation ID are present, but no installation-token verification has passed.
- `read_only_verified`: RepoPilot created an installation token successfully; read-only GitHub operations can be smoke tested.
- `write_enabled_unverified`: `GITHUB_WRITES_ENABLED=true` is set, but no branch/commit/draft-PR smoke marker exists.
- `write_enabled_verified`: write mode is enabled and a write-smoke verification marker exists.

Keep `GITHUB_WRITES_ENABLED=false` until `github_mode=read_only_verified` and you have tested the app on a disposable demo repository. Do not claim production write readiness until the branch/commit/draft-PR smoke test has succeeded.

## Review a checkout on an indexed repository

Use this when the destination is a connected GitHub project and the change already exists in a developer’s checkout. A local snapshot has no GitHub write destination. Select a trusted repository and read the diff before executing any command.

1. In the local owner workspace, configure the App and installation in **Settings → GitHub**. Open **Repositories → Add from GitHub**. Select an available repository and choose **Connect**. Review the selected repository’s visibility and default branch.
2. Choose **Fetch & index**. Compare the indexed commit with `git rev-parse HEAD` for a working tree or staged review. For a committed range, compare the base revision instead.
3. Choose **Review checkout**. Use the repository ID and ports shown in the app. The example below assumes the default ports and a new, untracked Python test.

```sh
python3 scripts/repopilot.py /path/to/checkout --against REPOSITORY_UUID \
  --review --with-untracked tests/test_regression.py --changed-tests
```

Inspect the preview before repeating it with `--send`. The helper submits the reviewed file contents, hashes for originals and proposal metadata. The server verifies the installation, source acquisition record, revision and original file hashes against its own checkout. The response opens a waiting plan. Submission does not run a test, create a branch or push code.

Use `--changed-tests` for a Python-only patch when the new or modified tests should run from the repository root. RepoPilot derives literal paths for `python -m pytest` from the selected files. Omit the flag to use a project check. Passing focused tests leaves other coverage unknown. Use `--staged` or `--base REF --head REF` instead of `--review` for staged or committed changes. `--worktree` and `--git-link` belong to local snapshots.

After a separately confirmed publication, open **Checks → Refresh GitHub checks**. The App reads the published head and checks that the PR still points at it. Missing status permissions can leave the check-run list visible with a warning. Inspect partial results on GitHub. A changed head, missing results or an incomplete read cannot establish success. See [the public draft exercise](FIELD_TESTS.md#one-public-draft).

## Verify each path separately

1. **Start locally.** Use `make start-local` and open **Settings → GitHub**. After OAuth setup choose **Sign in with GitHub**. The callback validates the state, exchanges the code and creates a session. Check discovered repositories. An OAuth discovery entry alone cannot acquire the installed source.
2. **Read a PR.** In **Reviews → Open GitHub PR**, open a public PR or one the configured installation can read. The snapshot is bound to a revision. Its personal notes and viewed files do not publish reviews or change the branch. Check incomplete patches on GitHub.
3. **Exercise intake.** A [signed delivery](https://docs.github.com/en/webhooks/using-webhooks/validating-webhook-deliveries) is verified, deduplicated by delivery ID and stored as a minimized envelope with a hash. A worker processes supported events. Inspect the task and its activity. Supplying an issue URL to the composer is a separate, manual intake path.
4. **Prepare a change.** Acquire an allowed installation's source through **Repositories**. Inspect the pinned revision, context, plan and command. Human approval and dispatch are separate API steps. Review the worker's captured diff, patch-bound checks and scan.
5. **Publish only when explicitly authorized.** On the authorized disposable target, verify the approved patch, file reviews, current base and destination. Live publication requires configured writes and a separate request to `POST /runs/{run_id}/open-draft-pr` with `confirmed_patch_hash`. Imported local work remains local. Do not treat a draft record or local check as evidence of a GitHub write or external CI.
6. **Recheck the published head.** Look for trusted CI evidence matching that revision. A manually pasted log can help explain a failure but cannot mark a remote check successful. Inspect the remote PR before reporting any write succeeded.

See the [release checklist](RELEASE_CHECKLIST.md) and [verification record](VERIFICATION.md) for live proof still outstanding.
