from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from repopilot_contracts import (
    AgentRunDetailResponse,
    AgentRunListItem,
    AgentRunState,
    DraftPullRequestRequest,
    ImplementationRunRequest,
    RunTraceResponse,
    SandboxCommandRequest,
    SecurityScanRequest,
    ToolCallRequest,
)
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only

from app.services.latest import latest_ids

from app.core.config import settings
from app.db.models import AgentRun, AgentStep, Issue, LLMTrace, Plan, RepositoryIndex, ValidationResult as DbValidationResult
from app.db.session import get_db
from app.services.artifacts import ArtifactStore
from app.services.audit import record_audit
from app.services.draft_pr import DraftPullRequestService
from app.services.auth import CurrentUser, get_current_user
from app.services.authorization import require_role, require_run_access
from app.services.implementation_agent import ImplementationAgent
from app.services.observability import ObservabilityService
from app.services.planning import approved_plan_hash_matches, verify_plan_model
from app.services.queue_health import dispatch_blocker, worker_status
from app.services.source_identity import current_index, require_indexed_source, verify_plan_source
from app.services.run_orchestrator import RunOrchestrationError, RunOrchestrator
from app.services.sandbox import SandboxRunner
from app.services.security_envelope import rate_limit, redact_text, stable_json_hash
from app.services.security_scanner import SecurityScanner
from app.services.state_machine import InvalidStateTransition, next_states, transition_run
from app.services.tools import ToolExecutor
from app.worker.tasks import execute_agent_run_task

router = APIRouter()

MANUAL_RUN_TOOL_ALLOWLIST = {
    "repo.grep",
    "repo.list_files",
    "repo.read_file",
    "repo.read_files",
    "repo.search_context",
    "repo.summarize_tree",
    "run.get_trace",
    "run.next_states",
    "security.explain_findings",
    "workspace.diff",
}


class RunToolCallBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tool_name: str
    arguments: dict[str, Any] = Field(default_factory=dict)


class RunToolCallBatchBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tool_calls: list[RunToolCallBody] = Field(min_length=1, max_length=20)


