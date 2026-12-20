# RepoPilot developer research and implementation plan

19 December 2026 · Baseline `7c6b620` · Self-hosted web console, API and worker

For the December 20 follow-up, see [Linear, developer handoffs and integrations](LINEAR_AND_CONNECTORS.md).

## Problem statement

When a developer delegates work across repositories or comes back from another task, they have to reconstruct the chain from intent through execution to a reviewable result. A quiet queue can mean an outage. A green check can refer to different code. A pleasing summary can hide a surprising edit. The cost is time spent chasing state and risk at handoff.

Use this test for every change. **Which developer decision gets easier, which failure gets prevented, and how will we tell?** Prefer the smallest visible control that helps that decision. A visualization earns space when it makes work easier to compare, locate, interrupt, inspect or recover. Keep the details a developer needs to challenge the result.

## Product decision

Make it easy for a developer to answer “What needs me, what changed, and how do I know it worked?” across repositories. The biggest obstacle in a clean RepoPilot install is that a plausible plan can lead straight to an unusable run. The opportunity extends beyond onboarding. People already bring code from multiple agents and need a low-cost way to check it against their own files. Keep plans, source, diffs, failed checks and the next decision together. Make the local path useful before asking someone to configure a provider or authorize repository writes. Measure success by completed, checked changes, time to find a blocker, and the cost of loading the review workspace.

## What developers report

Evidence was collected for this project in December 2026. Percentages describe respondents to individual questions. The samples overlap in places and cannot establish a worldwide prevalence for RepoPilot.

