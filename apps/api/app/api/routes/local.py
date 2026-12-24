import asyncio
import io
import zipfile
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.routes.integrations import is_local_owner
from app.core.config import settings
from app.db.models import SourceCheck
from app.db.session import get_db
from app.services.audit import record_audit
from app.services.auth import CurrentUser, get_current_user
from app.services.authorization import require_plan_access, require_repository_access, require_role, require_run_access
from app.services.change_review import preview_proposal, propose_review
from app.services.check_comparison import block_comparison
from app.services.checkout_return import checkout_return
from app.services.original_check import OriginalCheckBlocked, original_check, recorded_original
from app.services.local_projects import (
    SAMPLE_FILES, SAMPLE_PROMPT, SAMPLE_TITLE, ImportProject, ProposedChange, index_snapshot, local_project_blocker,
    read_snapshot, validate_files, validate_git_copies,
)
from app.services.runtime_secrets import effective_settings
from app.services.security_envelope import rate_limit
from app.services.source_identity import current_index

from app.worker.tasks import check_source_task

router = APIRouter()


def _require_local(user: CurrentUser) -> None:
    require_role(user, "admin")
    if reason := local_project_blocker(effective_settings(settings)):
        raise HTTPException(status_code=409, detail=reason)


@router.post("/sample", status_code=201)
async def sample_project(
    current_user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    _rate_limit: None = Depends(rate_limit("local-import", limit_attr="rate_limit_expensive_per_minute")),
) -> dict:
    _require_local(current_user)
    repo, index = await index_snapshot(db, name="page-count", files=SAMPLE_FILES, sample=True)
    return {
        "repository_id": str(repo.id), "name": repo.name, "files": index.files_indexed,
        "title": SAMPLE_TITLE, "prompt": SAMPLE_PROMPT,
    }


@router.post("/import", status_code=201)
async def import_project(
    request: ImportProject,
    current_user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    _rate_limit: None = Depends(rate_limit("local-import", limit_attr="rate_limit_expensive_per_minute")),
) -> dict:
    _require_local(current_user)
    if not request.trusted:
        raise HTTPException(status_code=422, detail="Check the files and confirm that you trust this code before importing.")
    issue = None
    proposal = request.proposal
    preview = None
    try:
        files = await asyncio.to_thread(validate_files, request.files)
        if proposal is not None:
            validate_git_copies(files, request.git_links, {item.path for item in proposal.files}, request.base_sha)
            if request.worktree_paths:
                raise ValueError("Choose a working copy or a patch for review, without combining them.")
            if (proposal.checkout or proposal.head_sha) and not request.base_sha:
                raise ValueError("Git changes need a base revision.")
            preview = await asyncio.to_thread(preview_proposal, files, proposal)
        repo, index = await index_snapshot(
            db, name=request.name, files=files, base_sha=request.base_sha, worktree_paths=request.worktree_paths,
            git_links=request.git_links, omitted_config_count=request.omitted_config_count,
        )
        await record_audit(
            db, actor_type="user", actor_id=current_user.username, action="snapshot.imported", entity_type="repository",
            entity_id=str(repo.id), metadata={"file_count": index.files_indexed, "index_id": str(index.id)},
        )
        if proposal is not None and preview is not None:
            issue = await propose_review(
                db, repo=repo, index=index, change=proposal, preview=preview,
                actor=current_user.username, request_id=request.request_id,
            )
        await db.commit()
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"repository_id": str(repo.id), "name": repo.name, "files": index.files_indexed, "issue_id": str(issue.id) if issue else None}


async def _files(db: AsyncSession, repo_id: UUID, user: CurrentUser) -> dict[str, str]:
    await require_repository_access(db, repository_id=repo_id, current_user=user, action="read")
    index = await current_index(db, repo_id)
    if not index or not index.metadata_json.get("snapshot_sha256"):
        raise HTTPException(status_code=404, detail="No local snapshot exists for this repository.")
    try:
        return await asyncio.to_thread(read_snapshot, index)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


class SnapshotEdits(BaseModel):
    model_config = ConfigDict(extra="forbid")
    index_id: UUID
    request_id: UUID
    proposal: ProposedChange


