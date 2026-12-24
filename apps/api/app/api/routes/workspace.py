"""Read models for the inbox and the live agent view. Large evidence is loaded on demand."""

from collections import defaultdict
from datetime import timedelta
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import String, case, cast, func, or_, select, true
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only

from app.api.routes.issues import _issue_response, get_issue
from app.api.routes.repos import _repository_payloads
from app.services.review_evidence import reviewer_key
from app.core.config import settings
from app.db.models import (
    AgentRun, AgentStep, Installation, Issue, LLMTrace, PatchReview, Plan, PullRequest, Repository, SecurityFinding, ValidationResult, utc_now,
)
from app.db.session import get_db
from app.services.auth import CurrentUser, get_current_user
from app.services.authorization import require_role, require_run_access
from app.services.evidence_state import REVIEW_STEPS, reviewed_validation, security_scan_evidence_summary
from app.services.local_projects import local_project_blocker
from app.services.pull_ci import ci_for_pull
from app.services.run_scope import edit_origin, run_scope
from app.services.runtime_secrets import effective_settings
from app.services.security_envelope import redact_text

router = APIRouter()
View = Literal["all", "attention", "active", "review", "waiting", "done", "blocked"]
GROUPS = {
    "attention": ["needs_info", "needs_plan", "needs_edits", "investigating", "approval", "ready", "blocked"],
    "active": ["running", "queued"],
    "review": ["local_review", "ready_for_review", "publish"],
    "waiting": ["ci"],
    "done": ["reviewed", "investigated", "cancelled", "closed", "rejected"],
    "blocked": ["blocked"],
}


