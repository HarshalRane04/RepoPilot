import asyncio
from uuid import UUID, uuid5

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from repopilot_contracts import PlanApprovalStatus, PlanDetailResponse, PolicyDecision, PolicyDecisionType
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.db.models import AgentRun, AgentStep, Issue, Plan, utc_now
from app.db.session import get_db
from app.services.audit import record_audit
from app.services.auth import CurrentUser, get_current_user, get_or_create_user
from app.services.authorization import require_plan_access, require_role, require_run_access
from app.services.change_review import create_review_plan, load_change, preview_proposal
from app.services.local_projects import ProposedChange, SourceFile, local_project_blocker, read_plan_snapshot, validate_files
from app.services.planning import PlanningService, implementation_plan_from_db, plan_approval_digest, verify_plan_model
from app.services.policy import PolicyEngine
from app.services.review_patch import patch_for_review
from app.services.runtime_secrets import effective_settings
from app.services.security_envelope import free_form_text_metadata, rate_limit, redact_text
from app.services.source_identity import current_index, verify_plan_source
from app.services.state_machine import transition_run
from app.services.workspace_evidence import recover_edits

router = APIRouter()


class PlanDecisionRequest(BaseModel):
    reason: str = Field(min_length=3, max_length=2000, pattern=r"\S")


class PlanRevisionRequest(BaseModel):
    instructions: str = Field(min_length=3, max_length=4000, pattern=r"\S")


class SuppliedEdits(BaseModel):
    model_config = ConfigDict(extra="forbid")
    index_id: UUID
    request_id: UUID
    proposal: ProposedChange


def _require_snapshot_editor(user: CurrentUser) -> None:
    require_role(user, "admin")
    if reason := local_project_blocker(effective_settings(settings)):
        raise HTTPException(status_code=409, detail=reason)


async def _decision_plan(db: AsyncSession, plan_id: UUID, current_user: CurrentUser, *, revise: bool = False) -> Plan:
    plan = await require_plan_access(db, plan_id=plan_id, current_user=current_user, action="approve")
    # Serialize decisions and regeneration on the parent task, then re-read the selected version.
    await db.scalar(select(Issue.id).where(Issue.id == plan.issue_id).with_for_update())
    plan = await db.get(Plan, plan_id, populate_existing=True, with_for_update=True)
    if plan is None:
        raise HTTPException(status_code=404, detail="Plan no longer exists.")
    allowed = {"draft", "waiting"}
    if revise:
        allowed.add("approved")
    if plan.approval_status not in allowed:
        raise HTTPException(status_code=409, detail="This plan already has a decision. Refresh the task.")
    newer = await db.scalar(select(Plan.id).where(Plan.issue_id == plan.issue_id, Plan.version > plan.version).limit(1))
    if newer:
        raise HTTPException(status_code=409, detail="A newer plan exists. Review the current version.")
    if revise and plan.approval_status == "approved":
        run = await db.scalar(
            select(AgentRun).where(AgentRun.plan_id == plan.id)
            .order_by(AgentRun.started_at.desc()).limit(1).with_for_update()
        )
        if run:
            status = await db.scalar(
                select(AgentStep.status).where(AgentStep.run_id == run.id, AgentStep.step_name == "ORCHESTRATE_RUN")
                .order_by(AgentStep.created_at.desc()).limit(1)
            )
            if status in {"failed", "blocked"} and run.state in {
                "CREATE_BRANCH", "IMPLEMENT_PATCH", "GENERATE_TESTS", "RUN_LOCAL_VALIDATION", "RUN_SECURITY_CHECKS",
            }:
                await transition_run(
                    db, run=run, next_state="FAILED", actor_type="user", actor_id=current_user.username,
                    reason="The blocked attempt was superseded by a human-requested revision.",
                )
            if status in {"running", "queued"} or run.state not in {"WAIT_FOR_APPROVAL", "FAILED", "CANCELLED"}:
                raise HTTPException(status_code=409, detail="This run has started. Review it before requesting changes.")
    return plan


