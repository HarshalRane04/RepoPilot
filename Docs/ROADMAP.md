# RepoPilot roadmap

The roadmap describes the source checkout. Published releases may differ.

## Available from this checkout

[Start a workspace](QUICKSTART.md) with a disposable example or a small, trusted project. Bring in a report, reproduce the bug, compare changes across checks and review the result. Git imports can return a correction to an existing checkout. A public GitHub pull request can be reviewed without checking it out. [Connectors](INTEGRATIONS.md) let a developer keep their existing tracker, conversation and coding client.

See the [verification record](VERIFICATION.md) for what ran against this revision, how to repeat it and which checks used simulated inputs. Historical release artifacts do not establish the status of this branch.

## Next decisions, in order

| Decision | Evidence needed before expanding |
| --- | --- |
| Does the local workflow save review time? | Compare developers' own workflows with RepoPilot on an unseen bug, a mixed test change and a large PR. Record completion time, false confidence, missing setup and whether they voluntarily return. Follow the [pilot protocol](LINEAR_AND_CONNECTORS.md#test-the-switching-hypothesis-with-developers). |
| Which environments deserve runner support? | Classify projects blocked by dependencies, toolchains, snapshot size or multiple roots. Validate a reproducible offline environment for each new class. Keep dependency installation and project execution separate. |
| Which handoffs need deeper integration? | Verify restricted read access, disconnect, workspaces with the same issue key, rate limits and private-channel behavior in approved test installations. Validate the client-specific MCP setup and what each client shares with its provider. Measure manual steps before adding synchronization. |
| Can a team rely on GitHub status? | Use an authorized disposable repository and installation to check identity, repository scoping, stale revisions, webhook delivery and replay. Test draft publication with explicit write approval, then compare a real check event with the actual head SHA. |
| Should a hosted model be recommended? | Run fixed tasks with authorized provider calls. Compare correct changes, review effort, cost, failures and latency, with the original implementation and local checks as controls. |
| Can this revision be released? | Verify CI, CodeQL and dependency findings at the release commit, migrations, restore, image digests and read-only startup. Follow the [release checklist](RELEASE_CHECKLIST.md). |

## Operating limits

The default installation is a local owner workspace for trusted code. The local path requires no paid accounts. Private provider setup belongs in the runtime secret store or an approved deployment secret manager. Read [credential handoff](CREDENTIAL_HANDOFF.md) and [security](SECURITY.md) before granting access. Keep GitHub writes and source transfer off until separately authorized. Merge stays with the repository owner.
