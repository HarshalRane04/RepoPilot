"""Inspect the captured artifact and record per-reviewer progress against its patch hash."""

from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.routes.integrations import is_local_owner
from app.db.models import AgentRun, PatchReview, Plan, PullRequest, utc_now
from app.db.session import get_db
from app.services.attempt_comparison import compare_attempts
from app.services.audit import record_audit
from app.services.auth import CurrentUser, get_current_user
from app.services.authorization import require_role, require_run_access
from app.services.original_check import attach_prior_result
from app.services.check_comparison import block_comparison, changed_test_paths, request_comparison
from app.services.planning import approved_plan_hash_matches
from app.services.pull_ci import latest_ci, review_status
from app.services.review_evidence import (
    require_complete_review, review_evidence, review_progress,
)
from app.services.review_patch import patch_for_review
from app.services.security_envelope import rate_limit, redact_text
from app.services.state_machine import transition_run
from app.worker.tasks import compare_check_task

router = APIRouter()


class PatchIdentity(BaseModel):
    model_config = ConfigDict(extra="forbid")
    patch_hash: str = Field(pattern=r"^[a-f0-9]{64}$")


class ComparisonRequest(PatchIdentity):
    test_paths: list[str] = Field(default_factory=list, max_length=5)


class ReviewUpdate(PatchIdentity):
    path: str | None = Field(default=None, min_length=1, max_length=2048)
    viewed: bool | None = None
    note: str | None = Field(default=None, max_length=4000)
    finish: bool = False


async def _patch(
    db: AsyncSession, run: AgentRun, plan: Plan | None, *, show_scripts: bool = False,
) -> dict | None:
    try:
        return await patch_for_review(db, run, plan, show_scripts=show_scripts)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


def _progress_response(review: PatchReview | None) -> dict:
    return {
        "viewed": review.viewed_files if review else [], "notes": review.notes if review else {},
        "completed_at": review.completed_at if review else None,
    }


@router.get("/{run_id}/review")
async def get_review(
    run_id: UUID, db: AsyncSession = Depends(get_db), current_user: CurrentUser = Depends(get_current_user),
) -> dict:
    run = await require_run_access(db, run_id=run_id, current_user=current_user)
    plan = await db.get(Plan, run.plan_id) if run.plan_id else None
    show_scripts = current_user.role in {"admin", "owner"} and bool(plan and any(
        cmd.startswith("npm ") for cmd in plan.plan_json.get("commands_to_run", [])
    ))
    patch = await _patch(db, run, plan, show_scripts=show_scripts)
    patch_hash = patch.get("patch_hash") if patch else None
    review = await review_progress(db, run, current_user, patch_hash) if patch_hash else None
    pr = await db.scalar(select(PullRequest).where(PullRequest.run_id == run.id).order_by(PullRequest.created_at.desc()).limit(1))
    ci = await latest_ci(db, run.id) if pr and pr.url.startswith("https://github.com/") else None
    conclusion = ci.get("conclusion") if ci else None
    evidence = await review_evidence(db, run, patch_hash, plan)
    for check in evidence["checks"]:
        tests = changed_test_paths(patch, check["command"]) if check["current"] else []
        check["regression_tests"] = tests
        if check["regression"] and (not tests or check["regression"].get("test_paths") != tests):
            check["regression"] = None
    if plan and patch and patch.get("verified") and patch.get("origin") == "captured":
        await attach_prior_result(db, plan, evidence["checks"])
    return {
        "run_id": str(run.id), "state": run.state, "patch": patch,
        "regression_tests": changed_test_paths(patch),
        "progress": _progress_response(review),
        "scope": plan.plan_json.get("files_to_modify", []) + plan.plan_json.get("tests_to_add", []) if plan else [],
        "source": plan.plan_json.get("source") if plan else None,
        "pr": {
            "id": str(pr.id), "number": abs(pr.pr_number), "status": review_status(pr, conclusion),
            "local": pr.url.startswith("local://"), "ci_status": conclusion,
            "github": ci["github"] if ci else None,
            "failure": ci.get("root_cause") if ci and ci.get("conclusion") == "failure" else None,
            "url": pr.url if pr.url.startswith("https://github.com/") else None,
        } if pr else None,
        **evidence,
    }