def _inbox(repository_ids: list[UUID] | None, search: str, *, issue_id: UUID | None = None, attempt: AgentRun | None = None):
    # Limit joins before touching history. In particular, never select plan_json,
    # issue bodies, embeddings, model responses or tool output for a list.
    run = select(
        AgentRun.id, AgentRun.state, AgentRun.started_at, AgentRun.completed_at,
        AgentRun.total_cost, AgentRun.total_tokens, AgentRun.model_used,
    ).where(AgentRun.issue_id == Issue.id, AgentRun.id == attempt.id if attempt else true()).order_by(
        AgentRun.started_at.desc(), AgentRun.id.desc()
    ).limit(1).correlate(Issue).lateral("latest_run")
    needs_edits = case((Plan.approval_status.in_(("waiting", "draft")), or_(
        Plan.plan_json["execution_blocker"].as_string().is_not(None),
        Plan.plan_json["policy_decision"]["decision"].as_string().in_(("deny", "escalate")),
    )), else_=False)
    # Distinguish a linked job investigation from a patch that needs edits.
    # Inspect these fields only for a pending check task, including older plans.
    investigating = case((
        Plan.approval_status.in_(("waiting", "draft")) & Issue.reference_url.like("https://github.com/%/pull/%/checks%"),
        Plan.plan_json["execution_blocker"].as_string().is_not(None)
        & Plan.plan_json["proposal"].is_(None) & Plan.plan_json["commands_to_run"][0].as_string().is_(None),
    ), else_=False)
    plan = select(
        Plan.id, Plan.approval_status, Plan.version, needs_edits.label("needs_edits"), investigating.label("investigating"),
        func.left(Plan.plan_json["source"]["commit_sha"].as_string(), 64).label("source_ref"),
    ).where(
        Plan.issue_id == Issue.id, Plan.id == attempt.plan_id if attempt else true(),
    ).order_by(
        Plan.version.desc(), Plan.id.desc()
    ).limit(1).correlate(Issue).lateral("latest_plan")
    step = select(AgentStep.step_name, AgentStep.status, AgentStep.created_at).where(
        AgentStep.run_id == run.c.id
    ).order_by(AgentStep.created_at.desc(), AgentStep.id.desc()).limit(1).correlate(run).lateral("last_event")
    dispatch = select(AgentStep.status, AgentStep.created_at).where(
        AgentStep.run_id == run.c.id, AgentStep.step_name == "ORCHESTRATE_RUN",
    ).order_by(AgentStep.created_at.desc(), AgentStep.id.desc()).limit(1).correlate(run).lateral("dispatch")
    pr = select(
        PullRequest.id, case((PullRequest.url.startswith("local://"), None), else_=ci_for_pull()).label("ci_status"),
        PullRequest.pr_number, PullRequest.url,
    ).where(
        PullRequest.run_id == run.c.id
    ).order_by(PullRequest.created_at.desc(), PullRequest.id.desc()).limit(1).correlate(run).lateral("latest_pr")
    state = run.c.state
    is_local = pr.c.url.startswith("local://")
    stale = utc_now() - timedelta(seconds=settings.run_orchestration_stale_seconds)
    status = case(
        (state == "CANCELLED", "cancelled"),
        (state == "LOCAL_REVIEWED", "reviewed"),
        (state == "INVESTIGATED", "investigated"),
        (state == "MERGED_OR_CLOSED", "closed"),
        (or_(state == "REJECTED", plan.c.approval_status == "rejected"), "rejected"),
        (or_(state == "FAILED", dispatch.c.status.in_(["failed", "blocked"])), "blocked"),
        (dispatch.c.status.in_(["queued", "running"]) & (dispatch.c.created_at < stale), "blocked"),
        (state == "LOCAL_REVIEW", "local_review"),
        (state == "PUBLISH_REVIEW", "publish"),
        ((state == "READY_FOR_REVIEW") & (pr.c.ci_status == "success"), "ready_for_review"),
        (pr.c.ci_status.in_(["failure", "failed", "error", "timed_out", "cancelled"]), "blocked"),
        ((state == "WAIT_FOR_CI") & is_local, "local_review"),
        (state.in_(["READY_FOR_REVIEW", "WAIT_FOR_CI"]), "ci"),
        (dispatch.c.status.in_(["queued", "running"]), dispatch.c.status),
        (state.in_(["NEEDS_INFO", "POLICY_REVIEW_PLAN"]), "needs_info"),
        (or_(state.is_(None), state.in_(["WAIT_FOR_APPROVAL", "TRIAGE_ISSUE"])) & plan.c.id.is_(None), "needs_plan"),
        ((state == "WAIT_FOR_APPROVAL") & plan.c.investigating, "investigating"),
        (plan.c.approval_status.in_(["waiting", "draft"]) & plan.c.needs_edits, "needs_edits"),
        (plan.c.approval_status.in_(["waiting", "draft"]), "approval"),
        (state == "WAIT_FOR_APPROVAL", "ready"),
        else_="running",
    )
    statement = (
        select(
            Issue.id, Issue.title, Issue.reference_url, Issue.number, Issue.repository_id, Issue.issue_type, Issue.risk_score, Issue.created_at,
            func.coalesce(step.c.created_at, run.c.started_at, Issue.created_at).label("updated_at"),
            status.label("status"), plan.c.id.label("plan_id"), plan.c.approval_status, plan.c.version,
            run.c.id.label("run_id"), state, run.c.started_at, run.c.completed_at, run.c.total_tokens, run.c.total_cost,
            run.c.model_used, step.c.step_name.label("latest_step"), step.c.status.label("latest_step_status"),
            dispatch.c.status.label("dispatch"), dispatch.c.created_at.label("dispatched_at"),
            pr.c.id.label("pr_id"), func.abs(pr.c.pr_number).label("pr_number"), pr.c.ci_status, is_local.label("local"),
        )
        .select_from(Issue)
        .outerjoin(run, true()).outerjoin(plan, true()).outerjoin(step, true())
        .outerjoin(dispatch, true()).outerjoin(pr, true())
    )
    if issue_id:
        statement = statement.where(Issue.id == issue_id)
    if repository_ids:
        statement = statement.where(Issue.repository_id.in_(repository_ids))
    if search:
        statement = statement.join(Repository, Issue.repository_id == Repository.id)
        terms = [Issue.title.icontains(search, autoescape=True), Issue.reference_url.icontains(search, autoescape=True),
                 (Repository.owner + "/" + Repository.name).icontains(search, autoescape=True)]
        number = search.casefold().removeprefix("t-").removeprefix("#")
        if number.isdigit() and number.isascii() and len(number) <= 9:
            terms.extend([func.abs(Issue.number) == int(number), func.abs(pr.c.pr_number) == int(number)])
        if len(search) >= 6:
            terms.append(plan.c.source_ref.istartswith(search, autoescape=True))
            terms.extend([cast(value, String).istartswith(search, autoescape=True) for value in (Issue.id, run.c.id)])
        statement = statement.where(or_(*terms))
    return statement.cte("tasks").prefix_with("MATERIALIZED")


