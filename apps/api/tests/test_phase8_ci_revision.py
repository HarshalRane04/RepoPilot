from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from uuid import uuid4
from unittest.mock import AsyncMock

import pytest

from repopilot_contracts import AgentRunState, CIAnalysisRequest, ImplementationPlan

from app.db.models import AgentRun, AgentStep, Issue, Plan, PullRequest
from app.services import revision_planner
from app.services.planning import plan_approval_digest
from app.services.ci_analyzer import CIAnalyzer
from app.services.ci_metrics import CIMetricsCalculator
from app.services.revision_planner import RevisionPlanner


class ScalarResult:
    def __init__(self, items):
        self.items = items

    def scalars(self):
        return self

    def all(self):
        return self.items

    def first(self):
        return self.items[0] if self.items else None


class FakeDb:
    def __init__(self, *, run: AgentRun, pr: PullRequest, plan: Plan, steps: list[AgentStep] | None = None) -> None:
        self.run = run
        self.pr = pr
        self.plan = plan
        self.steps = steps or []
        self.added: list[object] = []
        self.commits = 0
        self.flushes = 0

    async def scalar(self, _statement):
        return self.plan.id

    async def get(self, model, item_id, **kwargs):
        if model is Issue:
            return Issue(id=self.run.issue_id, repository_id=uuid4(), title="Fix the code")
        if model is PullRequest and self.pr.id == item_id:
            return self.pr
        if model is AgentRun and self.run.id == item_id:
            return self.run
        if model is Plan and self.plan.id == item_id:
            return self.plan
        return None

    async def execute(self, _statement):
        return ScalarResult(self.steps)

    def add(self, item):
        if isinstance(item, AgentStep):
            self.steps.append(item)
        self.added.append(item)

    async def flush(self):
        self.flushes += 1
        for item in self.added:
            if getattr(item, "id", None) is None:
                item.id = uuid4()

    async def commit(self):
        self.commits += 1


def _plan_payload(plan_id: str, issue_id: str) -> dict[str, object]:
    return ImplementationPlan(
        plan_id=plan_id,
        issue_id=issue_id,
        files_to_modify=["app/demo.py"],
        tests_to_add=["tests/test_demo.py"],
        commands_to_run=["python -m pytest"],
        rollback_plan="Close the generated branch.",
    ).model_dump(mode="json")


def test_ci_analyzer_extracts_failure_context() -> None:
    analyzer = CIAnalyzer()
    log_text = "Job: test\nRun python -m pytest\nERROR tests/test_demo.py::test_demo failed\n"

    assert analyzer.failed_job(workflow_name="ci", log_text=log_text) == "test"
    assert analyzer.failing_command(log_text) == "python -m pytest"
    assert analyzer.proposed_fix_path(log_text) == "tests/test_demo.py"
    assert analyzer.failure_reasons(log_text) == ["ERROR tests/test_demo.py::test_demo failed"]


FAILURE = {
    "published_head": "c" * 40, "head": "c" * 40, "pr_state": "open",
    "checks": [{"name": "tests", "status": "failure"}], "warnings": [],
}