@router.get("", response_model=list[AgentRunListItem])
async def list_runs(
    limit: int = 50,
    current_user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[dict[str, object]]:
    require_role(current_user, "viewer")
    # Keep the three-query list operation. No live traces means no reported spend.
    selected = select(AgentRun.id).order_by(AgentRun.started_at.desc(), AgentRun.id.desc()).limit(min(max(limit, 1), 200)).cte()
    coverage = (
        select(
            LLMTrace.agent_run_id,
            func.bool_and(func.coalesce(LLMTrace.metadata_json["cost_reported"].as_boolean(), LLMTrace.cost > 0)).label("reported"),
        )
        .where(LLMTrace.mode == "live", LLMTrace.agent_run_id.in_(select(selected.c.id)))
        .group_by(LLMTrace.agent_run_id).subquery()
    )
    runs = (await db.execute(
        select(AgentRun, coverage.c.reported).join(selected, selected.c.id == AgentRun.id)
        .outerjoin(coverage, coverage.c.agent_run_id == AgentRun.id)
        .order_by(AgentRun.started_at.desc(), AgentRun.id.desc())
    )).all()
    if not runs:
        return []
    run_ids = [run.id for run, _ in runs]
    step_rows = await db.execute(
        select(AgentStep).options(load_only(AgentStep.run_id, AgentStep.step_name, AgentStep.status))
        .where(AgentStep.id.in_(latest_ids(AgentStep, AgentStep.run_id, AgentStep.created_at, AgentStep.run_id.in_(run_ids))))
    )
    latest_steps: dict[UUID, AgentStep] = {}
    for step in step_rows.scalars().all():
        latest_steps.setdefault(step.run_id, step)
    validation_rows = await db.execute(
        select(DbValidationResult).options(load_only(DbValidationResult.run_id, DbValidationResult.status))
        .where(DbValidationResult.run_id.in_(run_ids))
    )
    validations_by_run: dict[UUID, list[DbValidationResult]] = {}
    for validation in validation_rows.scalars().all():
        validations_by_run.setdefault(validation.run_id, []).append(validation)
    response: list[dict[str, object]] = []
    for run, reported in runs:
        step = latest_steps.get(run.id)
        validation_list = validations_by_run.get(run.id, [])
        response.append(
            {
                "id": str(run.id),
                "issue_id": str(run.issue_id) if run.issue_id else None,
                "plan_id": str(run.plan_id) if run.plan_id else None,
                "state": run.state,
                "model_used": run.model_used,
                "total_tokens": run.total_tokens,
                "total_cost": run.total_cost,
                "cost_reported": reported,
                "started_at": run.started_at,
                "completed_at": run.completed_at,
                "latest_step": step.step_name if step else None,
                "latest_step_status": step.status if step else None,
                "validation_statuses": [validation.status for validation in validation_list],
            }
        )
    return response


@router.post("/{run_id}/start", status_code=202)
async def start_run(
    run_id: UUID,
    current_user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, str]:
    run = await require_run_access(db, run_id=run_id, current_user=current_user, action="write")
    await _require_approved_plan(db, run)
    try:
        await transition_run(
            db,
            run=run,
            next_state="CREATE_BRANCH",
            actor_type="user",
            reason="Approved implementation run was started.",
        )
    except InvalidStateTransition as exc:
        raise HTTPException(status_code=409, detail={"error": str(exc), "next_states": next_states(run.state)}) from exc
    await db.commit()
    return {
        "status": "accepted",
        "run_id": str(run_id),
        "message": "Run moved to CREATE_BRANCH and is ready for implementation, generated tests, and sandbox validation.",
    }


@router.post("/{run_id}/execute", status_code=202)
async def execute_run_to_external_boundary(
    run_id: UUID,
    _rate_limit: None = Depends(rate_limit("run-orchestration", limit_attr="rate_limit_expensive_per_minute")),
    current_user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, str]:
    run = await require_run_access(db, run_id=run_id, current_user=current_user, action="write")
    run = await _require_dispatchable(db, run)
    if run.state not in {AgentRunState.WAIT_FOR_APPROVAL.value, AgentRunState.CREATE_BRANCH.value}:
        raise HTTPException(status_code=409, detail=f"Run cannot be orchestrated from state {run.state}.")
    active = await db.scalar(
        select(AgentStep)
        .where(
            AgentStep.run_id == run.id,
            AgentStep.step_name == "ORCHESTRATE_RUN",
        )
        .order_by(AgentStep.created_at.desc())
        .limit(1)
    )
    if active is not None and active.status in {"queued", "running"}:
        raise HTTPException(status_code=409, detail="Run execution is already queued or running.")
    db.add(
        AgentStep(
            run_id=run.id,
            step_name="ORCHESTRATE_RUN",
            output_json={"phase": "queued", "target_boundary": "REVIEW"},
            status="queued",
        )
    )
    await record_audit(
        db,
        actor_type="user",
        actor_id=current_user.username,
        action="run.orchestration_queued",
        entity_type="agent_run",
        entity_id=str(run.id),
        metadata={"target_boundary": "REVIEW"},
    )
    await db.commit()
    try:
        execute_agent_run_task.delay(str(run.id), current_user.username)
    except Exception as exc:
        db.add(
            AgentStep(
                run_id=run.id,
                step_name="ORCHESTRATE_RUN",
                output_json={"phase": "queue_failed"},
                status="failed",
                error="Run queue was unavailable.",
            )
        )
        await db.commit()
        raise HTTPException(status_code=503, detail="Run queue is unavailable; no execution was started.") from exc
    return {
        "status": "queued",
        "run_id": str(run.id),
        "message": "Queued implementation and checks. Publishing to GitHub requires a separate action.",
    }


@router.post("/{run_id}/retry", status_code=202)
async def retry_blocked_run(
    run_id: UUID,
    _rate_limit: None = Depends(rate_limit("run-orchestration", limit_attr="rate_limit_expensive_per_minute")),
    current_user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, str]:
    run = await require_run_access(db, run_id=run_id, current_user=current_user, action="write")
    await _require_dispatchable(db, run)
    try:
        retry_run = await RunOrchestrator().create_retry_run(db, run_id=run_id, actor_id=current_user.username)
    except RunOrchestrationError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    db.add(
        AgentStep(
            run_id=retry_run.id,
            step_name="ORCHESTRATE_RUN",
            output_json={"phase": "queued", "target_boundary": "REVIEW", "retry_of_run_id": str(run_id)},
            status="queued",
        )
    )
    await db.commit()
    try:
        execute_agent_run_task.delay(str(retry_run.id), current_user.username)
    except Exception as exc:
        db.add(
            AgentStep(
                run_id=retry_run.id,
                step_name="ORCHESTRATE_RUN",
                output_json={"phase": "queue_failed", "retry_of_run_id": str(run_id)},
                status="failed",
                error="Run queue was unavailable.",
            )
        )
        await db.commit()
        raise HTTPException(status_code=503, detail="Retry run was created, but the execution queue is unavailable.") from exc
    return {
        "status": "queued",
        "run_id": str(retry_run.id),
        "retry_of_run_id": str(run_id),
        "message": "A fresh retry run was queued with the same approved plan.",
    }


@router.post("/{run_id}/stop", status_code=202)
async def stop_run(
    run_id: UUID,
    current_user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, str]:
    run = await require_run_access(db, run_id=run_id, current_user=current_user, action="write")
    run = await db.get(AgentRun, run.id, with_for_update=True, populate_existing=True)
    if run.state in {"WAIT_FOR_CI", "READY_FOR_REVIEW", "LOCAL_REVIEW", "LOCAL_REVIEWED", "MERGED_OR_CLOSED"}:
        raise HTTPException(status_code=409, detail="Execution has finished. Review the result instead.")
    try:
        await transition_run(
            db,
            run=run,
            next_state="CANCELLED",
            actor_type="user",
            actor_id=current_user.username,
            reason="User requested run stop.",
        )
    except InvalidStateTransition as exc:
        raise HTTPException(status_code=409, detail={"error": str(exc), "next_states": next_states(run.state)}) from exc
    dispatch = await db.scalar(
        select(AgentStep.status).where(AgentStep.run_id == run_id, AgentStep.step_name == "ORCHESTRATE_RUN")
        .order_by(AgentStep.created_at.desc(), AgentStep.id.desc()).limit(1)
    )
    if dispatch in {"queued", "running"}:
        db.add(AgentStep(
            run_id=run_id, step_name="ORCHESTRATE_RUN", status="cancelled",
            output_json={"phase": "stopped", "boundary": "CANCELLED", "reason": "Stopped by the operator."},
        ))
    await db.commit()
    return {"status": "accepted", "run_id": str(run_id), "message": "Run was cancelled."}


@router.get("/{run_id}", response_model=AgentRunDetailResponse)
async def get_run(
    run_id: UUID,
    current_user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, object]:
    run = await require_run_access(db, run_id=run_id, current_user=current_user, action="read")
    steps = await db.execute(select(AgentStep).where(AgentStep.run_id == run.id).order_by(AgentStep.created_at.asc()))
    validations = await db.execute(select(DbValidationResult).where(DbValidationResult.run_id == run.id))
    return {
        "id": str(run.id),
        "issue_id": str(run.issue_id) if run.issue_id else None,
        "plan_id": str(run.plan_id) if run.plan_id else None,
        "state": run.state,
        "model_used": run.model_used,
        "total_tokens": run.total_tokens,
        "total_cost": run.total_cost,
        "started_at": run.started_at,
        "completed_at": run.completed_at,
        "steps": [
            {
                "id": str(step.id),
                "step_name": step.step_name,
                "status": step.status,
                "output_json": step.output_json,
                "error": step.error,
                "created_at": step.created_at,
            }
            for step in steps.scalars().all()
        ],
        "validation_results": [
            {
                "id": str(result.id),
                "command": result.command,
                "status": result.status,
                "duration_ms": result.duration_ms,
                "parsed_summary": result.parsed_summary,
                "log_uri": result.log_uri,
                "evidence_hash": result.evidence_hash,
                "patch_hash": result.patch_hash,
                "sandbox_backend": result.sandbox_backend,
            }
            for result in validations.scalars().all()
        ],
    }


@router.post("/{run_id}/sandbox")
async def run_sandbox_command(
    run_id: UUID,
    request: SandboxCommandRequest,
    current_user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, object]:
    require_role(current_user, "admin")
    run = await require_run_access(db, run_id=run_id, current_user=current_user, action="write")
    await _require_approved_plan(db, run)

    result = await SandboxRunner().run_command_async(request, run_id=run.id)
    parsed_summary = redact_text(result.blocked_reason or f"exit_code={result.exit_code}")
    redacted_stdout = redact_text(result.stdout)
    redacted_stderr = redact_text(result.stderr)
    evidence_hash = stable_json_hash(
        {
            "command": result.command,
            "status": result.status.value,
            "summary": parsed_summary,
            "stdout": redacted_stdout,
            "stderr": redacted_stderr,
            "working_directory": request.working_directory,
            "sandbox_backend": settings.sandbox_backend,
        }
    )
    artifact = ArtifactStore().write_json(
        db,
        run_id=run.id,
        artifact_type="validation.log",
        payload={
            "command": result.command,
            "status": result.status.value,
            "summary": parsed_summary,
            "stdout": redacted_stdout,
            "stderr": redacted_stderr,
            "exit_code": result.exit_code,
            "duration_ms": result.duration_ms,
            "working_directory": request.working_directory,
            "evidence_hash": evidence_hash,
            "sandbox_backend": settings.sandbox_backend,
        },
        metadata={"route": "runs.sandbox"},
    )
    db.add(
        DbValidationResult(
            run_id=run.id,
            command=result.command,
            status=result.status.value,
            duration_ms=result.duration_ms,
            parsed_summary=parsed_summary,
            log_uri=artifact.uri,
            evidence_hash=evidence_hash,
            sandbox_backend=settings.sandbox_backend,
        )
    )
    step_output = result.model_dump(mode="json")
    step_output.update(
        {
            "stdout": "",
            "stderr": "",
            "log_uri": artifact.uri,
            "log_artifact": artifact.reference(),
            "evidence_hash": evidence_hash,
            "working_directory": request.working_directory,
        }
    )
    db.add(
        AgentStep(
            run_id=run.id,
            step_name="SANDBOX_COMMAND",
            output_json=step_output,
            status="succeeded" if result.status.value == "passed" else "blocked" if result.status.value == "blocked" else "failed",
        )
    )
    await db.commit()
    return result.model_dump(mode="json")


@router.post("/{run_id}/implement")
async def run_implementation_agent(
    run_id: UUID,
    request: ImplementationRunRequest,
    _rate_limit: None = Depends(rate_limit("run-implementation", limit_attr="rate_limit_expensive_per_minute")),
    current_user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, object]:
    run = await require_run_access(db, run_id=run_id, current_user=current_user, action="write")
    request = await _resolve_implementation_workspace(db, run=run, request=request)
    try:
        result = await ImplementationAgent().execute(db, run_id=run_id, request=request)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return result.model_dump(mode="json")


@router.post("/{run_id}/security-scan")
async def run_security_scan(
    run_id: UUID,
    request: SecurityScanRequest | None = None,
    current_user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, object]:
    await require_run_access(db, run_id=run_id, current_user=current_user, action="write")
    try:
        result = await SecurityScanner().scan_run(db, run_id=run_id, request=request)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return result.model_dump(mode="json")


@router.post("/{run_id}/open-draft-pr", status_code=202)
async def open_draft_pr(
    run_id: UUID,
    request: DraftPullRequestRequest | None = None,
    current_user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, object]:
    await require_run_access(db, run_id=run_id, current_user=current_user, action="write")
    try:
        result = await DraftPullRequestService().open_draft_pr(
            db, run_id=run_id, request=request, reviewer=current_user,
            allow_github_write=bool(request and request.confirmed_patch_hash),
        )
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return result.model_dump(mode="json")


@router.get("/{run_id}/trace", response_model=RunTraceResponse)
async def get_run_trace(
    run_id: UUID,
    current_user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, object]:
    await require_run_access(db, run_id=run_id, current_user=current_user, action="read")
    try:
        return await ObservabilityService().run_trace(db, run_id=run_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/{run_id}/tools/call")
async def call_run_tool(
    run_id: UUID,
    request: RunToolCallBody,
    _rate_limit: None = Depends(rate_limit("tool-call")),
    db: AsyncSession = Depends(get_db),
    current_user: CurrentUser = Depends(get_current_user),
) -> dict[str, object]:
    require_role(current_user, "admin")
    _require_manual_tool_allowed(request.tool_name)
    run = await require_run_access(db, run_id=run_id, current_user=current_user, action="write")
    executor = ToolExecutor()
    tool_request = _server_tool_request(executor=executor, run=run, body=request, current_user=current_user)
    result = await executor.execute(db, request=tool_request)
    return result.model_dump(mode="json")


@router.post("/{run_id}/tools/batch")
async def call_run_tools_batch(
    run_id: UUID,
    request: RunToolCallBatchBody,
    _rate_limit: None = Depends(rate_limit("tool-call")),
    db: AsyncSession = Depends(get_db),
    current_user: CurrentUser = Depends(get_current_user),
) -> dict[str, object]:
    require_role(current_user, "admin")
    for tool_call in request.tool_calls:
        _require_manual_tool_allowed(tool_call.tool_name)
    run = await require_run_access(db, run_id=run_id, current_user=current_user, action="write")
    executor = ToolExecutor()
    tool_requests = [
        _server_tool_request(executor=executor, run=run, body=tool_call, current_user=current_user)
        for tool_call in request.tool_calls
    ]
    results = await executor.execute_batch(db, requests=tool_requests)
    return {"results": [result.model_dump(mode="json") for result in results]}


def _require_manual_tool_allowed(tool_name: str) -> None:
    if tool_name not in MANUAL_RUN_TOOL_ALLOWLIST:
        raise HTTPException(
            status_code=403,
            detail=f"Tool '{tool_name}' is internal-only and cannot be invoked through the manual run-tool API.",
        )


async def _resolve_implementation_workspace(
    db: AsyncSession,
    *,
    run: AgentRun,
    request: ImplementationRunRequest,
) -> ImplementationRunRequest:
    if request.workspace_path:
        return request
    if run.issue_id is None:
        raise HTTPException(status_code=409, detail="Run has no issue and cannot resolve a repository workspace.")
    issue = await db.get(Issue, run.issue_id)
    if issue is None:
        raise HTTPException(status_code=409, detail="Run issue was not found.")
    index = await db.scalar(
        select(RepositoryIndex)
        .where(RepositoryIndex.repository_id == issue.repository_id, RepositoryIndex.status == "ready")
        .order_by(RepositoryIndex.created_at.desc())
        .limit(1)
    )
    if index is None:
        raise HTTPException(
            status_code=409,
            detail="Repository has no ready index. Acquire or index the repository before implementation.",
        )
    return request.model_copy(update={"workspace_path": index.source_path})


async def _require_dispatchable(db: AsyncSession, run: AgentRun) -> AgentRun:
    if run.issue_id is None:
        raise HTTPException(status_code=409, detail="Run has no linked task.")
    # Match the task → run lock order used when superseding plans.
    await db.execute(select(Issue.id).where(Issue.id == run.issue_id).with_for_update())
    current = await db.get(AgentRun, run.id, populate_existing=True, with_for_update=True)
    latest = await db.scalar(
        select(AgentRun.id).where(AgentRun.issue_id == run.issue_id)
        .order_by(AgentRun.started_at.desc(), AgentRun.id.desc()).limit(1)
    )
    if current is None or current.id != latest:
        raise HTTPException(status_code=409, detail="A newer run exists. Open the current task.")
    await _require_approved_plan(db, current)
    if reason := dispatch_blocker(await worker_status()):
        raise HTTPException(status_code=503, detail=reason)
    return current


async def _require_approved_plan(db: AsyncSession, run: AgentRun) -> None:
    if run.plan_id is None:
        raise HTTPException(status_code=409, detail="Run has no approved plan")
    plan = await db.get(Plan, run.plan_id)
    if plan is None or plan.approval_status != "approved":
        raise HTTPException(status_code=409, detail="Run cannot start until its plan is approved")
    if not approved_plan_hash_matches(plan) or plan.issue_id != run.issue_id:
        raise HTTPException(status_code=409, detail="Approved plan hash no longer matches the current plan")
    try:
        verify_plan_model(plan)
        if "source" in plan.plan_json:
            await verify_plan_source(db, plan)
        else:
            issue = await db.get(Issue, plan.issue_id)
            require_indexed_source(await current_index(db, issue.repository_id) if issue else None)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


def _server_tool_request(
    *,
    executor: ToolExecutor,
    run: AgentRun,
    body: RunToolCallBody,
    current_user: CurrentUser,
) -> ToolCallRequest:
    del current_user
    try:
        state = AgentRunState(run.state)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=f"Agent run has invalid state: {run.state}") from exc
    arguments = _bind_tool_arguments_to_run(executor=executor, tool_name=body.tool_name, arguments=body.arguments, run_id=run.id)
    return ToolCallRequest(
        run_id=run.id,
        state=state,
        tool_name=body.tool_name,
        actor="user",
        arguments=arguments,
    )


def _bind_tool_arguments_to_run(
    *,
    executor: ToolExecutor,
    tool_name: str,
    arguments: dict[str, Any],
    run_id: UUID,
) -> dict[str, Any]:
    bound = dict(arguments)
    spec = executor.registry.get(tool_name)
    if (spec is not None and "run_id" in spec.input_model.model_fields) or "run_id" in bound:
        bound["run_id"] = str(run_id)
    return bound