def _visible_tasks(page):
    # Decompress large JSON proposals only for the requested page. Searching
    # by revision still filters the complete inbox before ordering and paging.
    return select(
        page, func.left(Plan.plan_json["source"]["commit_sha"].as_string(), 64).label("source_ref"),
        edit_origin().label("edit_origin"),
    ).select_from(page.outerjoin(Plan, Plan.id == page.c.plan_id)).subquery("visible_tasks")


async def _with_stages(db: AsyncSession, items: list[dict]) -> list[dict]:
    """Batch only visible runs. A transition alone never proves a check passed."""
    by_run = {item["run_id"]: item for item in items if item["run_id"]}
    if not by_run:
        return items
    stages = (
        "IMPORT_CHANGE", "TRIAGE_ISSUE", "GENERATE_PLAN", "POLICY_REVIEW_PLAN", "ORCHESTRATE_RUN",
        "CREATE_BRANCH", "IMPLEMENT_PATCH", "GENERATE_TESTS", "RUN_LOCAL_VALIDATION", "VALIDATION_COMPLETE", "RUN_SECURITY_CHECKS",
        "OPEN_DRAFT_PR", "WAIT_FOR_CI", "LOCAL_REVIEW", "PUBLISH_REVIEW", "READY_FOR_REVIEW", "LOCAL_REVIEWED",
    )
    rows = await db.execute(
        select(
            AgentStep.run_id, AgentStep.step_name,
            func.min(AgentStep.created_at), func.max(AgentStep.created_at),
        ).where(AgentStep.run_id.in_(by_run), AgentStep.step_name.in_(stages))
        .group_by(AgentStep.run_id, AgentStep.step_name)
        .order_by(func.max(AgentStep.created_at))
    )
    for run_id, name, start, _ in rows:
        item = by_run[run_id]
        if name == "ORCHESTRATE_RUN":
            item["queued_at"] = start
        else:
            item.setdefault("stages", []).append(name)
    await _work_details(db, by_run)
    return items


def _step_reason():
    output = AgentStep.output_json
    return func.coalesce(
        AgentStep.error, output["blocked_reason"].as_string(), output["error"].as_string(), output["reason"].as_string(),
        output["detail"]["implementation"]["blocked_reason"].as_string(), output["detail"]["security"]["summary"].as_string(),
    )