@router.post("/{repo_id}/propose", status_code=201)
async def review_edits(
    repo_id: UUID, request: SnapshotEdits,
    current_user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    _rate_limit: None = Depends(rate_limit("local-import", limit_attr="rate_limit_expensive_per_minute")),
) -> dict:
    """Build an exact-change review from edits to an existing immutable local snapshot."""
    _require_local(current_user)
    repository = await require_repository_access(db, repository_id=repo_id, current_user=current_user, action="write")
    index = await current_index(db, repo_id)
    if not index or index.id != request.index_id or not index.metadata_json.get("snapshot_sha256"):
        raise HTTPException(status_code=409, detail="The selected snapshot changed. Reopen the repository.")
    try:
        if request.proposal.origin():
            raise ValueError("Git source details can only be attached when importing a checkout.")
        files = await asyncio.to_thread(read_snapshot, index)
        preview = await asyncio.to_thread(preview_proposal, files, request.proposal)
        issue = await propose_review(
            db, repo=repository, index=index, change=request.proposal, preview=preview,
            actor=current_user.username, request_id=request.request_id,
        )
        await db.commit()
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"issue_id": str(issue.id)}


@router.get("/{repo_id}/files")
async def source_files(
    repo_id: UUID, current_user: CurrentUser = Depends(get_current_user), db: AsyncSession = Depends(get_db),
) -> dict:
    files = await _files(db, repo_id, current_user)
    return {"files": [{"path": path, "content": files[path]} for path in sorted(files)]}


@router.get("/{repo_id}/source.zip")
async def download_source(
    repo_id: UUID, current_user: CurrentUser = Depends(get_current_user), db: AsyncSession = Depends(get_db),
) -> Response:
    files = await _files(db, repo_id, current_user)
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for path, content in files.items():
            archive.writestr(path, content.encode())
    return Response(
        output.getvalue(), media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="source-{repo_id}.zip"', "Cache-Control": "private, no-store"},
    )


@router.get("/checkout/{run_id}")
async def return_checkout(
    run_id: UUID, response: Response, patch_hash: str = Query(pattern=r"^[a-f0-9]{64}$"),
    current_user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    _rate_limit: None = Depends(rate_limit("checkout-return", limit_attr="rate_limit_expensive_per_minute")),
) -> dict:
    """Read-only, pinned return from the signed-in local reviewer's finished run."""
    _require_local(current_user)
    if not is_local_owner(current_user):
        raise HTTPException(status_code=403, detail="Checkout return requires a single-user local installation.")
    response.headers["Cache-Control"] = "private, no-store"
    run = await require_run_access(db, run_id=run_id, current_user=current_user)
    try:
        return await checkout_return(db, run, current_user, patch_hash)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


_CHECK_UNAVAILABLE = "Refresh the task and verify its original snapshot and check command."


class SourceApproval(BaseModel):
    model_config = ConfigDict(extra="forbid")
    scope_hash: str = Field(pattern="^[0-9a-f]{64}$")


@router.get("/original/{plan_id}")
async def original_status(
    plan_id: UUID, current_user: CurrentUser = Depends(get_current_user), db: AsyncSession = Depends(get_db),
    recorded_run: UUID | None = None,
) -> dict:
    if not is_local_owner(current_user):
        return {"available": False}
    plan = await require_plan_access(db, plan_id=plan_id, current_user=current_user)
    try:
        if recorded_run:
            return await recorded_original(db, plan, run_id=recorded_run, actor=current_user.username)
        result, _ = await original_check(db, plan, actor=current_user.username)
    except OriginalCheckBlocked as exc:
        return {"available": False, "reason": exc.guidance}
    except ValueError:
        return {"available": False, "reason": _CHECK_UNAVAILABLE}
    return result


@router.post("/original/{plan_id}", status_code=202)
async def check_original(
    plan_id: UUID, request: SourceApproval, current_user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    _rate_limit: None = Depends(rate_limit("compare-check", limit_attr="rate_limit_expensive_per_minute")),
) -> dict:
    _require_local(current_user)
    if not is_local_owner(current_user):
        raise HTTPException(403, detail="Checking the original requires a local workspace owner.")
    plan = await require_plan_access(db, plan_id=plan_id, current_user=current_user, action="approve")
    try:
        result, job = await original_check(db, plan, actor=current_user.username, confirm=request.scope_hash)
    except OriginalCheckBlocked as exc:
        raise HTTPException(409, detail=exc.guidance) from exc
    except ValueError as exc:
        raise HTTPException(409, detail=_CHECK_UNAVAILABLE) from exc
    if job:
        try:
            check_source_task.delay(str(job))
        except Exception as exc:
            reason = "The original check queue is unavailable."
            await block_comparison(db, job, reason, queued_only=True, model=SourceCheck)
            raise HTTPException(503, detail=reason) from exc
    return result