def test_revision_planner_creates_fresh_waiting_plan_from_ci_failure(monkeypatch) -> None:
    plan_id = uuid4()
    issue_id = uuid4()
    run = AgentRun(id=uuid4(), issue_id=issue_id, plan_id=plan_id, state=AgentRunState.WAIT_FOR_CI.value)
    pr = PullRequest(id=uuid4(), run_id=run.id, pr_number=12, url="https://github.com/dev/demo/pull/12",
                     status="blocked", ci_status="failure")
    plan = Plan(id=plan_id, issue_id=issue_id, version=2, approval_status="approved",
                plan_json={**_plan_payload(str(plan_id), str(issue_id)), "source": {"commit_sha": "a" * 40}})
    plan.plan_json["approved_plan_hash"] = plan_approval_digest(plan)
    ci = {
        "github": FAILURE, "conclusion": "failure", "root_cause": "ERROR tests/test_demo.py::test_demo failed",
        "proposed_fix_path": "tests/test_demo.py",
    }
    db = FakeDb(run=run, pr=pr, plan=plan)
    monkeypatch.setattr(revision_planner, "verify_plan_source", AsyncMock())
    monkeypatch.setattr(revision_planner, "latest_ci", AsyncMock(return_value=ci))
    monkeypatch.setattr(revision_planner, "current_index", AsyncMock())
    monkeypatch.setattr(revision_planner.PlanningService, "prepare_execution", lambda self, **kw: (kw["plan"], {}))

    revision = asyncio.run(
        RevisionPlanner().create_revision_plan(
            db,
            pr_id=pr.id,
            instructions="Fix the regression and rerun validation.",
            actor_id="owner",
        )
    )

    assert revision.approval_status == "waiting"
    assert revision.version == 3
    assert revision.plan_json["revision_parent_plan_id"] == str(plan.id)
    assert revision.plan_json["revision_instructions"] == "Fix the regression and rerun validation."
    assert revision.plan_json["files_to_modify"] == ["app/demo.py"]
    assert revision.plan_json["files_to_inspect"][0] == "tests/test_demo.py"
    assert "Fix the regression and rerun validation." in revision.plan_json["intended_changes"]
    assert revision.plan_json["ci_failure_evidence"]["head"] == FAILURE["head"]
    db.plan = revision
    with pytest.raises(ValueError, match="newer plan"):
        asyncio.run(RevisionPlanner().create_revision_plan(db, pr_id=pr.id))
    revision_run = next(item for item in db.added if isinstance(item, AgentRun) and item is not run)
    assert run.plan_id == plan.id
    assert run.state == AgentRunState.WAIT_FOR_CI.value
    assert revision_run.plan_id == revision.id
    assert revision_run.state == AgentRunState.WAIT_FOR_APPROVAL.value
    assert revision.plan_json["revision_parent_run_id"] == str(run.id)
    assert revision.plan_json["revision_run_id"] == str(revision_run.id)
    assert db.commits == 1


def test_ci_analyzer_returns_revision_fields_without_db() -> None:
    analyzer = CIAnalyzer()
    request = CIAnalysisRequest(
        workflow_name="ci",
        conclusion="failure",
        log_text="Job: test\nRun python -m pytest\nERROR app/demo.py failed\n",
    )

    assert analyzer.summary(conclusion=request.conclusion, failure_reasons=analyzer.failure_reasons(request.log_text)).startswith(
        "CI concluded failure"
    )


def test_untrusted_pending_ci_evidence_is_recorded_without_failure_coercion() -> None:
    plan_id = uuid4()
    issue_id = uuid4()
    run = AgentRun(id=uuid4(), issue_id=issue_id, plan_id=plan_id, state=AgentRunState.WAIT_FOR_CI.value)
    pr = PullRequest(id=uuid4(), run_id=run.id, pr_number=12, url="local://pr/12", status="draft", ci_status="pending")
    plan = Plan(id=plan_id, issue_id=issue_id, plan_json=_plan_payload(str(plan_id), str(issue_id)))
    db = FakeDb(run=run, pr=pr, plan=plan)
    analyzer = CIAnalyzer()

    async def deterministic_summary(_db, **kwargs):
        return kwargs["deterministic_summary"]

    analyzer.summary_with_model = deterministic_summary  # type: ignore[method-assign]
    result = asyncio.run(
        analyzer.analyze_pr(
            db,
            pr_id=pr.id,
            request=CIAnalysisRequest(workflow_name="ci", conclusion="pending", log_text="Job still running"),
            trusted_evidence=False,
            actor_id="owner",
        )
    )

    assert result.ci_status == "pending"
    assert pr.ci_status == "pending"
    assert pr.status == "draft"
    simulation = next(step for step in db.added if isinstance(step, AgentStep) and step.step_name == "CI_SIMULATION")
    assert simulation.status == "pending"
    assert simulation.output_json["conclusion"] == "pending"


