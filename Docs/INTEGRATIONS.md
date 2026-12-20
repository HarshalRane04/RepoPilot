# Work with reports, coding tools and pull requests

**Start from a report.** A developer sees a Slack message about a checkout bug, or receives an issue in Linear. Keep the discussion there. In RepoPilot select one report, supply a small trusted snapshot and verify the proposed correction. The report reader, coding-tool connector, live planning model and GitHub publisher are independent.

## Bring in the right context

1. Open **Integrations** or paste a single URL in **New task**. Choose **Check link**. This validates the supported URL format and looks up existing tasks in RepoPilot. If the report is already linked, reopen the task before creating another.
2. Choose **Attach link** for a reference alone. No report credential is needed. For a supported source choose **Preview text** to request a bounded read. Confirm the returned report and edit the excerpt before **Add to draft**. A draft can have one source link. A pull request URL opens the separate PR reader.
3. Add expected behavior and one check. Select an indexed repository. Check **Context** before creating the plan. The source URL is stored separately from the task prompt. Any text you add to the draft, including pasted URLs or an excerpt, can reach a configured planning model.
4. When a proposal or result exists, choose **Prepare update** in **Changes** or **Checks**. A team update omits code, logs, repository paths, notes and the original URL. It can include a Linear or Jira key and a short patch ID. Review details include technical identifiers. Inspect the preview, then copy it and return to the source using the link. RepoPilot never posts the update.

