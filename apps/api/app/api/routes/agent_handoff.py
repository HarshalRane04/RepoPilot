"""Project one local task into the data a developer elected to share with an agent."""

import asyncio
from uuid import UUID, uuid5

from fastapi import APIRouter, Depends, Header, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.routes.integrations import is_local_owner
from app.api.routes.plans import SuppliedEdits, revise_with_edits
from app.api.routes.review import get_review
from app.api.routes.workspace import task_row
from app.core.config import settings
from app.db.models import AgentRun, ArtifactRecord, Issue, Plan, Repository, RepositoryIndex
from app.db.session import get_db
from app.services.audit import record_audit
from app.services.auth import CurrentUser, get_current_user
from app.services.authorization import require_issue_access, require_plan_access
from app.services.handoff_failure import before_edits, preview_lines
from app.services.original_check import original_check
from app.services.local_projects import local_project_blocker, read_plan_snapshot
from app.services.plan_contract import ProposedChange, SourceFile, valid_review_commands
from app.services.runtime_secrets import effective_settings
from app.services.security_envelope import rate_limit, redact_text, stable_json_hash
from app.services.source_identity import current_index, source_identity

router = APIRouter()
proposal_limit = Depends(rate_limit("local-import", limit_attr="rate_limit_expensive_per_minute"))


async def local_owner(response: Response, user: CurrentUser = Depends(get_current_user)) -> CurrentUser:
    if not is_local_owner(user):
        raise HTTPException(403, detail="Agent handoffs require the owner of a single-user local installation.")
    response.headers["Cache-Control"] = "private, no-store"
    return user


def planned_paths(payload: dict) -> list[str]:
    return sorted(set(payload.get("files_to_modify", []) + payload.get("tests_to_add", [])))


def _proposable(payload: dict) -> bool:
    commands = payload.get("commands_to_run") or []
    return (
        valid_review_commands(commands)
        and payload.get("policy_decision", {}).get("decision") == "allow"
        and bool(planned_paths(payload))
    )


@router.get("/{issue_id}")
async def task_status(
    issue_id: UUID, brief: bool = False, db: AsyncSession = Depends(get_db), user: CurrentUser = Depends(local_owner),
) -> dict:
    issue = await require_issue_access(db, issue_id=issue_id, current_user=user)
    # Use one statement for the status and the matching plan. The connector
    # never needs run history, a timeline, triage text or model responses.
    row = task_row(issue_id)
    task = (await db.execute(
        select(row, Repository.owner, Repository.name, Plan)
        .select_from(row).join(Repository, Repository.id == row.c.repository_id).outerjoin(Plan, Plan.id == row.c.plan_id)
    )).mappings().one()
    record = task[Plan]
    plan = record.plan_json if record else {}
    source = plan.get("source") or {}
    index = await current_index(db, issue.repository_id) if source else None
    snapshot = bool(
        index and index.metadata_json.get("snapshot_sha256") and source == source_identity(index)
        and not local_project_blocker(effective_settings(settings))
    )
    return {
        "original_check": await before_edits(db, record, index) if record and snapshot else None,
        "task": str(issue_id), "number": task["number"], "status": task["status"],
        "repository": f"{task['owner']}/{task['name']}", "base": source.get("commit_sha"),
        "plan": task["plan_id"], "version": task["version"], "approval": task["approval_status"],
        "run": task["run_id"], "last_step": task["latest_step"], "run_state": task["state"],
        "paths": planned_paths(plan), "commands": plan.get("commands_to_run") or [],
        "working_directory": plan.get("working_directory"), "snapshot": snapshot,
        "can_propose": snapshot and task["approval_status"] in {"waiting", "draft"} and _proposable(plan),
        **({"title": redact_text(issue.title), "description": redact_text(issue.body_text or "")[:8000]} if brief else {}),
    }


def _comparison(record: dict | None) -> dict | None:
    if not record:
        return None
    return {"status": record["status"], "test_paths": record.get("test_paths", [])}


