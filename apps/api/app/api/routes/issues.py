from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import AgentRun, Issue, Plan, Repository
from app.db.session import get_db
from app.services.auth import CurrentUser, get_current_user
from app.services.authorization import require_issue_access, require_role
from app.services.latest import latest_ids
from app.services.planning import PlanningService
from app.services.security_envelope import rate_limit
from app.services.tasks import latest_triage, triage_task

router = APIRouter()


class TriageRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    body: str = Field(min_length=8, max_length=8000)


@router.get("")
async def list_issues(
    limit: int = Query(default=200, ge=1, le=500),
    current_user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[dict[str, object]]:
    require_role(current_user, "viewer")
    result = await db.execute(select(Issue).order_by(Issue.created_at.desc()).limit(limit))
    issues = result.scalars().all()
    if not issues:
        return []
    issue_ids = [issue.id for issue in issues]
    repository_ids = {issue.repository_id for issue in issues}
    repositories = await db.execute(select(Repository).where(Repository.id.in_(repository_ids)))
    repositories_by_id = {repository.id: repository for repository in repositories.scalars().all()}
    plans = await db.execute(
        select(Plan).where(Plan.id.in_(latest_ids(Plan, Plan.issue_id, Plan.version, Plan.issue_id.in_(issue_ids))))
    )
    latest_plans: dict[UUID, Plan] = {}
    for plan in plans.scalars().all():
        latest_plans.setdefault(plan.issue_id, plan)
    runs = await db.execute(
        select(AgentRun).where(AgentRun.id.in_(latest_ids(AgentRun, AgentRun.issue_id, AgentRun.started_at, AgentRun.issue_id.in_(issue_ids))))
    )
    latest_runs: dict[UUID, AgentRun] = {}
    for run in runs.scalars().all():
        if run.issue_id is not None:
            latest_runs.setdefault(run.issue_id, run)
    response: list[dict[str, object]] = []
    for issue in issues:
        response.append(
            _issue_response(
                issue,
                repository=repositories_by_id.get(issue.repository_id),
                plan=latest_plans.get(issue.id),
                run=latest_runs.get(issue.id),
            )
        )
    return response


@router.post("/{issue_id}/plan", status_code=202)
async def generate_issue_plan(
    issue_id: UUID,
    _rate_limit: None = Depends(rate_limit("issue-plan", limit_attr="rate_limit_expensive_per_minute")),
    current_user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, object]:
    try:
        issue = await require_issue_access(db, issue_id=issue_id, current_user=current_user, action="write")
        plan, run = await PlanningService().generate_plan(db, issue_id=issue.id)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {
        "status": "waiting_for_approval",
        "issue_id": str(issue_id),
        "plan_id": str(plan.id),
        "run_id": str(run.id),
        "plan": plan.plan_json,
    }


@router.get("/{issue_id}")
async def get_issue(
    issue_id: UUID,
    current_user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, object]:
    issue = await require_issue_access(db, issue_id=issue_id, current_user=current_user, action="read")
    repository = await db.get(Repository, issue.repository_id)
    plan = await _latest_plan_for_issue(db, issue)
    run = await _latest_run_for_issue(db, issue)
    response = _issue_response(issue, repository=repository, plan=plan, run=run)
    response["triage"] = await latest_triage(db, issue.id)
    return response


@router.post("/{issue_id}/triage")
async def triage_issue(
    issue_id: UUID,
    request: TriageRequest,
    _rate_limit: None = Depends(rate_limit("triage", limit_attr="rate_limit_expensive_per_minute")),
    current_user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, object]:
    issue = await require_issue_access(db, issue_id=issue_id, current_user=current_user, action="write")

    issue = await db.get(Issue, issue.id, with_for_update=True, populate_existing=True)
    if await _latest_plan_for_issue(db, issue):
        raise HTTPException(status_code=409, detail="A plan already exists. Open the plan to request changes.")
    run = await _latest_run_for_issue(db, issue)
    if run and run.state not in {"NEEDS_INFO", "POLICY_REVIEW_PLAN", "WAIT_FOR_APPROVAL", "TRIAGE_ISSUE"}:
        raise HTTPException(status_code=409, detail="This task is no longer waiting for details.")
    run, result = await triage_task(db, issue=issue, actor=current_user.username, run=run, update=request.body)
    await db.commit()
    response = _issue_response(issue, run=run)
    response["triage"] = result
    return response


async def _latest_plan_for_issue(db: AsyncSession, issue: Issue) -> Plan | None:
    result = await db.execute(
        select(Plan).where(Plan.issue_id == issue.id).order_by(Plan.version.desc()).limit(1)
    )
    return result.scalars().first()


async def _latest_run_for_issue(db: AsyncSession, issue: Issue) -> AgentRun | None:
    result = await db.execute(
        select(AgentRun).where(AgentRun.issue_id == issue.id).order_by(AgentRun.started_at.desc()).limit(1)
    )
    return result.scalars().first()


def _issue_response(
    issue: Issue,
    *,
    repository: Repository | None = None,
    plan: Plan | None = None,
    run: AgentRun | None = None,
) -> dict[str, object]:
    response: dict[str, object] = {
        "id": str(issue.id),
        "repository_id": str(issue.repository_id),
        "number": issue.number,
        "title": issue.title,
        "body_text": issue.body_text,
        "reference_url": issue.reference_url,
        "issue_type": issue.issue_type,
        "complexity": issue.complexity,
        "risk_score": issue.risk_score,
        "status": issue.status,
        "created_at": issue.created_at,
    }
    if repository is not None:
        response["repository"] = {
            "id": str(repository.id),
            "owner": repository.owner,
            "name": repository.name,
            "default_branch": repository.default_branch,
            "last_indexed_sha": repository.last_indexed_sha,
        }
    if plan is not None:
        response["plan"] = {
            "id": str(plan.id),
            "approval_status": plan.approval_status,
            "version": plan.version,
            "approved_at": plan.approved_at,
            "plan": plan.plan_json,
        }
    if run is not None:
        response["run"] = {
            "id": str(run.id),
            "state": run.state,
            "total_tokens": run.total_tokens,
            "total_cost": run.total_cost,
            "cost_currency": "USD",
            "started_at": run.started_at,
            "completed_at": run.completed_at,
        }
    return response