async def _work_details(db: AsyncSession, by_run: dict[UUID, dict]) -> None:
    """Read short command and blocker summaries only for visible runs that need them."""
    runs = [key for key, item in by_run.items() if item["status"] in {"blocked", "running"}]
    if not runs:
        return
    output = AgentStep.output_json
    rows = await db.execute(
        select(
            AgentStep.run_id, AgentStep.step_name, func.left(_step_reason(), 240),
            output["failure_stage"].as_string(),
            output["detail"]["implementation"]["validation"]["status"].as_string(),
            func.left(output["command"].as_string(), 160),
        ).where(
            AgentStep.run_id.in_(runs),
            AgentStep.step_name.in_(["ORCHESTRATE_RUN", "VALIDATION_STARTED"]),
        ).distinct(AgentStep.run_id, AgentStep.step_name)
        .order_by(AgentStep.run_id, AgentStep.step_name, AgentStep.created_at.desc(), AgentStep.id.desc())
    )
    for run_id, name, reason, stage, validation, command in rows:
        item = by_run[run_id]
        if name == "VALIDATION_STARTED":
            if command and item["latest_step"] == name:
                item["current_command"] = redact_text(command)
            continue
        if item["status"] != "blocked":
            continue
        if item["pr_id"] and not item["local"]:
            item["failure_stage"] = "ci"
            item["blocker"] = "GitHub checks need attention."
        elif item["dispatch"] in {"queued", "running"}:
            item["blocker"] = "The worker has not reported completion. Check services."
        else:
            if stage in {"edits", "checks"}:
                item["failure_stage"] = stage
            elif validation in {"failed", "blocked", "timed_out"} or item["state"] == "RUN_SECURITY_CHECKS":
                item["failure_stage"] = "checks"
            elif item["state"] == "IMPLEMENT_PATCH":
                item["failure_stage"] = "edits"
            if reason:
                item["blocker"] = redact_text(reason)


async def _queue(db: AsyncSession, *, repository_ids=None, search="", view="all", limit=40, offset=0, active_first=False):
    tasks = _inbox(repository_ids, search.strip())
    counts = select(
        func.count().label("all"),
        *(func.count().filter(tasks.c.status.in_(values)).label(key) for key, values in GROUPS.items()),
    ).select_from(tasks).subquery("counts")
    page = select(tasks)
    if view != "all":
        page = page.where(tasks.c.status.in_(GROUPS[view]))
    def ordering(columns):
        recent = [columns.updated_at.desc(), columns.id.desc()]
        if active_first:
            return [columns.status.in_(GROUPS["active"]).desc(), *recent]
        return recent

    page = _visible_tasks(page.order_by(*ordering(tasks.c)).offset(offset).limit(limit).subquery("page"))
    rows = (await db.execute(
        select(counts, page).select_from(counts.outerjoin(page, true()))
        .order_by(*ordering(page.c))
    )).mappings().all()
    totals = {key: rows[0][key] for key in ["all", *GROUPS]}
    return {
        "counts": totals, "total": totals[view], "offset": offset, "limit": limit,
        "items": await _with_stages(db, [{key: row[key] for key in page.c.keys()} for row in rows if row["id"]]),
    }


@router.get("")
async def get_workspace(
    db: AsyncSession = Depends(get_db), current_user: CurrentUser = Depends(get_current_user)
) -> dict:
    require_role(current_user, "viewer")
    config = effective_settings(settings)
    rows = await db.execute(
        select(Repository, Installation.github_installation_id)
        .join(Installation, Installation.id == Repository.installation_id)
        .order_by(Repository.created_at.desc())
    )
    repos = await _repository_payloads(db, rows.all(), include_legacy=False)
    return {
        "user": {
            "username": current_user.username, "role": current_user.role, "email": current_user.email,
            "mode": "github-oauth" if current_user.github_user_id else "local-dev-header-auth",
        },
        "runtime": {
            "environment": config.environment, "provider": config.model_provider, "model": config.model_name,
            "github_writes": config.github_writes_enabled, "sandbox": config.sandbox_backend,
            "local_blocker": local_project_blocker(config), "queue_enabled": config.enable_queue_dispatch,
        },
        "open_findings": await db.scalar(select(func.count()).select_from(SecurityFinding).where(SecurityFinding.status == "open")),
        "repositories": repos,
        "queue": await _queue(db),
    }


@router.get("/queue")
async def get_queue(
    repository_id: Annotated[list[UUID] | None, Query(max_length=64)] = None,
    q: Annotated[str, Query(max_length=120)] = "",
    view: View = "all",
    active_first: bool = False,
    limit: Annotated[int, Query(ge=1, le=100)] = 40,
    offset: Annotated[int, Query(ge=0)] = 0,
    db: AsyncSession = Depends(get_db), current_user: CurrentUser = Depends(get_current_user),
) -> dict:
    require_role(current_user, "viewer")
    return await _queue(db, repository_ids=repository_id, search=q, view=view, limit=limit, offset=offset, active_first=active_first)