@router.post("/{plan_id}/approve", status_code=202)
async def approve_plan(
    plan_id: UUID,
    _rate_limit: None = Depends(rate_limit("plan-approval")),
    db: AsyncSession = Depends(get_db),
    current_user: CurrentUser = Depends(get_current_user),
) -> dict[str, object]:
    plan = await _decision_plan(db, plan_id, current_user)
    if plan.plan_json.get("execution_blocker"):
        raise HTTPException(status_code=409, detail=plan.plan_json["execution_blocker"])
    implementation_plan = implementation_plan_from_db(plan)
    if not implementation_plan.files_to_modify and not implementation_plan.tests_to_add:
        raise HTTPException(status_code=409, detail="Revise the plan to specify the files to change.")
    try:
        verify_plan_model(plan)
        await verify_plan_source(db, plan)
        if plan.plan_json.get("proposal"):
            await load_change(db, plan)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    policy_decision = PolicyEngine().evaluate_plan(implementation_plan)
    if policy_decision.decision == PolicyDecisionType.DENY:
        raise HTTPException(status_code=409, detail=policy_decision.model_dump(mode="json"))
    if policy_decision.decision == PolicyDecisionType.ESCALATE:
        raise HTTPException(
            status_code=409,
            detail="The worker can only run low-risk plans. Narrow the scope and move high-risk changes to a manual review.",
        )

    user = await get_or_create_user(db, current_user)
    approved_plan_hash = plan_approval_digest(plan)
    plan.approval_status = PlanApprovalStatus.APPROVED.value
    plan.approved_by = user.id
    plan.approved_at = utc_now()
    plan.plan_json = {
        **plan.plan_json,
        "plan_hash": approved_plan_hash,
        "approved_plan_hash": approved_plan_hash,
        "approval_policy_decision": policy_decision.model_dump(mode="json"),
    }
    await record_audit(
        db,
        actor_type="user",
        actor_id=current_user.username,
        action="plan.approved",
        entity_type="plan",
        entity_id=str(plan.id),
        metadata={"policy": policy_decision.decision.value, "approved_plan_hash": approved_plan_hash},
    )
    await db.commit()
    return {
        "status": "approved",
        "plan_id": str(plan.id),
        "approved_plan_hash": approved_plan_hash,
        "policy_decision": policy_decision.model_dump(mode="json"),
    }


@router.post("/{plan_id}/reject", status_code=202)
async def reject_plan(
    plan_id: UUID,
    request: PlanDecisionRequest,
    _rate_limit: None = Depends(rate_limit("plan-approval")),
    db: AsyncSession = Depends(get_db),
    current_user: CurrentUser = Depends(get_current_user),
) -> dict[str, object]:
    plan = await _decision_plan(db, plan_id, current_user)
    plan.approval_status = PlanApprovalStatus.REJECTED.value
    plan.plan_json = {**plan.plan_json, "rejection_reason": redact_text(request.reason)}
    runs = await db.execute(select(AgentRun).where(AgentRun.plan_id == plan.id).with_for_update())
    for run in runs.scalars().all():
        if run.state == "WAIT_FOR_APPROVAL":
            await transition_run(db, run=run, next_state="REJECTED", actor_type="user",
                                 actor_id=current_user.username, reason="The reviewer rejected this plan.")
    await record_audit(
        db,
        actor_type="user",
        actor_id=current_user.username,
        action="plan.rejected",
        entity_type="plan",
        entity_id=str(plan.id),
        metadata={"reason": free_form_text_metadata(request.reason)},
    )
    await db.commit()
    return {"status": "rejected", "plan_id": str(plan.id), "reason": redact_text(request.reason)}


