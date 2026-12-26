# RepoPilot documentation

| Goal | Start with |
| --- | --- |
| Get a first checked patch | [Quickstart](QUICKSTART.md) and [guided walkthrough](DEMO_SCRIPT.md) |
| Compare two Codex fixes on the same task | [Watch the demo (2:16)](https://harshalrane.me/#repopilot) and [replay the checks](examples/deploy-gate/) |
| Bring a report from Slack or Linear, or a proposal from a coding tool | [Integrations](INTEGRATIONS.md) |
| Set up an installation and review write permissions | [GitHub App](GITHUB_APP_SETUP.md) and [credential handoff](CREDENTIAL_HANDOFF.md) |
| Understand the design and its limitations | [Developer research](DEVELOPER_RESEARCH.md) and [Linear analysis](LINEAR_AND_CONNECTORS.md) |
| Check live and local evidence | [Field tests on real projects](FIELD_TESTS.md) and [baseline measurements](VERIFICATION.md) |
| Follow a task through storage and execution | [Architecture](ARCHITECTURE.md) and [security](SECURITY.md) |
| Run and recover an instance | [Deployment](DEPLOYMENT_GUIDE.md) and [runbook](RUNBOOK.md) |
| Contribute or evaluate a model | [Contributing](../CONTRIBUTING.md), [evaluations](EVALS.md) and [model testing](MODEL_TESTING.md) |
| Assess a release | [Release checklist](RELEASE_CHECKLIST.md), [notes](RELEASE_NOTES.md) and [roadmap](ROADMAP.md) |

The [original platform decision](ADRs/0001-local-platform-stack.md) explains why RepoPilot uses a local Docker stack. For current behavior, start with the guides above.

Generated reports belong in the ignored `Docs/eval-reports/` and `Docs/release-artifacts/` directories. Review them for source code, private URLs and identifying information before sharing.