@router.get("/{run_id}/review/changes-since/{earlier_run_id}")
async def changes_since(
    run_id: UUID, earlier_run_id: UUID, response: Response,
    patch_hash: str = Query(pattern=r"^[a-f0-9]{64}$"), earlier_hash: str = Query(pattern=r"^[a-f0-9]{64}$"),
    db: AsyncSession = Depends(get_db), current_user: CurrentUser = Depends(get_current_user),
) -> dict:
    if not is_local_owner(current_user):
        raise HTTPException(403, detail="Use the local owner workspace to compare snapshot attempts.")
    response.headers["Cache-Control"] = "private, no-store"
    current = await require_run_access(db, run_id=run_id, current_user=current_user)
    earlier = await require_run_access(db, run_id=earlier_run_id, current_user=current_user)
    try:
        return await compare_attempts(db, current, earlier, patch_hash=patch_hash, earlier_hash=earlier_hash)
    except ValueError as exc:
        raise HTTPException(409, detail=str(exc)) from exc


@router.post("/{run_id}/checks/{validation_id}/compare", status_code=202)
async def compare_check(
    run_id: UUID, validation_id: UUID, request: ComparisonRequest,
    db: AsyncSession = Depends(get_db), current_user: CurrentUser = Depends(get_current_user),
    _rate_limit: None = Depends(rate_limit("compare-check", limit_attr="rate_limit_expensive_per_minute")),
) -> dict:
    require_role(current_user, "admin")
    run = await require_run_access(db, run_id=run_id, current_user=current_user, action="write")
    plan = await db.get(Plan, run.plan_id) if run.plan_id else None
    patch = await _patch(db, run, plan)
    if (
        not patch or not patch["verified"] or patch["origin"] != "captured"
        or patch["patch_hash"] != request.patch_hash
    ):
        raise HTTPException(status_code=409, detail="Refresh the verified patch before comparing checks.")
    try:
        response, job = await request_comparison(
            db, validation_id=validation_id, run_id=run_id, actor=current_user.username, patch_hash=request.patch_hash,
            test_paths=request.test_paths, patch=patch,
        )
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if job:
        try:
            compare_check_task.delay(str(job))
        except Exception as exc:
            await block_comparison(db, job, "The comparison queue is unavailable.", queued_only=True)
            raise HTTPException(status_code=503, detail="The comparison queue is unavailable.") from exc
    return response


@router.patch("/{run_id}/review")
async def update_review(
    run_id: UUID, request: ReviewUpdate,
    db: AsyncSession = Depends(get_db), current_user: CurrentUser = Depends(get_current_user),
) -> dict:
    await require_run_access(db, run_id=run_id, current_user=current_user, action="write")
    run = await db.get(AgentRun, run_id, with_for_update=True, populate_existing=True)
    plan = await db.get(Plan, run.plan_id) if run.plan_id else None
    patch = await _patch(db, run, plan)
    if not patch or not patch["verified"] or patch["patch_hash"] != request.patch_hash:
        raise HTTPException(status_code=409, detail="The patch changed or could not be verified. Reload the review.")
    paths = {change["path"] for change in patch["changed_files"]}
    progress = await review_progress(db, run, current_user, request.patch_hash)
    if progress.completed_at:
        raise HTTPException(status_code=409, detail="This review is already finished.")
    if request.finish:
        pr = await db.scalar(select(PullRequest).where(PullRequest.run_id == run.id).with_for_update())
        if (
            not pr or not pr.url.startswith("local://") or run.state not in {"LOCAL_REVIEW", "WAIT_FOR_CI"}
            or not plan or plan.approval_status != "approved" or not approved_plan_hash_matches(plan)
        ):
            raise HTTPException(status_code=409, detail="Finish inspecting all files in the current approved local patch first.")
        proof = await review_evidence(db, run, request.patch_hash, plan)
        try:
            require_complete_review(patch, request.patch_hash, progress, proof)
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        progress.completed_at = utc_now()
        pr.status = "reviewed"
        await transition_run(
            db, run=run, next_state="LOCAL_REVIEWED", actor_type="user", actor_id=current_user.username,
            reason="Finished reviewing the local patch. No GitHub approval, merge or remote CI is implied.",
            metadata={"patch_hash": request.patch_hash},
        )
    else:
        if request.path not in paths or (request.note is None and request.viewed is None):
            raise HTTPException(status_code=422, detail="Choose a changed file and record a note or viewed state.")
        if request.viewed is not None:
            viewed = set(progress.viewed_files)
            (viewed.add if request.viewed else viewed.discard)(request.path)
            progress.viewed_files = sorted(viewed)
        if request.note is not None:
            notes = dict(progress.notes)
            if request.note.strip():
                notes[request.path] = redact_text(request.note.strip())
            else:
                notes.pop(request.path, None)
            progress.notes = notes
    db.add(progress)
    await record_audit(
        db, actor_type="user", actor_id=current_user.username, entity_type="agent_run", entity_id=str(run.id),
        action="review.completed" if request.finish else "review.updated",
        metadata={"patch_hash": request.patch_hash, "files_viewed": len(progress.viewed_files)},
    )
    await db.commit()
    return _progress_response(progress)