@router.post("/{plan_id}/revise", status_code=202)
async def revise_plan(
    plan_id: UUID,
    request: PlanRevisionRequest,
    _rate_limit: None = Depends(rate_limit("plan-approval")),
    db: AsyncSession = Depends(get_db),
    current_user: CurrentUser = Depends(get_current_user),
) -> dict[str, object]:
    plan = await _decision_plan(db, plan_id, current_user, revise=True)
    if plan.plan_json.get("proposal") and plan.plan_json["proposal"].get("kind") != "exact":
        raise HTTPException(status_code=409, detail="Revise the original checkout and import the updated change.")
    request.instructions = redact_text(request.instructions)
    issue = await db.get(Issue, plan.issue_id)
    if issue is None:
        raise HTTPException(status_code=404, detail="Issue not found for plan")
    parent_implementation_plan = implementation_plan_from_db(plan)
    revised_implementation_plan = PlanningService().revise_plan(
        issue=issue,
        parent_plan=parent_implementation_plan,
        instructions=request.instructions,
    )
    execution = {}
    if "source" in plan.plan_json:
        try:
            await verify_plan_source(db, plan)
            index = await current_index(db, issue.repository_id)
            revised_implementation_plan, execution = PlanningService().prepare_execution(
                issue=issue, index=index, plan=revised_implementation_plan, instructions=request.instructions,
            )
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
    policy_decision = PolicyEngine().evaluate_plan(revised_implementation_plan)
    plan.approval_status = PlanApprovalStatus.REVISED.value
    revised_plan = Plan(
        issue_id=plan.issue_id,
        version=plan.version + 1,
        approval_status=PlanApprovalStatus.WAITING.value,
        plan_json={
            **revised_implementation_plan.model_dump(mode="json"),
            **execution,
            "plan_id": "pending-db-id",
            "context": plan.plan_json.get("context", {}),
            **({"source": plan.plan_json["source"]} if "source" in plan.plan_json else {}),
            "policy_decision": policy_decision.model_dump(mode="json"),
            "revision_parent_plan_id": str(plan.id),
            "revision_instructions": request.instructions,
        },
    )
    db.add(revised_plan)
    await db.flush()
    revised_plan.plan_json = {**revised_plan.plan_json, "plan_id": str(revised_plan.id)}
    superseded_runs = await _supersede_waiting_runs(db, parent_plan_id=plan.id, actor_id=current_user.username)
    revised_run = AgentRun(
        issue_id=plan.issue_id,
        plan_id=revised_plan.id,
        state="WAIT_FOR_APPROVAL",
        model_used=execution.get("execution_model", {}).get("model"),
    )
    db.add(revised_run)
    await db.flush()
    revised_plan.plan_json = {**revised_plan.plan_json, "revision_run_id": str(revised_run.id)}
    await record_audit(
        db,
        actor_type="user",
        actor_id=current_user.username,
        action="plan.revision_requested",
        entity_type="plan",
        entity_id=str(plan.id),
        metadata={
            "new_plan_id": str(revised_plan.id),
            "new_run_id": str(revised_run.id),
            "instructions": free_form_text_metadata(request.instructions),
            "superseded_run_count": superseded_runs,
        },
    )
    await db.commit()
    return {
        "status": "revision_requested",
        "plan_id": str(plan.id),
        "new_plan_id": str(revised_plan.id),
        "run_id": str(revised_run.id),
        "version": revised_plan.version,
        "instructions": request.instructions,
    }


@router.get("/{plan_id}/editor")
async def plan_editor(
    plan_id: UUID, db: AsyncSession = Depends(get_db), current_user: CurrentUser = Depends(get_current_user),
    from_run: UUID | None = None, patch_hash: str | None = None,
) -> dict:
    """Continue from a failed proposal on a fresh copy of the exact same source."""
    _require_snapshot_editor(current_user)
    plan = await require_plan_access(db, plan_id=plan_id, current_user=current_user, action="write")
    issue = await db.get(Issue, plan.issue_id)
    index = await current_index(db, issue.repository_id)
    if not index or not index.metadata_json.get("snapshot_sha256"):
        raise HTTPException(status_code=409, detail="Choose a task with a local snapshot.")
    try:
        files = await asyncio.to_thread(read_plan_snapshot, index, plan)
        if from_run:
            run = await require_run_access(db, run_id=from_run, current_user=current_user, action="write")
            if run.plan_id != plan.id or run.issue_id != issue.id:
                raise ValueError("This run belongs to another plan.")
            patch = await patch_for_review(db, run, plan)
            if not patch or not patch_hash or patch["patch_hash"] != patch_hash:
                raise ValueError("This run has changed. Refresh its checks before editing.")
            edits = await asyncio.to_thread(recover_edits, files, patch)
            try:
                changes = validate_files([SourceFile(path=path, content=value) for path, value in edits.items()])
            except ValueError as exc:
                raise ValueError("These changes cannot be opened in the local snapshot editor.") from exc
        elif patch_hash:
            raise ValueError("Choose the run that produced this change.")
        else:
            changes = (await load_change(db, plan))[0] if plan.plan_json.get("proposal") else {}
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {
        "index_id": str(index.id), "edits": changes, "patch_hash": patch_hash,
        "files": [{"path": path, "content": files[path]} for path in sorted(files)],
    }


@router.post("/{plan_id}/edits", status_code=201)
async def attach_edits(
    plan_id: UUID, request: SuppliedEdits, db: AsyncSession = Depends(get_db),
    current_user: CurrentUser = Depends(get_current_user),
    _rate_limit: None = Depends(rate_limit("local-import", limit_attr="rate_limit_expensive_per_minute")),
) -> dict:
    return await revise_with_edits(plan_id, request, db, current_user)


