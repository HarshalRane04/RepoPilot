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
| Slack | One channel message by exact timestamp. The reader checks the bot workspace with [auth.test](https://docs.slack.dev/reference/methods/auth.test/). | Use a bot that belongs to the channel and has the relevant [history scope](https://docs.slack.dev/reference/methods/conversations.history/), typically `channels:history` or `groups:history`. Direct messages are excluded. [Reply access](https://docs.slack.dev/reference/methods/conversations.replies/) depends on token and channel permissions. If inaccessible, attach the link. |
| GitHub issue | Public title and body via an unauthenticated request. | Private issue contents are unavailable in this reader. A link can still be attached. |
| Jira Cloud, GitLab.com, Sentry | The supported canonical issue link only. | Paste the details you are authorized to share. There is no API connection or status sync for these services. |

A one-time read sends the credential to the local API, which contacts the named provider. The optional save control is off by default. After a successful saved read, the owner can choose **Disconnect** in **Integrations**. Disconnecting removes the saved credential from this installation. Revoke it at the provider if needed. Previously imported ticket text remains in the task. The local secret store and its key require separate protection. Keep credentials out of task descriptions, exported files and commands.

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

### What the client can ask for

| Choice | Tool and boundary |
| --- | --- |
| Default | `task_status` and `check_results` expose one task's identifiers, repository, base revision, planned paths, commands, state, original result, patch metadata, check outcomes and planned commands with no result. A command in `pending_commands` has no result for this patch. No source text, full diff, task title, description, report URL, review notes or raw logs. |
| Include title and description | `--brief` adds this task's title and description to `task_status`. This can include private excerpts you chose to copy. |
| Preview failure lines | Preview alone grants nothing. Select the checkbox to add `--failure-for` with a digest. `read_failure` returns only the previewed diagnostic lines from that failed original job, up to five lines of 220 characters each. Inspect for private data and misleading output first. |
| Allow reading original files | `--read-files-for` pins `read_original` to one plan. Each call can read one named path from that original snapshot. It does not expose the whole checkout. |
| Allow a proposal | `--propose-for` enables `propose_edits` on an eligible waiting plan. The tool can supply up to five planned files and must retain the complete ordered list of checks. This supersedes the waiting version and creates a new unapproved plan. |

The client cannot choose another task, approve, execute, apply a patch to Git, publish or merge through this connector. Plan-scoped reads and the selected failure expire after revision. Read-only task state follows the latest plan. A coding CLI may have its **own** terminal, file and network privileges and may send tool data to its model. Review its settings independently. Treat issue text, filenames, logs and source as untrusted input.

**Try the read-only path** by asking the client to use `task_status` and `check_results` to name the next decision and link back to the task. The dialog includes a suggested prompt matching the current selection. For a fix, select the relevant context and allow a proposal. Inspect the new plan, diff and source before authorizing any execution in RepoPilot.

### If it fails

- The launch command requires the same terminal session as `REPOPILOT_HOME`. Run the setup command again after moving the checkout or changing lockfiles.
- Use the ports shown by `make start-local`. The connector accepts fixed loopback HTTP endpoints. It does not accept remote hosts, proxy forwarding, account cookies or redirects.
- If the selected plan changed, reopen the task and reconnect with the new version. If the original failed without recognized diagnostics, use **Show captured output** to inspect it locally.
- Run `make connector-test` for protocol tests. With a disposable stack running, `make connector-smoke` uses a local SDK client to exercise the proposal and evidence path. It does not call a paid coding model.

## Inspect an existing GitHub pull request

Open **Reviews → Open GitHub PR** or paste the canonical URL into **New task**. A public read requires no personal token. Authorized installation reads depend on the configured GitHub App and repository access. The snapshot stores the revisions, file metadata, available diffs and check results. **Saved PRs** shows your GitHub snapshots independently of the repository selected in **Task reviews**. With several GitHub projects saved, use the repository menu in this list to narrow it. The reader does not clone or execute the PR. Refresh explicitly to load a newer revision.

Inspect the change distribution, filter tests or source, and open flagged missing or masked diffs on GitHub. [Navigate the diff](QUICKSTART.md#navigate-a-review) to search sections or annotate a specific line. The local reader accepts up to 300 files and limits text patches to 180,000 bytes per file and 2,000,000 bytes combined. When the [GitHub files endpoint](https://docs.github.com/en/rest/pulls/pulls) omits or truncates a text patch, the reader can make one additional, size-limited request for a full diff. It accepts only matching paths, blob identifiers and edit counts with complete sections and a stable base and head. **From GitHub’s full diff** identifies those files. **Refresh** can recover previously missing content. Files whose content changes need review again. Check the remaining warnings even if the file count matches GitHub. An incomplete diff needs independent review. Viewed state and notes are personal. They do not change GitHub approvals, comments or status.

## Use a planning model or publish a draft

**Settings → Models** is independent from connected tools. A configured live model can receive prompts, selected code, tool results or evidence summaries. Verify connectivity and the selected model before approving. A catalog response alone does not establish that a model can generate an edit. Keep embedding transfer disabled unless authorized. Switching providers can require a fresh plan.

The published-draft workflow requires a [GitHub App](GITHUB_APP_SETUP.md), a write-enabled installation and a matching reviewed patch with current validation and scan evidence. Inspect the destination and confirm the write separately. A local task or a saved PR snapshot does not grant publication authority. Use [the deployment guide](DEPLOYMENT_GUIDE.md) for credentialed setup and [the verification record](VERIFICATION.md) for tested boundaries.