| Source | What the app reads | Access and fallback |
| --- | --- | --- |
| [Linear](https://linear.app/docs/api-and-webhooks) | One issue ID via GraphQL. Both workspace URL and identifier must match. | In a local owner workspace use a personal API key restricted to read access for the appropriate team. If your organization disallows keys, attach the link alone. |
| Slack | One message or reply in a channel the bot belongs to. RepoPilot uses [auth.test](https://docs.slack.dev/reference/methods/auth.test/) for the workspace and [conversations.info](https://docs.slack.dev/reference/methods/conversations.info/) for the channel ID and type before requesting text. | For a public channel use `channels:read` and `channels:history`. For a private channel use `groups:read` and `groups:history`. No direct-message permissions are required. If [history](https://docs.slack.dev/reference/methods/conversations.history/) or [replies](https://docs.slack.dev/reference/methods/conversations.replies/) are unavailable, attach the URL alone. |
| [GitHub issue](https://docs.github.com/en/rest/issues/issues) | One title, body and state. PRs go to the review reader. | Read a public issue anonymously or select the GitHub App for a repository already connected to that installation. No personal token entry. |
| [GitLab.com issue](https://docs.gitlab.com/api/issues/) | A single issue in a project or subgroup. Issue and work item links must resolve to the same project and issue number. | Public access or a `glpat-` token with `read_api` for the selected project. Self-hosted instances are outside this reader. |
| [Jira Cloud](https://developer.atlassian.com/cloud/jira/platform/rest/v3/api-group-issues/) | Summary, description text, state and update time for a key on an Atlassian Cloud site. No attachments. | Public access when allowed or the Atlassian account email and [scoped token](https://support.atlassian.com/atlassian-account/docs/manage-api-tokens-for-your-atlassian-account/). Site discovery is anonymous. The token goes to the Atlassian API gateway for the verified site. |
| [Sentry](https://docs.sentry.io/api/events/retrieve-an-issue/) | Issue title, short ID, count, state and last seen. No event bodies, stack frames or request data are added to the draft. | Use a Sentry organization issue link and a token with `event:read`. Inspect even the title for private data. |

**Slack channel verification.** A link alone cannot identify every [group direct message](https://docs.slack.dev/apis/web-api/using-the-conversations-api/). The reader refuses a preview if it cannot verify a channel, including on older saved connections that only have history access. A metadata check never adds channel names, topics, member lists or purposes to the task. A preview narrows both timestamps to the chosen message. Slack can still return a thread parent. Only the exact reply can reach the draft. Pasting or attaching a URL without a preview makes no Slack request.

Saved readers are available to the local owner. One credential per provider is stored. New connections bind it to the workspace, site, organization or project in the chosen link. Saving a second replaces the previous connection. GitHub uses the installation selected in GitHub settings. No reader follows changes or posts back.

A one-time authenticated read sends the credential to the local API, which contacts the named provider. The optional save control is off by default. After a successful saved read, the owner can choose **Disconnect** in **Integrations**. Disconnecting removes the saved credential from this installation. Revoke it at the provider if needed. Previously imported ticket text remains in the task. The local secret store and its key require separate protection. Keep credentials out of task descriptions, exported files and commands.

## Connect a coding tool to a task

This is a local [Model Context Protocol server](https://modelcontextprotocol.io/docs/learn/architecture) over standard input and output. It requires a local owner installation, the API on loopback, a RepoPilot source checkout and Node.js 22.18+ with npm. The coding client and any model it uses are separate installations.

**From the RepoPilot root**, set up the connector in the terminal you will use.

```sh
npm ci --ignore-scripts --prefix integrations/mcp
export REPOPILOT_HOME="$PWD"
```

Open the task and choose **Connect agent**. From **Integrations** you can also search by title, task ID, repository or at least six characters of a revision. Verify the project, source reference, directory and checks before sharing. Select a client. Read the exact permissions and copy the generated command. In the same shell, change directory to the working repository before starting a coding CLI.

| Client | Result of the generated command |
| --- | --- |
| [Codex](https://developers.openai.com/codex/mcp/) | Starts the installed `codex` CLI with a session configuration override. |
| [Claude Code](https://code.claude.com/docs/en/mcp) | Starts the installed `claude` CLI with `--mcp-config`. |
| [Cursor](https://cursor.com/docs/context/mcp) | Prints a local JSON entry under `mcpServers`. Inspect it before merging the entry in your local client settings. |
| [VS Code](https://code.visualstudio.com/docs/copilot/customization/mcp-servers) | Prints a local stdio entry under `servers`. Use local settings to avoid committing your machine's paths. |
| Other MCP client | Prints a command and argument list for a local stdio server. |

The launcher never writes to your client configuration. CLI session settings end with the process. Remove any editor entry you chose to install when you finish the task. If there are several RepoPilot servers, choose the one whose name ends in this task ID's first eight characters.

### Check the connection before spending tokens

Use **Test connection and sign-in** and run the generated command with `--doctor` at the end. The checker starts the local server, negotiates MCP, lists the tools and reads task metadata. With a selected failure it also verifies the plan and excerpt digest. This preflight returns no diagnostic text. A stale selection stops the launch before a coding session starts. It checks `codex login status` or `claude auth status` for a CLI. It does not fetch the brief, read files, submit edits or make a model request. For an editor this verifies only the local transport. A successful login does not guarantee access to a specific model.

For an interactive session, use the command without `--doctor`. For a bounded attempt, choose **Run once** with an available model ID. A proposal needs the title and description, planned files and permission to propose. Paste the generated command ending in `--once MODEL`. This runs the installed CLI from a temporary directory. Its account can be billed independently of the model in RepoPilot.

- [Codex](https://developers.openai.com/codex/noninteractive/) runs an ephemeral read-only session with low reasoning effort, user configuration ignored and shell, web search and extra integrations disabled.
- [Claude Code](https://code.claude.com/docs/en/cli-reference) runs in print mode with the selected MCP server, built-in tools disabled and a $0.10 API budget.
- Follow **Agents** or the task’s **Activity**. A one-time session records the client, timing, tool counts and any proposal ID. CLI output stays in the terminal. A normal exit without a recorded proposal is reported separately. If a connection drops, check the latest task version before trying again.

### What the client can ask for

| Choice | Tool and boundary |
| --- | --- |
| Default | `task_status` and `check_results` expose one task's identifiers, repository, base revision, planned paths, commands, state, original result, patch metadata, check outcomes and planned commands with no result. A command in `pending_commands` has no result for this patch. No source text, full diff, task title, description, report URL, review notes or raw logs. |
| Include title and description | `--brief` adds this task's title and description to `task_status`. This can include private excerpts you chose to copy. |
| Preview failure lines | Select the checkbox after inspecting the preview. `--failure-for` pins `read_failure` to the chosen diagnostic excerpt from a failed original or tested patch. Up to five lines of 220 characters each may be shared. |
| Read planned files | `--read-files-for` pins the plan. `read_lines` returns up to 120 numbered lines and 12,000 characters per call, optionally starting near a literal match. For interactive original-file access, `read_original` can return the whole planned file. Repeated reads can reveal a whole file. |
| Allow a proposal | With file access, `propose_lines` takes up to 20 line edits across at most five planned files in one submission. Interactive clients can also submit complete files via `propose_edits` for a waiting plan. `--propose-for` fixes the plan and the full ordered check list. The replacement waits for approval. |
| Repair a failed patch | In **Checks → Repair with agent**, preview and select the failure, then allow reading planned files with the failed patch applied. `--repair-run` pins the latest failed attempt. Only numbered edits can be proposed against this copy. Review the cumulative diff against the original before authorizing another run. |

A repair requires an approved plan, a verifiable captured patch and a failed sandbox check with diagnostic lines. The server verifies the plan, run, log and patch together. The original plan’s launch command cannot silently gain access to a later failure. If the excerpt cannot be verified, use **Fix this patch** to continue manually.

The client cannot choose another task, approve, execute, apply a patch to Git, publish or merge through this connector. Plan-scoped reads and the selected failure expire after revision. Read-only task state follows the latest plan. A coding CLI may have its **own** terminal, file and network privileges and may send tool data to its model. Review its settings independently. Treat issue text, filenames, logs and source as untrusted input.

**Try the read-only path** by asking the client to use `task_status` and `check_results` to name the next decision and link back to the task. The dialog includes a suggested prompt matching the current selection. For a fix, select the relevant context and allow a proposal. Inspect the new plan, diff and source before authorizing any execution in RepoPilot.

### If it fails

- The launch command requires the same terminal session as `REPOPILOT_HOME`. Run the setup command again after moving the checkout or changing lockfiles.
- Use the ports shown by `make start-local`. The connector accepts fixed loopback HTTP endpoints. It does not accept remote hosts, proxy forwarding, account cookies or redirects.
- If the selected plan changed, reopen the task and reconnect with the new version. If the original failed without recognized diagnostics, use **Show captured output** to inspect it locally.
- Run `make connector-test` for protocol tests. With a disposable stack running, `make connector-smoke` uses a local SDK client to exercise the proposal and evidence path. It does not call a paid coding model.
- With Claude Code installed, `make connector-claude-smoke` exercises the installed client against an isolated local script. Use an empty, disposable stack with the local planner. It runs two proposals, exercises both approval gates and checks the repaired result. Its scripted model responses require no Anthropic credentials. The test cannot establish live model access.

## Inspect an existing GitHub pull request

Open **Reviews → Open GitHub PR** or paste the canonical URL into **New task**. A public read requires no personal token. Authorized installation reads depend on the configured GitHub App and repository access. The snapshot stores the revisions, file metadata, available diffs and check results. **Saved PRs** shows your GitHub snapshots independently of the repository selected in **Task reviews**. With several GitHub projects saved, use the repository menu in this list to narrow it. The reader does not clone or execute the PR. Refresh explicitly to load a newer revision.

Inspect the change distribution, filter tests or source, and open flagged missing or masked diffs on GitHub. [Navigate the diff](QUICKSTART.md#navigate-a-review) to search sections or annotate a specific line. The local reader accepts up to 500 files in five pages. Each response is limited to 5,000,000 bytes and the file pages share a limit of 15,000,000 bytes. Inline text patches must fit within 180,000 bytes per file and 2,000,000 bytes combined, including masking. For a PR published by RepoPilot, checking the published commit reads only metadata and CI results, so a large file count cannot block that check. When the [GitHub files endpoint](https://docs.github.com/en/rest/pulls/pulls) omits or truncates a text patch, the reader can make one additional, size-limited request for a full diff. It accepts only matching paths, blob identifiers and edit counts with complete sections and a stable base and head. **From GitHub’s full diff** identifies those files. **Refresh** can recover previously missing content. Files whose content changes need review again. Check the remaining warnings even if the file count matches GitHub. An incomplete diff needs independent review. Viewed state and notes are personal. They do not change GitHub approvals, comments or status.

### Investigate failed checks

**Compare with base** reads GitHub only on request. It checks the saved PR version and both revision IDs, reads the latest [check runs](https://docs.github.com/en/rest/checks/runs#list-check-runs-for-a-git-reference) and [commit statuses](https://docs.github.com/en/rest/commits/statuses#get-the-combined-status-for-a-specific-reference) for reported sources, then verifies both PR revisions again. A new run or changed revision can require a refresh. Incomplete pages and ambiguous names remain unresolved. Each source is limited to 100 rows per commit.

A run matches only by a unique app ID and exact name. Commit statuses match on the reporting context. Different jobs can share a name and environments can change. Compare the dates. For up to three failed public GitHub Actions checks the reader also requests [job metadata](https://docs.github.com/en/rest/actions/workflow-jobs#get-a-job-for-a-workflow-run). It verifies the check, repository and head before displaying up to five failed step names. This reader fetches no job logs and requests no additional installation permissions.

Use **Copy evidence** on a failed row or [draft a task on the PR head](QUICKSTART.md#investigate-a-github-check). The draft contains check metadata and links. It excludes private review notes, file contents and logs. Its link identifies the check, while the GitHub issue reader continues to accept only issue URLs. External results never satisfy local approval or validation gates.

**Investigate first** keeps linked job triage and initial planning local when no validation command was requested. Job and step names cannot choose a local command. A pending investigation can end with a reviewer finding on a verified snapshot. The note lives on the plan and is visible in this workspace. Command output, a successful run and permission to publish cannot be inferred from it. The audit log retains the outcome and note fingerprint without the free text. Repeating the same save after a lost response returns the recorded finding. Changing the selection or overwriting an existing finding is refused.

On a saved PR, direct links show tasks for that exact check run and head among recent matches. **Draft task** also looks up older related work. Commit statuses without a check run ID share a PR-level link. In a task, shortcuts back to saved PRs match the full snapshot revision and respect the current reader’s access.

## Use a planning model or publish a draft

**Settings → Models** is independent from connected tools. A configured live model can receive prompts, selected code, tool results or evidence summaries. Verify connectivity and the selected model before approving. A catalog response alone does not establish that a model can generate an edit. Keep embedding transfer disabled unless authorized. Switching providers can require a fresh plan.

Start with a small model available to your account. Check token counts in **Activity**. Missing prices are unknown, even if other calls report a zero price. A provider’s usage page is authoritative for billing. Recorded spend checks cannot enforce a hard cap when costs arrive late or are missing. To clear a saved key, use **Remove saved key** and confirm the return to the local planner. This does not revoke a provider key or remove credentials set outside the app.

The published-draft workflow requires a [GitHub App](GITHUB_APP_SETUP.md), a write-enabled installation and a matching reviewed patch with current validation and scan evidence. Inspect the destination and confirm the write separately. A local task or a saved PR snapshot does not grant publication authority. Use [the deployment guide](DEPLOYMENT_GUIDE.md) for credentialed setup and [the verification record](VERIFICATION.md) for tested boundaries.