def task_row(issue_id: UUID, attempt: AgentRun | None = None):
    """Use the same current version, run and status on every task surface."""
    return _visible_tasks(_inbox(None, "", issue_id=issue_id, attempt=attempt))


@router.get("/tasks/{issue_id}")
async def task_detail(
    issue_id: UUID, run_id: UUID | None = None,
    db: AsyncSession = Depends(get_db), current_user: CurrentUser = Depends(get_current_user),
) -> dict:
    """Use the same next-action rules for a deep link as for a row in the inbox."""
    issue = await get_issue(issue_id, current_user=current_user, db=db)
    attempt = None
    if run_id:
        attempt = await require_run_access(db, run_id=run_id, current_user=current_user)
        if attempt.issue_id != issue_id:
            raise HTTPException(status_code=404, detail="That run does not belong to this task.")
        plan = await db.get(Plan, attempt.plan_id) if attempt.plan_id else None
        record = await db.get(Issue, issue_id)
        issue = {
            **_issue_response(record, plan=plan, run=attempt),
            "repository": issue.get("repository"), "triage": issue.get("triage"),
        }
    task = (await db.execute(select(task_row(issue_id, attempt)))).mappings().one()
    # An ID is only a candidate for comparison. Patch verification and source
    # reconstruction run on demand, never in the polling or history query.
    digest = AgentStep.output_json["patch_hash"].as_string()
    captured = select(digest).where(
        AgentStep.run_id == AgentRun.id, AgentStep.step_name == "IMPLEMENT_PATCH", digest.is_not(None),
    ).order_by(AgentStep.created_at.desc(), AgentStep.id.desc()).limit(1).correlate(AgentRun).scalar_subquery()
    client = Plan.plan_json["coding_client"].as_string()
    history = (await db.execute(
        select(
            AgentRun.id, AgentRun.state, AgentRun.started_at, AgentRun.completed_at, AgentRun.plan_id, Plan.version,
            captured.label("captured_hash"), (Plan.approval_status == "revised").label("revised"),
            case((client.in_(("claude", "codex")), client)).label("coding_client"),
        ).outerjoin(Plan, Plan.id == AgentRun.plan_id).where(AgentRun.issue_id == issue_id)
        .order_by(AgentRun.started_at.desc(), AgentRun.id.desc()).limit(100)
    )).mappings().all()
    item, = await _with_stages(db, [dict(task)])
    return {"issue": issue, "task": item, "history": [dict(row) for row in history]}