def test_trusted_ci_failure_revokes_ready_state_through_state_machine() -> None:
    plan_id = uuid4()
    issue_id = uuid4()
    run = AgentRun(id=uuid4(), issue_id=issue_id, plan_id=plan_id, state=AgentRunState.READY_FOR_REVIEW.value)
    pr = PullRequest(
        id=uuid4(),
        run_id=run.id,
        pr_number=12,
        url="https://github.com/dev/demo/pull/12",
        status="ready_for_review",
        ci_status="success",
    )
    plan = Plan(id=plan_id, issue_id=issue_id, plan_json=_plan_payload(str(plan_id), str(issue_id)))
    db = FakeDb(run=run, pr=pr, plan=plan)
    analyzer = CIAnalyzer()

    async def deterministic_summary(_db, **kwargs):
        return kwargs["deterministic_summary"]

    analyzer.summary_with_model = deterministic_summary  # type: ignore[method-assign]
    result = asyncio.run(
        analyzer.analyze_pr(
            db,
            pr_id=pr.id, trusted_evidence=True, github=FAILURE,
            request=CIAnalysisRequest(
                workflow_name="ci",
                conclusion="failure",
                log_text="ERROR tests/test_demo.py failed",
            ),
        )
    )

    assert result.ready_for_review is False
    assert run.state == AgentRunState.WAIT_FOR_CI.value
    assert pr.status == "blocked"
    assert pr.ci_status == "failure"
    assert any(
        step.step_name == AgentRunState.WAIT_FOR_CI.value
        and step.output_json.get("from_state") == AgentRunState.READY_FOR_REVIEW.value
        for step in db.added
        if isinstance(step, AgentStep)
    )


def test_trusted_ci_cannot_resurrect_terminal_run() -> None:
    plan_id = uuid4()
    issue_id = uuid4()
    run = AgentRun(id=uuid4(), issue_id=issue_id, plan_id=plan_id, state=AgentRunState.CANCELLED.value)
    pr = PullRequest(id=uuid4(), run_id=run.id, pr_number=12, url="https://github.com/dev/demo/pull/12", status="draft")
    plan = Plan(id=plan_id, issue_id=issue_id, plan_json=_plan_payload(str(plan_id), str(issue_id)))
    db = FakeDb(run=run, pr=pr, plan=plan)
    analyzer = CIAnalyzer()

    async def deterministic_summary(_db, **kwargs):
        return kwargs["deterministic_summary"]

    analyzer.summary_with_model = deterministic_summary  # type: ignore[method-assign]
    asyncio.run(
        analyzer.analyze_pr(
            db,
            pr_id=pr.id, trusted_evidence=True, github=FAILURE,
            request=CIAnalysisRequest(workflow_name="ci", conclusion="failure", log_text="ERROR failed"),
        )
    )

    assert run.state == AgentRunState.CANCELLED.value
    assert pr.status == "draft"
    assert pr.ci_status == "failure"


def test_ci_metrics_track_first_run_and_revision_passes() -> None:
    issue_a = uuid4()
    issue_b = uuid4()
    issue_c = uuid4()
    parent_plan_b = uuid4()
    revision_plan_b = uuid4()
    run_a = AgentRun(id=uuid4(), issue_id=issue_a, plan_id=uuid4(), state=AgentRunState.READY_FOR_REVIEW.value)
    run_b = AgentRun(id=uuid4(), issue_id=issue_b, plan_id=revision_plan_b, state=AgentRunState.READY_FOR_REVIEW.value)
    run_c = AgentRun(id=uuid4(), issue_id=issue_c, plan_id=uuid4(), state=AgentRunState.WAIT_FOR_CI.value)
    run_without_ci = AgentRun(id=uuid4(), issue_id=uuid4(), plan_id=uuid4(), state=AgentRunState.WAIT_FOR_CI.value)
    prs = [
        PullRequest(id=uuid4(), run_id=run_a.id, pr_number=1, url="local://pr/1", status="ready_for_review", ci_status="success"),
        PullRequest(id=uuid4(), run_id=run_b.id, pr_number=2, url="local://pr/2", status="ready_for_review", ci_status="success"),
        PullRequest(id=uuid4(), run_id=run_c.id, pr_number=3, url="local://pr/3", status="draft", ci_status="failure"),
        PullRequest(id=uuid4(), run_id=run_without_ci.id, pr_number=4, url="local://pr/4", status="draft"),
    ]
    plans = [
        Plan(id=parent_plan_b, issue_id=issue_b, version=1, approval_status="approved", plan_json={"plan_id": str(parent_plan_b)}),
        Plan(
            id=revision_plan_b,
            issue_id=issue_b,
            version=2,
            approval_status="waiting",
            plan_json={"plan_id": str(revision_plan_b), "revision_parent_plan_id": str(parent_plan_b)},
        ),
    ]
    steps = [
        AgentStep(
            run_id=run_b.id,
            step_name=AgentRunState.WAIT_FOR_CI.value,
            output_json={"conclusion": "failure"},
            created_at=datetime(2026, 1, 1, tzinfo=UTC),
        ),
        AgentStep(
            run_id=run_b.id,
            step_name=AgentRunState.WAIT_FOR_CI.value,
            output_json={"conclusion": "success"},
            created_at=datetime(2026, 1, 2, tzinfo=UTC),
        ),
        AgentStep(
            run_id=run_c.id,
            step_name=AgentRunState.WAIT_FOR_CI.value,
            output_json={"conclusion": "failure"},
            created_at=datetime(2026, 1, 1, tzinfo=UTC),
        ),
    ]

    metrics = CIMetricsCalculator().calculate(
        pull_requests=prs,
        runs=[run_a, run_b, run_c, run_without_ci],
        plans=plans,
        steps=steps,
    )

    assert metrics.ci_total_prs == 3
    assert metrics.ci_successful_prs == 2
    assert metrics.ci_failed_prs == 1
    assert metrics.ci_pass_rate == 0.6667
    assert metrics.ci_first_run_pass_count == 1
    assert metrics.ci_first_run_ci_pass_rate == 0.3333
    assert metrics.ci_revision_fixup_attempts == 1
    assert metrics.ci_revised_pr_count == 1
    assert metrics.ci_pass_after_revision_count == 1
    assert metrics.ci_pass_after_revision_rate == 1.0


