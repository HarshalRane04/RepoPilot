"""Turn developer input into a traceable, editable task without touching GitHub."""

from uuid import UUID, uuid4, uuid5

from repopilot_contracts import AgentRunState
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.db.models import AgentRun, AgentStep, Issue, Repository, utc_now
from app.services.audit import record_audit
from app.services.report_links import check_reference
from app.services.runtime_secrets import effective_settings
from app.services.security_envelope import redact_data, redact_text, stable_json_hash
from app.services.triage import TriageService

TRIAGE_STATES = {
    "plan": ("agent_ready", AgentRunState.WAIT_FOR_APPROVAL.value),
    "human_review": ("needs_human_review", AgentRunState.POLICY_REVIEW_PLAN.value),
    "reject": ("rejected", AgentRunState.REJECTED.value),
    "ask_info": ("needs_info", AgentRunState.NEEDS_INFO.value),
}


def task_reference(number: int) -> str:
    return f"task T-{abs(number)}" if number < 0 else f"issue #{number}"


async def create_task(
    db: AsyncSession, *, repository: Repository, title: str, body: str, actor: str, request_id: UUID | None = None,
    reference_url: str | None = None,
) -> tuple[Issue, bool]:
    """Reserve a negative number for web tasks so future GitHub issues never collide."""
    identity = uuid5(repository.id, f"{actor}:{request_id}") if request_id else uuid4()
    title = redact_text(title.strip())[:180]
    body = redact_text(body.strip())[:8000]
    await db.execute(select(Repository.id).where(Repository.id == repository.id).with_for_update())
    if request_id:
        previous = await db.get(Issue, identity)
        if previous is not None:
            if previous.title != title or previous.body_text != body or previous.reference_url != reference_url:
                raise ValueError("This submission already exists with different content. Refresh the task before editing.")
            return previous, False
    current = await db.scalar(select(func.min(Issue.number)).where(Issue.repository_id == repository.id))
    issue = Issue(
        id=identity, repository_id=repository.id, number=min(0, current or 0) - 1,
        title=title, body_hash=stable_json_hash(body), body_text=body, status="new", reference_url=reference_url,
    )
    db.add(issue)
    await db.flush()
    return issue, True


async def triage_task(
    db: AsyncSession, *, issue: Issue, actor: str, run: AgentRun | None = None, update: str | None = None
) -> tuple[AgentRun, dict]:
    if update is not None:
        issue.body_text = redact_text(update.strip())[:8000]
        issue.body_hash = stable_json_hash(issue.body_text)
    if run is None:
        run = AgentRun(issue_id=issue.id, state=AgentRunState.TRIAGE_ISSUE.value, model_used=effective_settings(settings).model_name)
        db.add(run)
        await db.flush()
    service = TriageService()
    if check_reference(issue.reference_url):
        result = service.triage_check(issue_id=str(issue.id), title=issue.title, body=issue.body_text or "")
    else:
        result = await service.triage_with_model(
            db, run_id=run.id, issue_id=str(issue.id), title=issue.title, body=issue.body_text or "",
        )
    issue.issue_type = result.issue_type.value
    issue.complexity = result.complexity.value
    issue.risk_score = result.risk_score
    issue.status, run.state = TRIAGE_STATES.get(result.recommended_action, TRIAGE_STATES["ask_info"])
    if run.state == "REJECTED":
        run.completed_at = utc_now()
    triage = redact_data(result.model_dump(mode="json"))
    db.add(AgentStep(
        run_id=run.id,
        step_name=AgentRunState.TRIAGE_ISSUE.value,
        input_hash=stable_json_hash({"title": issue.title, "prompt": issue.body_text}),
        output_json=triage,
        status="succeeded",
    ))
    await record_audit(
        db, actor_type="user", actor_id=actor, action="prompt.updated" if update is not None else "prompt.submitted",
        entity_type="issue", entity_id=str(issue.id),
        metadata={"run_id": str(run.id), "repository_id": str(issue.repository_id), "recommended_action": result.recommended_action},
    )
    return run, triage


async def latest_triage(db: AsyncSession, issue_id: UUID) -> dict | None:
    return await db.scalar(
        select(AgentStep.output_json).join(AgentRun, AgentStep.run_id == AgentRun.id)
        .where(AgentRun.issue_id == issue_id, AgentStep.step_name == "TRIAGE_ISSUE", AgentStep.status == "succeeded")
        .order_by(AgentStep.created_at.desc(), AgentStep.id.desc()).limit(1)
    )