async def revise_with_edits(
    plan_id: UUID, request: SuppliedEdits, db: AsyncSession, current_user: CurrentUser, *, from_agent: bool = False,
) -> dict:
    _require_snapshot_editor(current_user)
    parent = await require_plan_access(db, plan_id=plan_id, current_user=current_user, action="approve")
    issue = await db.get(Issue, parent.issue_id, with_for_update=True, populate_existing=True)
    identity = uuid5(parent.id, f"{current_user.username}:{request.request_id}")
    index = await current_index(db, issue.repository_id)
    if not index or index.id != request.index_id or not index.metadata_json.get("snapshot_sha256"):
        raise HTTPException(status_code=409, detail="This local source changed. Reopen the task.")
    try:
        if request.proposal.origin():
            raise ValueError("Git source details can only be attached when importing a checkout.")
        files = await asyncio.to_thread(read_plan_snapshot, index, parent)
        preview = await asyncio.to_thread(preview_proposal, files, request.proposal)
        existing = await db.get(Plan, identity)
        if existing:
            if (
                existing.issue_id != issue.id or existing.plan_json.get("revision_parent_plan_id") != str(parent.id)
                or existing.plan_json.get("proposal", {}).get("patch_hash") != preview["patch_hash"]
                or existing.plan_json["commands_to_run"] != request.proposal.commands()
            ):
                raise HTTPException(status_code=409, detail="This submission already belongs to another change.")
            return {"issue_id": str(issue.id), "plan_id": str(existing.id)}
        # The connector can only replace a waiting version. Check again under
        # the parent task lock so it cannot race a person's approval.
        parent = await _decision_plan(db, plan_id, current_user, revise=not from_agent)
        parent.approval_status = PlanApprovalStatus.REVISED.value
        await _supersede_waiting_runs(db, parent_plan_id=parent.id, actor_id=current_user.username)
        revised = await create_review_plan(
            db, issue=issue, index=index, change=request.proposal, preview=preview, actor=current_user.username,
            parent=parent, identity=identity,
        )
        if from_agent:
            revised.plan_json = {**revised.plan_json, "submitted_via": "mcp"}
            await record_audit(
                db, actor_type="user", actor_id=current_user.username, action="handoff.proposed",
                entity_type="plan", entity_id=str(revised.id), metadata={"parent": str(plan_id), "patch_hash": preview["patch_hash"]},
            )
        await db.commit()
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"issue_id": str(issue.id), "plan_id": str(revised.id)}


@router.get("/{plan_id}", response_model=PlanDetailResponse)
async def read_plan(
    plan_id: UUID,
    current_user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, object]:
    plan = await require_plan_access(db, plan_id=plan_id, current_user=current_user, action="read")
    active_run_ids = await _run_ids_for_plan(db, plan_id=plan.id)
    return {
        "id": str(plan.id),
        "issue_id": str(plan.issue_id),
        "active_run_ids": active_run_ids,
        "approval_status": plan.approval_status,
        "approved_by": str(plan.approved_by) if plan.approved_by else None,
        "approved_at": plan.approved_at,
        "version": plan.version,
        "plan": plan.plan_json,
    }


@router.get("/{plan_id}/policy", response_model=PolicyDecision)
async def evaluate_plan_policy(
    plan_id: UUID,
    current_user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, object]:
    plan = await require_plan_access(db, plan_id=plan_id, current_user=current_user, action="read")
    decision = PolicyEngine().evaluate_plan(implementation_plan_from_db(plan))
    return decision.model_dump(mode="json")


async def _run_ids_for_plan(db: AsyncSession, *, plan_id: UUID) -> list[str]:
    result = await db.execute(select(AgentRun.id).where(AgentRun.plan_id == plan_id))
    return [str(run_id) for run_id in result.scalars().all()]


async def _supersede_waiting_runs(db: AsyncSession, *, parent_plan_id: UUID, actor_id: str) -> int:
    result = await db.execute(select(AgentRun).where(AgentRun.plan_id == parent_plan_id))
    runs = result.scalars().all()
    superseded = 0
    for run in runs:
        if run.state != "WAIT_FOR_APPROVAL":
            continue
        await transition_run(
            db,
            run=run,
            next_state="CANCELLED",
            actor_type="user",
            actor_id=actor_id,
            reason="The plan was superseded by a human-requested revision.",
            metadata={"parent_plan_id": str(parent_plan_id)},
        )
        superseded += 1
    return superseded