| Signal | What it means here |
| --- | --- |
| [Stack Overflow 2026 methodology](https://survey.stackoverflow.co/2026/methodology) reports 30,903 valid responses from 169 countries. On [AI trust](https://survey.stackoverflow.co/2026/ai/data), 48% chose easy verification as their condition for trust. In the [switching question](https://survey.stackoverflow.co/2026/ai), 25.1% selected better output quality, 7.4% workflow integration and 6.4% lower cost. About a third stayed put. | A new interface alone is a weak switching argument. Let people inspect and take away the actual change, evidence and limitations. |
| In [Stack Overflow's context data](https://survey.stackoverflow.co/2026/knowledge/data), 63.2% selected missing information, 56.5% outdated information and 53.4% fragmentation across tools. These were multiple-choice responses. | Surface the source revision, citations, scope and checks at the decision. Provide a direct route to repair a missing index or incomplete task. |
| [Atlassian's 2026 developer experience survey](https://www.atlassian.com/teams/software-development/state-of-developer-experience-2026) covered 1,500+ practitioners. Only 28% of developers reported noticeably less day-to-day friction. 49% reported at least four hours a week on activities including reviewing output and correcting prompts. | Preserve drafts and existing decisions across navigation. Minimize re-entry and polling noise. This survey is self-reported and vendor-sponsored. |
| [CircleCI's Q3 2026 measurements](https://circleci.com/blog/five-takeaways-2026-q3-pulse/) show main-branch recovery improving while median feature-branch recovery grew from roughly 80 to 86 minutes since Q1. | Prioritize failed jobs and context for recovery, especially when a new task has started. The data covers that platform's workflows and does not establish causality. |
| [METR's maintainer review](https://metr.org/notes/2026-03-10-many-swe-bench-passing-prs-would-not-be-merged-into-main/) involved four maintainers, three repositories and 296 agent patches. Roughly half the test-passing patches fell short of the maintainers' bar after adjustment. The agents were from 2024–25 and had no iteration round. | A green test is useful evidence. It cannot substitute for human inspection. Separate local checks, review and trusted CI. |
| A [33,000-PR study](https://arxiv.org/abs/2601.15195) associates larger diffs, more files and failing CI with unmerged work. A [second study of 9,799 human-reviewed PRs](https://arxiv.org/abs/2605.22534) found workflow constraints and missing rationale in many rejections. Both are observational preprints. [DORA's guidance on smaller batches](https://dora.dev/capabilities/working-in-small-batches/) supports reviewable scope. | Show planned versus actual files, changed lines and a revision path. Do not turn merge counts into an agent quality score. |
| A [longitudinal study](https://drops.dagstuhl.de/entities/document/10.4230/LIPIcs.ESEM.2026.67) found broader changes to review behavior in control projects too. | Avoid attributing all review friction to AI. Make the workflow useful for ordinary Git work as well. |

### Direct accounts and product references

- A [Stack Overflow worktree question](https://stackoverflow.com/questions/79991944/efficiently-reviewing-local-llm-generated-worktrees) describes repeated interpreter and editor setup just to review one change. An [HN discussion](https://news.ycombinator.com/item?id=48236770) describes juggling environments, branches, ports and task state. These are individual experiences, including a product launch.
- A [Claude Code issue](https://github.com/anthropics/claude-code/issues/33932) asks for inline review. A [Cursor forum request](https://forum.cursor.com/t/bring-back-the-review-tool-from-earlier-cursor-ide-versions/174469) describes checking straightforward files first and returning to harder sections. A [December discussion on Reddit](https://www.reddit.com/r/codereview/comments/1ynuzhv/we_held_peoples_prs_hostage_until_they_reviewed/) warns that forced review quotas can incentivize superficial approvals. Anecdotes motivate interaction tests, not incidence estimates.
- [Cursor's review interface](https://cursor.com/changelog/05-07-26) separates changes, checks and discussion with compact navigation. [Origin's review flow](https://cursor.com/docs/origin/pull-requests) and [file review progress](https://cursor.com/docs/origin/code-tours) suggest switching between intent and the concrete diff without losing orientation. [GitHub's cloud agent](https://docs.github.com/en/copilot/how-tos/use-copilot-agents/cloud-agent/use-cloud-agent-on-github) makes issue delegation familiar. RepoPilot's opportunity is a self-hosted, portable review workflow with visible approvals and patch-specific checks.
- The [RepoPilot issue tracker](https://github.com/HarshalRane04/RepoPilot/issues/1) had a single smoke-test issue in the search. No customer telemetry, interviews, private support corpus or statistically meaningful project issue history was available. X searches contributed no independently useful primary signal. The findings below are our own reproducible observations.

## Ranked workflow findings

The frequency column indicates an exposure condition or external signal. There is no estimate of affected RepoPilot customers. Confidence refers to the observed issue. The proposed benefit still needs user testing.

| Rank | Goal and surface | Observed break at baseline | Severity, frequency and confidence | Product response |
| --- | --- | --- | --- | --- |
| 1 | Finish a first run · Compose, API, worker | A clean build selected Celery 5.4.0, Kombu 5.7.0, redis-py 5.3.1. Both worker and beat exited. The API returned ready and 354 API tests passed. [Kombu requires redis-py ≥6.1](https://docs.celeryq.dev/projects/kombu/en/stable/_modules/kombu/transport/redis.html). | Critical · every queued action in this build · high | Resolve compatible versions, check for a responding worker and run the real path in a disposable stack. |
| 2 | Start with my code · task composer | Leaving to check repositories erased a 129-character draft. Automatic selection created an empty local repository called a GitHub import. The resulting plan asked for approval with no source and no edits. | Critical · first-use default and navigation · high | Make repository choice explicit, provide an indexed starting point, protect drafts and show prerequisites before approval. |
| 3 | Identify the next decision · task, runs and overview | One prompt produced two waiting runs. An approved plan appeared to need approval again. The activity feed recorded a failure alongside zero items needing attention. Offline startup looked like a healthy empty admin workspace. | High · clean task, queue failure, outage · high | Tie triage to the plan and show one current status, actionable errors and a clear offline or sign-in state. |
| 4 | Verify the result · trace and review | A file list and a checklist did not show the proposed patch. Evidence was spread across task, trace, review and logs. No browser path to take a patch back to a checkout. | High · every reviewer · high for the missing surface, medium for switching impact | Pair file diffs with plan scope, test results, scan status, review progress and a portable patch. Keep approval separate from review progress. |
| 5 | Return to work quickly · reads and navigation | The server requested 15 collections for first paint. Repository listing loaded chunk text and 1,536-dimensional vectors. Issue lists carried entire plan contexts. Keyboard search only filtered some screens. | High · each cold open, scaling with history · high | Fetch a small workspace summary, lazy-load detail, avoid background work while hidden and provide cross-workspace navigation. |
| 6 | Work on a laptop or phone · layout | Status banners covered headings, repository fields clipped and wrapped mid-word, and phone navigation required a horizontal scroll before the task. | Medium · reproduced at 1422 × 800 and 390 × 844 · high | Compact navigation, explicit labels, keyboard access, responsive drawers and reachable primary actions. |

## Implementation sequence and acceptance checks

1. Restore the execution path. Verify Redis transport, queue worker, database, sandbox, migrations, local-only defaults and recovery when dependencies fail.
2. Build a useful local workflow. Start from source a developer can inspect, support an actual checkout, require an approved plan, run isolated checks, export the exact change and confirm it applies on a clean copy. Separate local records and remote effects.
3. Reduce unnecessary reads. Benchmark representative data with 1,500 chunks across 250 files, 100 issues with 12 KB of context each and 1,000 steps. Check medians after warm-up, JSON sizes and initial request counts. Preserve older deep links.
4. Rebuild the web experience around a task, from capture through plan, run, file review and recovery. Retain existing settings, evidence, audit, security and evaluation functions. Follow [WAI dialog keyboard behavior](https://www.w3.org/WAI/ARIA/apg/patterns/dialog-modal/) and check narrow layouts, focus and errors.
5. Verify a clean start, a successful change, a blocked run, retries, stale evidence, missing permissions and a local handoff. Separate what passed locally from anything requiring live GitHub or model credentials.

### Longer-term questions

- Next quarter, measure time to first checked patch, failed-run recovery, out-of-scope change rate, review depth and cost per accepted change in consenting pilot teams. Run moderated comparison sessions against each team's existing editor and forge.
- Investigate larger monorepo environments, team review handoffs, hosted provider performance and more sandbox toolchains with real workloads. A live disposable GitHub App test and opt-in provider evaluation are distinct release gates.
- Do not infer switching, production latency or quality improvements from a local benchmark. No automatic merges or implicit repository transfers are in scope.

## Visual research for agents and pull requests

Follow-up design pass, 19 December. I compared the actual session illustration in VS Code's guide, switched between Pierre's live split and stacked examples and looked at Cursor/Origin's navigation. These are interaction references. RepoPilot uses its own visual design and records.

| Reference | Pattern to adapt | Constraint in RepoPilot |
| --- | --- | --- |
| [Cursor Agents](https://cursor.com/changelog/3-1), [VS Code Agents window](https://code.visualstudio.com/docs/agents/run/agents-window) and [Codex app](https://openai.com/index/introducing-the-codex-app/) | Compare concurrent work without losing task context. Keep recent sessions next to the work and make drafts recoverable. | Show one row per actual run. A planning role, tool invocation and worker process are different things. Never depict future work as running. |
| [GitHub Actions visualization](https://docs.github.com/en/actions/how-tos/monitor-workflows/use-the-visualization-graph), [Vercel Task](https://ai-sdk.dev/elements/components/task) and [Queue](https://ai-sdk.dev/elements/components/queue) | Connect stages, open one for evidence and group low-level operations under readable steps. | Use labeled stage states including blocked, skipped and waiting. A phase count is not an estimate of time remaining. |
| [Langfuse timeline and inspection](https://langfuse.com/changelog/2026-12-01-unified-trace-session-view) | A trace and its details can share context with a list. Use time and hierarchy to locate slow or failed calls. | Preserve real timestamps and observed latencies. Exclude secret values and private reasoning. Offer text equivalents to visuals. |
| [Graphite inbox](https://graphite.com/docs/use-pr-inbox) and [GitHub Files changed](https://github.blog/changelog/2026-01-22-improved-pull-request-files-changed-page-on-by-default/) | Group by the next decision, show changed files, remember review progress and make keyboard navigation usable. | Bind viewed files to the actual patch. Distinguish local work, live drafts and trusted CI on each surface. |
| [Pierre Diffs](https://diffs.com/docs) | Color, line numbers, change markers and split/unified layouts make line review easier. | Load code rendering on demand, keep a plain text fallback and use a single canonical patch for inspection and download. |

## Review decisions tested on 20 December

### Where should I start in a multi-file pull request?

In [Breaking the Alphabet](https://arxiv.org/abs/2609.04207), 10.2% of 1,355 surveyed developers called alphabetical order optimal. [A study of 23,241 GitHub pull requests](https://arxiv.org/abs/2506.10654) observed non-alphabetical comment order in 44.6% of changes. Both are preprints. A comment sequence is an imperfect proxy for reading order and neither study determines the right order for a particular change.

[Origin's code tours](https://cursor.com/docs/origin/code-tours) group related edits. [Linear Reviews](https://linear.app/enablement/guides/reviews) keeps context with the changes. [VS Code](https://code.visualstudio.com/docs/agents/run/review-code-edits) supports inspecting agent edits at different levels of detail. [GitHub](https://docs.github.com/en/pull-requests/collaborating-with-pull-requests/reviewing-changes-in-pull-requests/reviewing-proposed-changes-in-a-pull-request) lets reviewers mark viewed files. RepoPilot lets reviewers decide where to start. Source, tests, largest edits and unread filters are local transformations. The downloaded patch retains its original order. The file selection and filtered position survive a trip to Checks. Reviewers can anchor a private note on either side of a hunk, using the [Pierre](https://diffs.com/docs) gutter or a keyboard. These notes stay in RepoPilot.

**Hands-on check.** On the public [Flask PR #6168](https://github.com/pallets/flask/pull/6168), one lockfile accounted for 429 of 500 changed lines. The [GitHub files response](https://docs.github.com/en/rest/pulls/pulls) had no patch for that file. A plain file count understated the blind spot. The overview now separates churn and calls out missing or masked content. The reviewer can go to that file or the original PR. I switched the order, moved through source files, changed tabs and verified the selected file. I saved comments for both sides of line 9 of `tests/test_basic.py`, reloaded and verified both persisted. A line outside the diff was rejected. This records what GitHub returned during this run. The PR can change.

### Which version did I test?

Public reports describe [an all-staged change going missing](https://github.com/openai/codex/issues/64465), [a missing new-file summary](https://github.com/openai/codex/issues/53368), [unrelated untracked files entering review](https://github.com/openai/codex/issues/17160) and [working edits contaminating a branch review](https://github.com/openai/codex/issues/8404). These are individual reports, with no claim about current versions or frequency. [Git diff](https://git-scm.com/docs/git-diff) provides distinct comparisons. [Git ls-files](https://git-scm.com/docs/git-ls-files) can enumerate untracked paths with standard exclusions. Make the source explicit before packaging and carry it into the plan.

I reproduced the risk independently in a disposable Git repository. The committed function returned its input. The staged edit limited it to 5, the file on disk limited it to 4, and a new test asserted that 6 should become 5. The earlier exporter silently missed the new test. Its one existing test passed. The revised CLI, browser and real worker produced the following results.

| Selection | Observed result | Safeguard |
| --- | --- | --- |
| `--staged` | Used 5. One test passed. | Reads Git index blobs even when a later edit or deletion exists on disk. |
| `--review` | Used 4. One test passed. | Warned about the omitted untracked file. No unnamed untracked contents were read. |
| `--review --with-untracked test_bound.py` | Used 4. One test failed and one passed. | Exposed the exact file, assertion and command, with a private copy to repair. |
| Corrected copy in the editor | Changed 4 to 5. Both tests passed after a second approval. | The first attempt stayed inspectable. The developer's staged and working copies remained different. |
| `--base main` on a separate committed branch | The worker tested the branch tip. The exported patch applied to the original files. | Compares the merge base to the tip, excluding an unrelated working edit. Same-request retries with a different omission count are refused. |

The export describes a selection at a point in time. A local JSON file can misstate its origin. The app checks the supplied content, approved scope, artifact and resulting patch. It cannot vouch for an arbitrary exporter's Git history. Always inspect the files and [check applicability](https://git-scm.com/docs/git-apply) in the intended checkout.

### What if the test ran in the wrong directory?

A [question about selecting a folder](https://github.com/orgs/community/discussions/131429) and a [desktop monorepo request](https://github.com/github/app/issues/364) describe the need to work on a subset of a checkout. [Repomix](https://repomix.com/guide/usage) illustrates include and ignore selection. The browser [directory picker](https://developer.mozilla.org/en-US/docs/Web/API/HTMLInputElement/webkitdirectory) and Git’s [tree reader](https://git-scm.com/docs/git-ls-tree) expose relative paths. They do not tell us whether a partial selection is runnable.

**Reproduction.** A checkout had a passing root smoke test, a nested shipping rule and a `pytest.ini` that collected `scenario_*.py`. A version of the importer missed that configuration. A deliberately incorrect change passed the root check. With the nested configuration included and the project directory resolved, that same edit failed in `scenario_limits.py` on line 4. Fixing the condition to `>= 50` passed. This is why the folder picker previews included paths, flags omitted project markers and shows the working directory. The Git helper can preview a package before exporting. Exclusions remain the developer’s decision. See [pytest configuration](https://docs.pytest.org/en/stable/reference/customize.html), [discovery](https://docs.pytest.org/en/stable/example/pythoncollection.html) and [Node package boundaries](https://nodejs.org/api/packages.html).

### Why can a successful command provide no evidence?

On the local runner, an empty Node suite, a wholly skipped Node suite and a wholly skipped pytest suite all returned exit code zero and reached review. A successful npm posttest could also hide the empty summary. The [pytest exit codes](https://docs.pytest.org/en/stable/reference/exit-codes.html), [Node test reporter](https://nodejs.org/api/test.html), [Vitest empty-test option](https://vitest.dev/config/passwithnotests) and [npm lifecycle scripts](https://docs.npmjs.com/cli/v11/using-npm/scripts/) explain why one signal is insufficient.

RepoPilot now preserves the exit status and output, blocks recognized empty or all-skipped results and previews the relevant package scripts. In a fresh end-to-end case, adding a real test to the blocked change produced a failure against the original and a pass against the patch. This is a limited guard. Arbitrary scripts can still hide results or test unrelated behavior. A reviewer must inspect what the suite actually covers.

A mixed-language checkout exposed a second problem. A JavaScript test could be associated with a Python comparison. The same request now receives a conflict response. The CLI suggests both suites, the approval records their order and the interface shows skipped work when an earlier check stops the run. Reviewers can put just the changed tests on the original implementation where supported. The [GitHub bug-fix workflow](https://docs.github.com/en/copilot/tutorials/customization-library/custom-agents/bug-fix-teammate) and [GitLab test reports](https://docs.gitlab.com/ci/testing/unit_test_reports/) informed the separation of reproduction, assertions and overall job success.

### Can I send a failure to an agent without sending every log?

The [Codex](https://developers.openai.com/codex/learn/best-practices/) and [Claude Code](https://code.claude.com/docs/en/best-practices) workflows emphasize executable checks and concrete evidence. Our first read-only MCP call on a reproduced bug showed no patch checks, leaving the client unable to identify the failing assertion. The current connector reports the original job independently. The developer can preview a few diagnostic lines and choose to grant those exact lines for one plan.

A local SDK client took a synthetic Linear-linked task, returned one proposal and lost access to the earlier failure. A reviewer approved the revision in the browser. The same four tests changed from one failure to four passes. The developer could then preview a concise update suitable for an [issue comment](https://linear.app/docs/comment-on-issues). No messages were sent. A repeated title in two repositories also led to showing the project, source reference and proposal origin in Agents. Compare [VS Code sessions](https://code.visualstudio.com/docs/agents/run/sessions/manage-sessions) and its [Agents window](https://code.visualstudio.com/docs/agents/run/agents-window).

### Can I bring back only what remains to apply?

A [Cursor worktree question](https://forum.cursor.com/t/how-do-you-get-worktree-edits-to-apply/150760) illustrates the last step after a successful review. A [Codex issue](https://github.com/openai/codex/issues/33808) flags the risk of using the wrong base. In our checkout, `git apply --check` rejected the full patch because part of it was already on disk. [Git’s applicability check](https://git-scm.com/docs/git-apply) remained useful once the helper computed the remaining edit.

**Bring back to Git** supplies a preview command bound to the reviewed patch. In the local trial it left the new test alone and changed just the value 4 to 5 when explicitly asked to apply. A different working edit was refused. The index stayed unchanged and a second apply had nothing to do. It also worked on a fresh checkout of the original base. The developer can still export the full patch.

### Can I examine the missing 429 lines?

[GitHub documents diff limits](https://docs.github.com/en/repositories/creating-and-managing-repositories/repository-limits) and offers [multiple response formats](https://docs.github.com/en/rest/pulls/pulls). On the Flask example above the full diff did contain the missing section. An additional bounded read recovered all 40 additions and 389 deletions at the same base and head. Refreshing an earlier saved review kept the selected test, unrelated progress and notes. Partial or ambiguous results still show a warning.

At a phone width the recovered lockfile produced over 80,000 pixels of vertical scrolling. Inspired by jumping between edits in [VS Code](https://code.visualstudio.com/docs/editing/getting-started/tips-and-tricks), [Graphite’s PR navigation](https://graphite.com/docs/pr-page-overview) and [Pierre’s diff sections](https://diffs.com/docs), the reader opens on the full file with section search, direct jumps and a wrap toggle for long lines. A search found two matching sections. The second opened the line picker at the correct new-file coordinate, 546.

### Can I review without accidentally changing state?

The `V` shortcut could mark a file viewed on any page containing the diff. This presented a risk for people using speech input. Some light-theme counts had only 3.4:1 contrast on selected rows. Following W3C guidance on [character keys](https://www.w3.org/WAI/WCAG22/Understanding/character-key-shortcuts.html) and [small text](https://www.w3.org/WAI/WCAG22/Understanding/contrast-minimum.html), **Shortcuts** now has an opt-out. Text and badge colors are checked against shared surfaces in both themes. The browser check confirmed that disabling single keys survived a reload, left the current section alone and preserved Ctrl+K search and the navigation buttons.

### Why did my saved pull request disappear?

Selecting a local project in the task list could also hide an unrelated saved GitHub review. An empty result looked like a lost review. **Saved PRs** now filters its own repositories. The task list retains its selection when returning. The same local name can occur on multiple checkouts. The agent picker shows source identifiers and lets a developer find a revision and confirm the working directory and commands before connecting. Local browser and component checks covered these paths.