def check_projection(review: dict) -> dict:
    patch = review.get("patch") or {}
    verified = bool(patch.get("verified"))
    pr = review.get("pr") or {}
    github = pr.get("github") or {}
    same_revision = bool(github.get("head") and github.get("head") == github.get("published_head"))
    return {
        "run": review["run_id"], "state": review["state"], "patch_verified": verified,
        "origin": patch.get("origin"), "patch_hash": patch.get("patch_hash") if verified else None,
        "changed_files": [
            {key: file.get(key) for key in ("path", "additions", "deletions", "change_type")}
            for file in patch.get("changed_files", [])[:100]
        ] if verified else [],
        "validation": review["validation"]["status"] if verified else "unknown",
        "security_scan": review["scan"]["status"] if verified else "unknown",
        "pending_commands": review.get("pending_commands", []) if verified else [],
        "github_ci": pr.get("ci_status") if not pr.get("local") and same_revision else None,
        "checks": [{
            "command": check["command"], "status": check["status"], "duration_ms": check["duration_ms"],
            "original": _comparison(check.get("comparison")),
            "original_with_changed_tests": _comparison(check.get("regression")),
        } for check in review["checks"] if verified and check.get("current")],
    }


@router.get("/{issue_id}/checks")
async def task_checks(
    issue_id: UUID, db: AsyncSession = Depends(get_db), user: CurrentUser = Depends(local_owner),
) -> dict:
    issue = await require_issue_access(db, issue_id=issue_id, current_user=user)
    run = await db.scalar(
        select(AgentRun).where(AgentRun.issue_id == issue_id)
        .order_by(AgentRun.started_at.desc(), AgentRun.id.desc()).limit(1)
    )
    if not run:
        return {"task": str(issue_id), "run": None, "validation": "not_run", "pending_commands": [], "checks": []}
    result = await get_review(run.id, db=db, current_user=user)
    original = None
    if run.state == "WAIT_FOR_APPROVAL" and run.plan_id and not local_project_blocker(effective_settings(settings)):
        plan = await db.get(Plan, run.plan_id)
        if plan and plan.plan_json.get("execution_blocker"):
            original = await before_edits(db, plan, await current_index(db, issue.repository_id))
    return {"task": str(issue_id), **check_projection(result), "original_check": original}


class FailureSelection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    digest: str | None = Field(default=None, pattern="^[a-f0-9]{64}$")
    plan: UUID | None = None


@router.post("/{issue_id}/failure")
async def original_failure(
    issue_id: UUID, request: FailureSelection, x_repopilot_intent: str | None = Header(default=None),
    db: AsyncSession = Depends(get_db), user: CurrentUser = Depends(local_owner),
) -> dict:
    preview = x_repopilot_intent == "preview-failure" and request.plan and not request.digest
    read = x_repopilot_intent == "read-failure" and request.digest and not request.plan
    if not preview and not read:
        raise HTTPException(400, detail="Choose the failure lines before sharing.")
    await require_issue_access(db, issue_id=issue_id, current_user=user)
    plan = await db.scalar(select(Plan).where(Plan.issue_id == issue_id).order_by(Plan.version.desc()).limit(1))
    if not plan or (preview and plan.id != request.plan):
        raise HTTPException(409, detail="The plan changed. Reopen the handoff.")
    try:
        check, _ = await original_check(db, plan, actor=user.username)
        result = check["result"]
        if not result or not result["artifact_id"]:
            raise ValueError("No original failure available.")
        file = await db.get(ArtifactRecord, UUID(result["artifact_id"]))
        if not file:
            raise ValueError("The original log is unavailable.")
        payload = await asyncio.to_thread(preview_lines, plan, check, file)
        if read and payload["digest"] != request.digest:
            raise ValueError("The selected failure changed. Reopen the handoff.")
    except ValueError as exc:
        raise HTTPException(409, detail=str(exc)) from exc
    if read:
        await record_audit(
            db, actor_type="user", actor_id=user.username, action="validation.failure_shared",
            entity_type="plan", entity_id=str(plan.id), metadata={"job_id": result["job_id"], "lines": len(payload["lines"])},
        )
        await db.commit()
    return payload


class FileSelection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    plan: UUID
    path: str = Field(min_length=1, max_length=240)


class DraftRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    plan: UUID
    files: list[SourceFile] = Field(min_length=1, max_length=5)
    added_paths: list[str] = Field(default_factory=list, max_length=5)


async def _pinned(db: AsyncSession, owner: CurrentUser, issue_id: UUID, plan_id: UUID, paths: set[str]) -> tuple[Plan, RepositoryIndex]:
    if reason := local_project_blocker(effective_settings(settings)):
        raise HTTPException(409, detail=reason)
    plan = await require_plan_access(db, plan_id=plan_id, current_user=owner)
    if plan.issue_id != issue_id or not plan.plan_json.get("source"):
        raise HTTPException(409, detail="The selected plan does not match this task.")
    if not paths or not paths.issubset(set(planned_paths(plan.plan_json))):
        raise HTTPException(403, detail="Only the files named in the selected plan are available.")
    issue = await db.get(Issue, issue_id)
    index = await current_index(db, issue.repository_id)
    if not index or not index.metadata_json.get("snapshot_sha256") or source_identity(index) != plan.plan_json["source"]:
        raise HTTPException(409, detail="The original source changed. Reopen the plan.")
    return plan, index


@router.post("/{issue_id}/file")
async def base_file(
    issue_id: UUID, request: FileSelection, x_repopilot_intent: str | None = Header(default=None),
    db: AsyncSession = Depends(get_db), user: CurrentUser = Depends(local_owner),
) -> dict:
    if x_repopilot_intent != "read-plan-file":
        raise HTTPException(400, detail="Explicit permission to share plan files is required.")
    plan, index = await _pinned(db, user, issue_id, request.plan, {request.path})
    if await db.scalar(select(Plan.id).where(Plan.issue_id == issue_id, Plan.version > plan.version).limit(1)):
        raise HTTPException(409, detail="This plan has been replaced. Reopen the handoff.")
    try:
        files = await asyncio.to_thread(read_plan_snapshot, index, plan)
    except ValueError:
        raise HTTPException(409, detail="The original source changed. Reopen the plan.") from None
    # The argument is a key in an already validated snapshot, never a filesystem path.
    return {
        "task": str(issue_id), "plan": str(plan.id), "base": index.commit_sha,
        "path": request.path, "exists": request.path in files, "content": files.get(request.path),
    }


@router.post("/{issue_id}/draft", status_code=201)
async def propose(
    issue_id: UUID, request: DraftRequest, x_repopilot_intent: str | None = Header(default=None),
    db: AsyncSession = Depends(get_db), user: CurrentUser = Depends(local_owner), _limit: None = proposal_limit,
) -> dict:
    if x_repopilot_intent != "propose-for-plan":
        raise HTTPException(400, detail="Explicit permission to propose edits is required.")
    paths = {file.path for file in request.files} | set(request.added_paths)
    plan, index = await _pinned(db, user, issue_id, request.plan, paths)
    if not _proposable(plan.plan_json):
        raise HTTPException(409, detail="Select an allowed local plan with one to three distinct supported checks.")
    change = ProposedChange(
        title="Review agent edits", command=plan.plan_json["commands_to_run"][0],
        additional_commands=plan.plan_json["commands_to_run"][1:],
        files=request.files, added_paths=request.added_paths,
    )
    # Retrying the same request after a dropped response must not create another attempt.
    exclude = {"checkout", "untracked_paths", "omitted_untracked", "omitted_manifests"}
    if not change.additional_commands:
        exclude.add("additional_commands")  # Keep the original single-command retry key.
    payload = SuppliedEdits(
        index_id=index.id, request_id=uuid5(plan.id, "mcp:" + stable_json_hash(change.model_dump(exclude=exclude))),
        proposal=change,
    )
    result = await revise_with_edits(plan.id, payload, db, user, from_agent=True)
    recorded = await db.get(Plan, UUID(result["plan_id"]))
    return {
        "task": result["issue_id"], "plan": result["plan_id"], "version": recorded.version,
        "approval": recorded.approval_status, "patch_hash": recorded.plan_json["proposal"]["patch_hash"],
    }
