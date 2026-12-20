import asyncio
import re
from typing import Literal
from uuid import UUID, uuid5

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator
from repopilot_contracts import PlanApprovalStatus, PlanDetailResponse, PolicyDecision, PolicyDecisionType
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.db.models import AgentRun, AgentStep, CodingSession, Issue, Plan, PullRequest, utc_now
from app.db.session import get_db
from app.services.agent_repair import RepairSelection
from app.services.audit import record_audit
from app.services.auth import CurrentUser, get_current_user, get_or_create_user
from app.services.authorization import require_plan_access, require_role, require_run_access
from app.services.change_review import create_review_plan, load_change, preview_proposal
from app.services.local_projects import ProposedChange, SourceFile, local_project_blocker, read_plan_snapshot, validate_files
from app.services.plan_contract import ReviewCommand, valid_review_commands
from app.services.planning import PlanningService, approved_plan_hash_matches, implementation_plan_from_db, plan_approval_digest, verify_plan_model
from app.services.policy import PolicyEngine
from app.services.report_links import check_reference
from app.services.review_patch import patch_for_review
from app.services.runtime_secrets import effective_settings
from app.services.security_envelope import clean_remote_text, free_form_text_metadata, rate_limit, redact_text
from app.services.source_identity import current_index, read_only_paths, verify_plan_source
from app.services.state_machine import transition_run
from app.services.workspace_evidence import recover_edits

router = APIRouter()


class PlanDecisionRequest(BaseModel):
    reason: str = Field(min_length=3, max_length=2000, pattern=r"\S")


class CheckFinding(BaseModel):
    model_config = ConfigDict(extra="forbid")
    run: UUID
    snapshot: str = Field(pattern=r"^(?:[a-f0-9]{40}|[a-f0-9]{64})$")
    outcome: Literal["both", "head", "unreproduced", "inconclusive"]
    notes: str = Field(min_length=3, max_length=2000)

    @field_validator("notes")
    @classmethod
    def meaningful_note(cls, text: str) -> str:
        note = clean_remote_text(text)
        visible = re.sub(r"(?i)(?:(?:api[_-]?key|password|secret|token)\s*=\s*)?\[REDACTED_SECRET\]", "", note)
        if len(visible.strip()) < 3:
            raise ValueError("Describe what you checked without including credentials.")
        return note


class PlanRevisionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    instructions: str = Field(min_length=3, max_length=4000, pattern=r"\S")
    paths: list[str] | None = Field(default=None, min_length=1, max_length=5)
    checks: list[ReviewCommand] | None = Field(default=None, min_length=1, max_length=3)
    investigate_only: bool = False

    @field_validator("paths")
    @classmethod
    def exact_paths(cls, paths: list[str] | None) -> list[str] | None:
        if paths is not None and (
            not all(PolicyEngine.is_file_target(p) for p in paths) or len({p.casefold() for p in paths}) != len(paths)
        ):
            raise ValueError("Select distinct repository-relative files.")
        return paths

    @field_validator("checks")
    @classmethod
    def distinct_checks(cls, checks: list[ReviewCommand] | None) -> list[ReviewCommand] | None:
        if checks is not None and not valid_review_commands(checks):
            raise ValueError("Choose up to three distinct checks.")
        return checks


class ReviewSource(BaseModel):
    model_config = ConfigDict(extra="forbid")
    run: UUID
    patch_hash: str = Field(pattern=r"^[a-f0-9]{64}$")


class SuppliedEdits(BaseModel):
    model_config = ConfigDict(extra="forbid")
    index_id: UUID
    request_id: UUID
    proposal: ProposedChange
    review: ReviewSource | None = None


def _require_snapshot_editor(user: CurrentUser) -> None:
    require_role(user, "admin")
    if reason := local_project_blocker(effective_settings(settings)):
        raise HTTPException(status_code=409, detail=reason)


