"""Personal reading list. Explicit open, refresh and comparison actions can contact GitHub."""

from typing import Literal
from uuid import UUID

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer

from app.services.review_evidence import reviewer_key
from app.core.config import settings
from app.db.models import Installation, Repository, SavedPull, utc_now
from app.db.session import get_db
from app.services.audit import record_audit
from app.services.auth import CurrentUser, get_current_user
from app.services.authorization import ROLE_LEVELS, require_role
from app.services.github_app import GitHubAppTokenProvider, GitHubIntegrationError
from app.services.pull_check_comparison import compare_pull_checks
from app.services.pull_reader import PullReadError, PullRef, PullSnapshot, read_pull
from app.services.runtime_secrets import effective_settings
from app.services.security_envelope import rate_limit, redact_text

router = APIRouter()
fetch_limit = Depends(rate_limit("read-pulls", limit_attr="rate_limit_expensive_per_minute"))
MAX_SAVED = 60


class OpenPull(BaseModel):
    model_config = ConfigDict(extra="forbid")
    url: str = Field(min_length=1, max_length=1024)
    access: Literal["public", "installation"] = "public"


class SavedVersion(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: int = Field(ge=1)


class PullNote(SavedVersion):
    path: str = Field(min_length=1, max_length=2048)
    viewed: bool | None = None
    note: str | None = Field(default=None, max_length=4000)


def _parse(url: str) -> PullRef:
    try:
        return PullRef.parse(url)
    except PullReadError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc


def _progress(row: SavedPull) -> dict:
    return {
        "version": row.version, "viewed": row.viewed_files,
        "notes": [{"path": path, **note} for path, note in row.notes.items()],
    }


def _summary(row: SavedPull) -> dict:
    return {
        "id": str(row.id), "url": row.url, "access": row.access, "fetched_at": row.fetched_at,
        "viewed_count": len(row.viewed_files), "version": row.version,
        **{k: v for k, v in row.summary.items() if k not in {"description", "description_truncated"}},
    }


def _detail(row: SavedPull) -> dict:
    return {
        **_summary(row), **_progress(row), "files": row.files, "checks": row.checks,
        "description": row.summary.get("description"),
        "description_truncated": row.summary.get("description_truncated", False),
    }


def _require_version(row: SavedPull, version: int) -> None:
    if row.version != version:
        raise HTTPException(status_code=409, detail="This review changed in another tab. Reload it before saving.")


async def _connected(db: AsyncSession, user: CurrentUser, ref: PullRef) -> tuple[UUID, str]:
    require_role(user, "admin")
    config = effective_settings(settings)
    install_id = config.github_installation_id
    if (
        not install_id or not install_id.isdecimal() or not config.github_app_verified_at
        or config.github_app_verified_installation_id != install_id
        or config.github_api_base_url.rstrip("/") != "https://api.github.com"
    ):
        raise HTTPException(status_code=409, detail="Verify your GitHub.com App installation in Settings first.")
    repo_id = await db.scalar(
        select(Repository.id).join(Installation, Repository.installation_id == Installation.id).where(
            Installation.github_installation_id == install_id,
            func.lower(Repository.owner) == ref.owner, func.lower(Repository.name) == ref.name,
        )
    )
    if repo_id is None:
        raise HTTPException(status_code=403, detail="Connect the exact repository to the verified GitHub App first.")
    return repo_id, install_id


async def _load(
    db: AsyncSession, user: CurrentUser, pull_id: UUID, *, lock: bool = False, deleting: bool = False,
) -> SavedPull:
    require_role(user, "viewer")
    stmt = select(SavedPull).where(SavedPull.id == pull_id, SavedPull.reviewer == reviewer_key(user))
    if lock:
        stmt = stmt.with_for_update().execution_options(populate_existing=True)
    row = await db.scalar(stmt)
    if not row:
        raise HTTPException(status_code=404, detail="Saved PR not found in your reading list.")
    if not deleting and row.access == "installation":
        repo_id, _ = await _connected(db, user, _parse(row.url))
        if row.repository_id != repo_id:
            raise HTTPException(status_code=409, detail="The connected repository changed. Remove the saved PR.")
    return row


async def _review_token(ref: PullRef, installation: str | None) -> str | None:
    if installation:
        try:
            return await GitHubAppTokenProvider().create_installation_access_token(
                installation, review_repository=ref.name,
            )
        except (GitHubIntegrationError, httpx.HTTPError, ValueError, OSError) as exc:
            raise HTTPException(
                status_code=502,
                detail="Check the GitHub App's read permissions for pull requests, checks and commit statuses.",
            ) from exc
    return None


async def _fetch(ref: PullRef, installation: str | None, previous: PullSnapshot | None = None) -> PullSnapshot:
    token = await _review_token(ref, installation)
    try:
        return await read_pull(ref, token=token, previous=previous)
    except PullReadError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc


async def _audit(db: AsyncSession, user: CurrentUser, row: SavedPull, action: str) -> None:
    await record_audit(
        db, actor_type="user", actor_id=user.username, entity_type="saved_pull", entity_id=str(row.id),
        action=f"saved_pull.{action}", metadata={"access": row.access, "version": row.version},
    )


@router.get("")
async def list_saved(
    current_user: CurrentUser = Depends(get_current_user), db: AsyncSession = Depends(get_db),
) -> dict:
    require_role(current_user, "viewer")
    stmt = select(SavedPull).options(defer(SavedPull.files), defer(SavedPull.checks), defer(SavedPull.notes)).where(
        SavedPull.reviewer == reviewer_key(current_user)
    )
    # Metadata for a removed/unverified installation must not leak into the public list.
    config = effective_settings(settings)
    if (
        ROLE_LEVELS[current_user.role] < ROLE_LEVELS["admin"] or not config.github_app_verified_at
        or not config.github_installation_id or config.github_installation_id != config.github_app_verified_installation_id
    ):
        stmt = stmt.where(SavedPull.access == "public")
    else:
        installed = select(Repository.id).join(Installation).where(
            Installation.github_installation_id == config.github_installation_id,
        )
        stmt = stmt.where((SavedPull.access == "public") | SavedPull.repository_id.in_(installed))
    rows = (await db.scalars(stmt.order_by(SavedPull.fetched_at.desc(), SavedPull.id).limit(MAX_SAVED))).all()
    return {"items": [_summary(row) for row in rows], "limit": MAX_SAVED}


@router.post("", dependencies=[fetch_limit])
async def open_saved(
    request: OpenPull,
    current_user: CurrentUser = Depends(get_current_user), db: AsyncSession = Depends(get_db),
) -> dict:
    require_role(current_user, "viewer")
    ref = _parse(request.url)
    repo_id, installation = await _connected(db, current_user, ref) if request.access == "installation" else (None, None)
    reviewer = reviewer_key(current_user)
    identity = {"reviewer": reviewer, "url": ref.url, "access": request.access}
    existing = await db.scalar(select(SavedPull.id).filter_by(**identity))
    if existing:
        return {"id": str(existing), "existing": True}
    count = await db.scalar(select(func.count()).select_from(SavedPull).where(SavedPull.reviewer == reviewer))
    if count >= MAX_SAVED:
        raise HTTPException(status_code=409, detail=f"Remove an older PR first. Your reading list holds {MAX_SAVED} PRs.")
    await db.commit()  # Release the connection before waiting on the network.
    snapshot = await _fetch(ref, installation)
    saved = await db.scalar(
        insert(SavedPull).values(
            **identity, repository_id=repo_id, fetched_at=utc_now(),
            summary=snapshot.summary, files=snapshot.files, checks=snapshot.checks,
        ).on_conflict_do_nothing(constraint="uq_saved_pull_access").returning(SavedPull)
    )
    if not saved:
        existing = await db.scalar(select(SavedPull.id).filter_by(**identity))
        if not existing:
            raise HTTPException(status_code=409, detail="This PR changed while importing. Try again.")
        return {"id": str(existing), "existing": True}
    await _audit(db, current_user, saved, "opened")
    await db.commit()
    return {"id": str(saved.id), "existing": False}


@router.get("/{pull_id}")
async def get_saved(
    pull_id: UUID, current_user: CurrentUser = Depends(get_current_user), db: AsyncSession = Depends(get_db),
) -> dict:
    return _detail(await _load(db, current_user, pull_id))


@router.post("/{pull_id}/compare-checks", dependencies=[fetch_limit])
async def compare_saved_checks(
    pull_id: UUID, request: SavedVersion,
    current_user: CurrentUser = Depends(get_current_user), db: AsyncSession = Depends(get_db),
) -> dict:
    row = await _load(db, current_user, pull_id)
    _require_version(row, request.version)
    ref, head, base = _parse(row.url), row.summary["head"], row.summary["base"]
    checks = list(row.checks)
    installation = effective_settings(settings).github_installation_id if row.access == "installation" else None
    private = row.access == "installation"
    await db.commit()
    token = await _review_token(ref, installation)
    if private and not token:
        raise HTTPException(403, detail="Reconnect the GitHub App before comparing this PR.")
    try:
        results = await compare_pull_checks(ref, checks=checks, head=head, base=base, token=token)
    except PullReadError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc
    # Recheck the reviewer, current installation access and version after I/O.
    row = await _load(db, current_user, pull_id, lock=True)
    _require_version(row, request.version)
    return {"id": str(pull_id), "version": row.version, "head": head, "base": base, "checks": results}


@router.post("/{pull_id}/refresh", dependencies=[fetch_limit])
async def refresh_saved(
    pull_id: UUID, request: SavedVersion,
    current_user: CurrentUser = Depends(get_current_user), db: AsyncSession = Depends(get_db),
) -> dict:
    row = await _load(db, current_user, pull_id)
    _require_version(row, request.version)
    ref = _parse(row.url)
    previous = PullSnapshot(summary=row.summary, files=row.files, checks=row.checks)
    installation = effective_settings(settings).github_installation_id if row.access == "installation" else None
    await db.commit()
    snapshot = await _fetch(ref, installation, previous)
    row = await _load(db, current_user, pull_id, lock=True)
    _require_version(row, request.version)
    old = {item["path"]: item["fingerprint"] for item in previous.files}
    row.viewed_files = [
        item["path"] for item in snapshot.files
        if item["path"] in row.viewed_files and item["fingerprint"] == old.get(item["path"])
    ]
    row.files = snapshot.files
    row.summary = snapshot.summary
    row.checks = snapshot.checks
    row.fetched_at = utc_now()
    row.version += 1
    await _audit(db, current_user, row, "refreshed")
    await db.commit()
    return _detail(row)


@router.patch("/{pull_id}", dependencies=[Depends(rate_limit("pull-note"))])
async def update_saved(
    pull_id: UUID, request: PullNote,
    current_user: CurrentUser = Depends(get_current_user), db: AsyncSession = Depends(get_db),
) -> dict:
    row = await _load(db, current_user, pull_id, lock=True)
    _require_version(row, request.version)
    item = next((f for f in row.files if f["path"] == request.path), None)
    remove_note = request.note is not None and not request.note.strip()
    if not item and not (request.path in row.notes and remove_note and request.viewed is None):
        raise HTTPException(status_code=422, detail="Select a current file or remove an outdated note.")
    if request.note is None and request.viewed is None:
        raise HTTPException(status_code=422, detail="Choose a viewed state or write a note.")
    if request.viewed is not None:
        viewed = set(row.viewed_files)
        (viewed.add if request.viewed else viewed.discard)(request.path)
        row.viewed_files = sorted(viewed)
    if request.note is not None:
        notes = dict(row.notes)
        if remove_note:
            notes.pop(request.path, None)
        elif item:
            notes[request.path] = {
                "text": redact_text(request.note.strip().replace("\x00", "")),
                "head": row.summary["head"], "fingerprint": item["fingerprint"],
            }
        row.notes = notes
    row.version += 1
    await db.commit()
    return _progress(row)


@router.delete("/{pull_id}", status_code=204)
async def remove_saved(
    pull_id: UUID, version: int = Query(ge=1),
    current_user: CurrentUser = Depends(get_current_user), db: AsyncSession = Depends(get_db),
) -> Response:
    row = await _load(db, current_user, pull_id, lock=True, deleting=True)
    _require_version(row, version)
    await _audit(db, current_user, row, "removed")
    await db.delete(row)
    await db.commit()
    return Response(status_code=204)
