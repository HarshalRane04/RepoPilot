from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import AgentRun, Plan
from app.db.session import get_db
from app.services.auth import CurrentUser, get_current_user
from app.services.authorization import require_repository_access
from app.services.model_gateway import ModelProviderError
from app.services.planning import PlanningService
from app.services.report_links import task_reference_url
from app.services.security_envelope import rate_limit
from app.services.source_identity import current_index, require_indexed_source
from app.services.tasks import create_task, latest_triage, triage_task

router = APIRouter()


class PromptSubmitRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    repository_id: UUID | None = None
    request_id: UUID | None = None
    title: str = Field(min_length=4, max_length=180)
    prompt: str = Field(min_length=8, max_length=8000)
    auto_plan: bool = False
    reference_url: str | None = Field(default=None, max_length=2048)

    @field_validator("reference_url")
    @classmethod
    def normalize_reference(cls, value: str | None) -> str | None:
        return task_reference_url(value) if value is not None else None


@router.post("", status_code=202)
async def submit_prompt(
    request: PromptSubmitRequest,
    _rate_limit: None = Depends(rate_limit("prompts", limit_attr="rate_limit_expensive_per_minute")),
    db: AsyncSession = Depends(get_db),
    current_user: CurrentUser = Depends(get_current_user),
) -> dict[str, object]:
    if request.repository_id is None:
        raise HTTPException(status_code=422, detail="Choose an indexed repository or start with the sample project.")
    repository = await require_repository_access(db, repository_id=request.repository_id, current_user=current_user, action="write")
    try:
        require_indexed_source(await current_index(db, repository.id))
        issue, created = await create_task(
            db, repository=repository, title=request.title, body=request.prompt,
            actor=current_user.username, request_id=request.request_id, reference_url=request.reference_url,
        )
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

    plan_payload = None
    if created:
        run, triage = await triage_task(db, issue=issue, actor=current_user.username)
        await db.commit()
    else:
        run = await db.scalar(
            select(AgentRun).where(AgentRun.issue_id == issue.id)
            .order_by(AgentRun.started_at.desc(), AgentRun.id.desc()).limit(1)
        )
        if run is None:
            raise HTTPException(status_code=409, detail="This task has no run. Open it from the inbox.")
        triage = await latest_triage(db, issue.id)
        if run.plan_id and (existing := await db.get(Plan, run.plan_id)):
            plan_payload = {"plan_id": str(existing.id), "run_id": str(run.id), "plan": existing.plan_json}
    response = {
        "status": "accepted" if created else "existing",
        "issue": {
            "id": str(issue.id), "number": issue.number, "title": issue.title,
            "status": issue.status, "risk_score": issue.risk_score, "issue_type": issue.issue_type,
        },
        "run": {"id": str(run.id), "state": run.state},
        "triage": triage,
        "plan": plan_payload,
        "plan_error": None,
    }
    if created and request.auto_plan and issue.status == "agent_ready":
        try:
            plan, plan_run = await PlanningService().generate_plan(db, issue_id=issue.id)
            response["plan"] = {"plan_id": str(plan.id), "run_id": str(plan_run.id), "plan": plan.plan_json}
        except (ValueError, ModelProviderError) as exc:
            await db.rollback()
            response["plan_error"] = (
                "Planning failed. Check the model and provider settings, then retry from the task."
                if isinstance(exc, ModelProviderError)
                else "Planning failed. Review the task and repository snapshot, then retry."
            )
    return response