async def _decision_plan(
    db: AsyncSession, plan_id: UUID, current_user: CurrentUser, *,
    revise: bool = False, review: ReviewSource | None = None, failed_run: UUID | None = None, recording: bool = False,
) -> Plan:
    plan = await require_plan_access(db, plan_id=plan_id, current_user=current_user, action="approve")
    # Serialize decisions and regeneration on the parent task, then re-read the selected version.
    await db.scalar(select(Issue.id).where(Issue.id == plan.issue_id).with_for_update())
    plan = await db.get(Plan, plan_id, populate_existing=True, with_for_update=True)
    if plan is None:
        raise HTTPException(status_code=404, detail="Plan no longer exists.")
    allowed = {"draft", "waiting"}
    if recording:
        allowed.add(PlanApprovalStatus.INVESTIGATED.value)  # Replay an identical submission after a lost response.
    if revise:
        allowed.add("approved")
    if failed_run:
        allowed = {"approved"}
    if plan.approval_status not in allowed:
        raise HTTPException(status_code=409, detail="This plan already has a decision. Refresh the task.")
    newer = await db.scalar(select(Plan.id).where(Plan.issue_id == plan.issue_id, Plan.version > plan.version).limit(1))
    if newer:
        raise HTTPException(status_code=409, detail="A newer plan exists. Review the current version.")
    if failed_run:
        # A failed-check handoff cannot cancel, supersede or race a running,
        # retried, completed or published change. Recheck under the decision lock.
        latest = await db.scalar(
            select(AgentRun).where(AgentRun.issue_id == plan.issue_id)
            .order_by(AgentRun.started_at.desc(), AgentRun.id.desc()).limit(1)
            .with_for_update().execution_options(populate_existing=True)
        )
        if (not latest or latest.id != failed_run or latest.plan_id != plan.id or latest.state != "FAILED"
                or not approved_plan_hash_matches(plan)
                or await db.scalar(select(PullRequest.id).where(PullRequest.run_id == latest.id).limit(1))):
            raise HTTPException(409, detail="This failed attempt changed. Reopen its checks.")
        dispatch = await db.scalar(
            select(AgentStep.status).where(AgentStep.run_id == latest.id, AgentStep.step_name == "ORCHESTRATE_RUN")
            .order_by(AgentStep.created_at.desc(), AgentStep.id.desc()).limit(1)
        )
        if dispatch != "failed":
            raise HTTPException(409, detail="Wait for this run to finish before proposing a repair.")
    elif revise and plan.approval_status == "approved":
        run = await db.scalar(
            select(AgentRun).where(AgentRun.plan_id == plan.id)
            .order_by(AgentRun.started_at.desc()).limit(1).with_for_update()
        )
        if review and (not run or run.id != review.run or run.state != "LOCAL_REVIEW"):
            raise HTTPException(status_code=409, detail="This review is no longer open. Refresh the task.")
        if run:
            status = await db.scalar(
                select(AgentStep.status).where(AgentStep.run_id == run.id, AgentStep.step_name == "ORCHESTRATE_RUN")
                .order_by(AgentStep.created_at.desc()).limit(1)
            )
            if review and status not in {"running", "queued"}:
                pr = await db.scalar(select(PullRequest).where(PullRequest.run_id == run.id).with_for_update())
                patch = await patch_for_review(db, run, plan)
                if (
                    not pr or not pr.url.startswith("local://") or not approved_plan_hash_matches(plan)
                    or not patch or not patch["verified"] or patch["origin"] != "captured"
                    or patch["patch_hash"] != review.patch_hash
                ):
                    raise HTTPException(status_code=409, detail="This local patch changed. Reopen the review.")
                pr.status = "superseded"
                await transition_run(
                    db, run=run, next_state="CANCELLED", actor_type="user", actor_id=current_user.username,
                    reason="The reviewer saved a new revision before finishing the local review.",
                    metadata={"patch_hash": review.patch_hash},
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
    elif review:
        raise HTTPException(status_code=409, detail="This review is no longer open. Refresh the task.")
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


@router.post("/{plan_id}/finding")
async def record_check_finding(
    plan_id: UUID, request: CheckFinding,
    _rate_limit: None = Depends(rate_limit("plan-approval")),
    db: AsyncSession = Depends(get_db),
    current_user: CurrentUser = Depends(get_current_user),
) -> dict:
    """Close an investigation with human observations, never a synthetic check or approval."""
    _require_snapshot_editor(current_user)
    plan = await _decision_plan(db, plan_id, current_user, recording=True)
    issue = await db.get(Issue, plan.issue_id, populate_existing=True)
    payload = plan.plan_json
    if (
        not issue or issue.number >= 0 or not check_reference(issue.reference_url)
        or payload.get("proposal") or payload.get("commands_to_run") or not payload.get("execution_blocker")
        or (payload.get("source") or {}).get("commit_sha") != request.snapshot
    ):
        raise HTTPException(409, "Open the original check investigation before recording a finding.")
    run = await db.scalar(
        select(AgentRun).where(AgentRun.issue_id == issue.id).order_by(AgentRun.started_at.desc(), AgentRun.id.desc())
        .limit(1).with_for_update().execution_options(populate_existing=True)
    )
    if not run or run.id != request.run or run.plan_id != plan_id:
        raise HTTPException(409, "This attempt changed. Reopen the current investigation.")
    details = {**request.model_dump(mode="json"), "reviewer": current_user.username}
    if plan.approval_status == "investigated" and run.state == "INVESTIGATED":
        previous = payload.get("check_finding") or {}
        if all(previous.get(key) == value for key, value in details.items()):
            return {"status": "investigated", "finding": previous}
        raise HTTPException(409, "A different finding was already recorded. Reload the task.")
    if run.state != "WAIT_FOR_APPROVAL" or plan.approval_status not in {"waiting", "draft"}:
        raise HTTPException(409, "This investigation is no longer awaiting a decision.")
    index = await current_index(db, issue.repository_id)
    if not index:
        raise HTTPException(409, "The original snapshot is unavailable.")
    try:
        await asyncio.to_thread(read_plan_snapshot, index, plan)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    metadata = {"plan_id": str(plan.id), "outcome": request.outcome, "snapshot": request.snapshot}
    await transition_run(
        db, run=run, next_state="INVESTIGATED", actor_type="user", actor_id=current_user.username,
        reason="A reviewer recorded a finding. No change was approved or queued.", metadata=metadata,
    )
    finding = {**details, "recorded_at": run.completed_at.isoformat()}
    plan.approval_status = PlanApprovalStatus.INVESTIGATED.value
    plan.plan_json = {**payload, "check_finding": finding}
    await record_audit(
        db, actor_type="user", actor_id=current_user.username, action="plan.finding_recorded",
        entity_type="plan", entity_id=str(plan.id), metadata={**metadata, "notes": free_form_text_metadata(request.notes)},
    )
    await db.commit()
    return {"status": "investigated", "finding": finding}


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
    if request.investigate_only:
        _require_snapshot_editor(current_user)
        if (
            issue.number >= 0 or not check_reference(issue.reference_url) or not plan.plan_json.get("source")
            or plan.approval_status != "waiting" or plan.plan_json.get("proposal") or request.checks or request.paths
        ):
            raise HTTPException(409, "Only a pending check investigation can clear its local checks.")
    revised_implementation_plan = PlanningService().revise_plan(
        issue=issue, parent_plan=parent_implementation_plan, **request.model_dump(),
    )
    execution = {}
    if "source" in plan.plan_json:
        try:
            await verify_plan_source(db, plan)
            index = await current_index(db, issue.repository_id)
            if request.investigate_only and not index.metadata_json.get("snapshot_sha256"):
                raise ValueError("Open a local snapshot to investigate without running checks.")
            if request.paths and index.metadata_json.get("snapshot_sha256"):
                files = await asyncio.to_thread(read_plan_snapshot, index, plan)
                prior = set(parent_implementation_plan.files_to_modify + parent_implementation_plan.tests_to_add)
                if any(path not in files and path not in prior for path in request.paths):
                    raise ValueError("Choose files from this snapshot or the existing plan. Use Edit files to add a new file.")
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


@router.get("/{plan_id}/targets")
async def revision_targets(
    plan_id: UUID, db: AsyncSession = Depends(get_db), current_user: CurrentUser = Depends(get_current_user),
) -> dict:
    """Expose the available names for this revision without sending the source to the browser."""
    plan = await require_plan_access(db, plan_id=plan_id, current_user=current_user, action="approve")
    issue = await db.get(Issue, plan.issue_id)
    index = await current_index(db, issue.repository_id)
    if not index or not index.metadata_json.get("snapshot_sha256"):
        raise HTTPException(status_code=409, detail="Choose a task with a local snapshot.")
    try:
        files = await asyncio.to_thread(read_plan_snapshot, index, plan)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    proposed = plan.plan_json.get("files_to_modify", []) + plan.plan_json.get("tests_to_add", [])
    return {
        "paths": sorted(files.keys() - read_only_paths(index)),
        "additions": sorted({p for p in proposed if p not in files and PolicyEngine.is_file_target(p)}),
    }


@router.get("/{plan_id}/editor")
async def plan_editor(
    plan_id: UUID, db: AsyncSession = Depends(get_db), current_user: CurrentUser = Depends(get_current_user),
    from_run: UUID | None = None, patch_hash: str | None = None,
) -> dict:
    """Continue from a captured patch on a fresh copy of the exact same source."""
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
    session: CodingSession | None = None, repair: RepairSelection | None = None,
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
                or (session is not None and session.proposal_id != existing.id)
                or existing.plan_json.get("proposal", {}).get("patch_hash") != preview["patch_hash"]
                or existing.plan_json["commands_to_run"] != request.proposal.commands()
            ):
                raise HTTPException(status_code=409, detail="This submission already belongs to another change.")
            return {"issue_id": str(issue.id), "plan_id": str(existing.id)}
        # Normal handoffs can replace only a waiting version. A repair additionally
        # carries a verified failure selection and must target that exact failed run.
        parent = await _decision_plan(
            db, plan_id, current_user, revise=not from_agent, review=request.review,
            failed_run=repair.run if from_agent and repair else None,
        )
        parent.approval_status = PlanApprovalStatus.REVISED.value
        await _supersede_waiting_runs(db, parent_plan_id=parent.id, actor_id=current_user.username)
        revised = await create_review_plan(
            db, issue=issue, index=index, change=request.proposal, preview=preview, actor=current_user.username,
            parent=parent, identity=identity,
        )
        if from_agent:
            # A different client or a manual edit can create a new plan while
            # the CLI is running. Bind its receipt in the same transaction.
            revised.plan_json = {**revised.plan_json, "submitted_via": "mcp",
                                 **({"coding_client": session.client} if session else {}),
                                 **({"agent_repair": repair.model_dump(mode="json")} if repair else {})}
            if session:
                session.proposal_id = revised.id
                session.proposal_version = revised.version
                session.calls = {**session.calls, "propose_lines": 1}
                session.last_tool = "propose_lines"
                session.updated_at = utc_now()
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