@pytest.mark.parametrize(("states", "expected"), [
    ([], "pending"),
    (["success", "in_progress"], "pending"),
    (["success", "queued", "failure"], "failure"),
    (["action_required", "pending"], "failure"),
    (["neutral", "skipped"], "skipped"),
    (["success", "skipped", "neutral"], "success"),
    (["cancelled", "success"], "cancelled"),
    (["success", "future_type"], "unknown"),
    (["success", "error"], "failure"),
])
def test_checks_require_complete_evidence_for_the_published_commit(states, expected):
    from app.services.ci_analyzer import check_conclusion

    evidence = {**FAILURE, "checks": [{"status": state} for state in states]}
    assert check_conclusion(evidence) == expected
    assert check_conclusion({**evidence, "head": "b" * 40}) == "unknown"
    assert check_conclusion({**evidence, "warnings": ["missing statuses"]}) != "success"


@pytest.mark.parametrize("kind", ["workflow_run", "check_run", "check_suite"])
def test_sanitized_webhooks_preserve_check_binding(kind):
    from app.services.github_ingestion import _minimized_webhook_payload
    from app.services.github_webhooks import GitHubEventNormalizer

    body = {
        "installation": {"id": 145}, "repository": {"owner": {"login": "dev"}, "name": "demo"},
        kind: {"name": "checks", "id": 33, "head_sha": "c" * 40, "conclusion": "failure",
               "pull_requests": [{"number": 8}], "not_needed": "omit this"},
    }
    compact = _minimized_webhook_payload(event_type=kind, payload=body)
    assert "not_needed" not in compact[kind]
    normalized = GitHubEventNormalizer().normalize(kind, compact)
    assert normalized.head_sha == body[kind]["head_sha"] and normalized.pull_request_number == 8


@pytest.mark.parametrize("trusted", [False, True])
def test_pasted_logs_and_metadata_only_refreshes_do_not_invoke_a_provider(trusted):
    run = AgentRun(id=uuid4(), issue_id=uuid4(), plan_id=uuid4(), state="WAIT_FOR_CI")
    pr = PullRequest(id=uuid4(), run_id=run.id, pr_number=12, url="https://github.com/dev/demo/pull/12",
                     status="waiting", ci_status="pending")
    plan = Plan(id=run.plan_id, issue_id=run.issue_id, plan_json=_plan_payload(str(run.plan_id), str(run.issue_id)))
    db = FakeDb(run=run, pr=pr, plan=plan)
    analyzer = CIAnalyzer()
    analyzer.summary_with_model = AsyncMock(side_effect=AssertionError("Unexpected provider access"))
    result = asyncio.run(analyzer.analyze_pr(
        db, pr_id=pr.id, request=CIAnalysisRequest(conclusion="failure", log_text="ERROR tests/test_demo.py failed"),
        trusted_evidence=trusted, github=FAILURE if trusted else None,
        analyze_log=not trusted,
    ))
    assert result.root_cause == "ERROR tests/test_demo.py failed"
    assert pr.ci_status == ("failure" if trusted else "pending")
    assert db.steps[0].step_name == ("WAIT_FOR_CI" if trusted else "CI_SIMULATION")
    analyzer.summary_with_model.assert_not_awaited()