@router.get("/runs/{run_id}")
async def run_activity(
    run_id: UUID, db: AsyncSession = Depends(get_db), current_user: CurrentUser = Depends(get_current_user)
) -> dict:
    """Small live timeline. Full traces and logs stay behind explicit inspection."""
    run = await require_run_access(db, run_id=run_id, current_user=current_user)
    output = AgentStep.output_json
    reason = _step_reason()
    rows = (await db.execute(
        select(
            AgentStep.id, AgentStep.step_name.label("name"), AgentStep.status, AgentStep.created_at,
            AgentStep.latency_ms, func.left(reason, 500).label("reason"), output["phase"].as_string().label("phase"),
            output["to_state"].as_string().label("transition"), output["duration_ms"].as_string().label("duration_ms"),
            func.left(output["arguments"]["path"].as_string(), 240).label("file"),
            func.left(func.coalesce(output["command"].as_string(), output["arguments"]["command"].as_string()), 240).label("command"),
            output["output"]["status"].as_string().label("outcome"),
        ).where(AgentStep.run_id == run.id).order_by(AgentStep.created_at.desc(), AgentStep.id.desc()).limit(201)
    )).mappings().all()
    traces = (await db.execute(
        select(
            LLMTrace.id, LLMTrace.agent_name, LLMTrace.mode, LLMTrace.provider, LLMTrace.model,
            LLMTrace.created_at, LLMTrace.cost, LLMTrace.tokens, LLMTrace.latency_ms,
            LLMTrace.metadata_json["cost_reported"].as_boolean().label("cost_reported"),
            LLMTrace.metadata_json["usage_in"].as_integer().label("input_tokens"),
            LLMTrace.metadata_json["usage_out"].as_integer().label("output_tokens"),
        ).where(LLMTrace.agent_run_id == run.id).order_by(LLMTrace.created_at.desc()).limit(100)
    )).mappings().all()
    return {
        "id": run.id, "issue_id": run.issue_id, "plan_id": run.plan_id, "state": run.state,
        "started_at": run.started_at, "completed_at": run.completed_at, "model": run.model_used,
        "total_tokens": run.total_tokens, "total_cost": run.total_cost, "truncated": len(rows) > 200,
        "events": [{k: redact_text(v) if isinstance(v, str) else v for k, v in row.items()} for row in reversed(rows[:200])],
        "models": [dict(row) for row in reversed(traces)],
        "scope": await run_scope(db, run),
    }


@router.get("/reviews")
async def review_inbox(
    repository_id: Annotated[list[UUID] | None, Query(max_length=64)] = None,
    q: Annotated[str, Query(max_length=120)] = "",
    mode: Literal["all", "local", "github", "pending", "closed"] = "all",
    ci: Literal["all", "success", "failure", "waiting", "none"] = "all",
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
    offset: Annotated[int, Query(ge=0)] = 0,
    db: AsyncSession = Depends(get_db), current_user: CurrentUser = Depends(get_current_user),
) -> dict:
    """Page through actual reviews, including previous attempts and drafts awaiting publication."""
    local = PullRequest.url.startswith("local://")
    remote = PullRequest.url.startswith("https://github.com/")
    closed = AgentRun.state.in_(["LOCAL_REVIEWED", "MERGED_OR_CLOSED"])
    result = ci_for_pull()
    waiting = result.is_(None) | result.in_(["pending", "queued", "in_progress", "unknown", "skipped"])
    status = case(
        ((PullRequest.status == "ready_for_review") & result.is_distinct_from("success"), "waiting"),
        else_=PullRequest.status,
    )
    statement = (
        select(
            AgentRun.id.label("run_id"), AgentRun.state, Issue.id.label("issue_id"), Issue.title,
            Issue.number, Issue.repository_id, PullRequest.id.label("pr_id"), result.label("ci_status"),
            status.label("status"), func.abs(PullRequest.pr_number).label("pr_number"), local.label("local"),
            func.coalesce(PullRequest.created_at, AgentRun.started_at).label("created_at"),
        ).select_from(AgentRun)
        .join(Issue, AgentRun.issue_id == Issue.id)
        .outerjoin(PullRequest, PullRequest.run_id == AgentRun.id)
        .where(or_(PullRequest.id.is_not(None), AgentRun.state == "PUBLISH_REVIEW"))
    )
    if repository_id:
        statement = statement.where(Issue.repository_id.in_(repository_id))
    if mode != "all":
        statement = statement.where({"local": local, "github": remote, "pending": ~closed, "closed": closed}[mode])
    if ci != "all":
        statement = statement.where({
            "success": remote & (result == "success"),
            "failure": remote & result.in_(["failure", "failed", "error", "timed_out", "cancelled"]),
            "waiting": remote & waiting,
            "none": result.is_(None),
        }[ci])
    if search := q.strip():
        statement = statement.join(Repository, Repository.id == Issue.repository_id)
        terms = [Issue.title.icontains(search, autoescape=True), Issue.reference_url.icontains(search, autoescape=True),
                 (Repository.owner + "/" + Repository.name).icontains(search, autoescape=True)]
        number = search.casefold().removeprefix("l-").removeprefix("#")
        if number.isdigit() and number.isascii() and len(number) <= 9:
            terms.append(func.abs(PullRequest.pr_number) == int(number))
        statement = statement.where(or_(*terms))
    matches = statement.cte("reviews")
    page = select(matches).order_by(matches.c.created_at.desc(), matches.c.run_id.desc()).limit(limit).offset(offset).subquery()
    # Select only the patch metadata, never the diff, plans or command output.
    patch = select(
        AgentStep.output_json["patch_hash"].as_string().label("patch_hash"),
        AgentStep.output_json["changed_files"].label("files"),
    ).where(
        AgentStep.run_id == page.c.run_id, AgentStep.step_name == "IMPLEMENT_PATCH",
        AgentStep.output_json["patch_hash"].as_string().is_not(None),
    ).order_by(AgentStep.created_at.desc(), AgentStep.id.desc()).limit(1).correlate(page).lateral("patch")
    count = select(func.count().label("total")).select_from(matches).subquery()
    rows = (await db.execute(
        select(
            count, page, patch, PatchReview.viewed_files,
            case((Plan.plan_json["source"].is_not(None), Plan.plan_json["commands_to_run"])).label("planned"),
        )
        .select_from(count.outerjoin(page, true()).outerjoin(patch, true()))
        .outerjoin(AgentRun, AgentRun.id == page.c.run_id)
        .outerjoin(Plan, Plan.id == AgentRun.plan_id)
        .outerjoin(PatchReview, (PatchReview.run_id == page.c.run_id) & (PatchReview.patch_hash == patch.c.patch_hash)
                   & (PatchReview.reviewer == reviewer_key(current_user)))
        .order_by(page.c.created_at.desc(), page.c.run_id.desc())
    )).mappings().all()
    payload = {"total": rows[0]["total"], "offset": offset, "limit": limit, "items": []}
    hashes = {r["run_id"]: r["patch_hash"] for r in rows if r["run_id"]}
    if not hashes:
        return payload
    validations, findings, scans = defaultdict(list), defaultdict(list), defaultdict(list)
    for check in await db.scalars(
        select(ValidationResult).where(ValidationResult.run_id.in_(hashes.keys()))
        .options(load_only(ValidationResult.run_id, ValidationResult.patch_hash, ValidationResult.status, ValidationResult.command))
    ):
        validations[check.run_id].append(check)
    for finding in await db.scalars(
        select(SecurityFinding).where(SecurityFinding.run_id.in_(hashes.keys()))
        .options(load_only(SecurityFinding.run_id, SecurityFinding.patch_hash, SecurityFinding.status))
    ):
        if finding.patch_hash == hashes[finding.run_id]:
            findings[finding.run_id].append(finding)
    for step in await db.scalars(select(AgentStep).where(
        AgentStep.run_id.in_(hashes.keys()), AgentStep.step_name.in_(REVIEW_STEPS)
    ).order_by(AgentStep.created_at, AgentStep.id)):
        scans[step.run_id].append(step)
    for row in rows:
        run_id = row["run_id"]
        digest = hashes[run_id]
        files = [entry for entry in (row["files"] or []) if isinstance(entry, dict)]
        viewed = set(row["viewed_files"] or [])
        validation, _ = reviewed_validation(
            validations[run_id], scans[run_id], patch_hash=digest, planned=row["planned"],
        )
        payload["items"].append({
            **{key: row[key] for key in page.c.keys()},
            "patch_hash": digest, "file_count": len(files),
            "viewed": sum(1 for f in files if f.get("path") in viewed),
            "additions": sum(int(f.get("additions") or 0) for f in files),
            "deletions": sum(int(f.get("deletions") or 0) for f in files),
            "validation": validation,
            "scan": security_scan_evidence_summary(scans[run_id], patch_hash=digest, findings=findings[run_id]),
            "open_findings": sum(f.status == "open" for f in findings[run_id]),
        })
    return payload
