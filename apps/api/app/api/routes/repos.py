import asyncio
from datetime import datetime
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field
from repopilot_contracts import RepositoryIndexRequest
from sqlalchemy import case, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.routes.integrations import is_local_owner
from app.db.models import AuditLog, CodeChunk, Installation, Issue, Repository, RepositoryIndex
from app.db.session import get_db
from app.services.auth import CurrentUser, get_current_user
from app.services.authorization import require_repository_access, require_role
from app.services.latest import latest_ids
from app.services.repository_summary import FRAMEWORKS, summarize_files
from app.services.change_review import preview_connected, propose_review
from app.services.installation_catalog import verified_installation
from app.services.plan_contract import ConnectedChange
from app.services.runtime_secrets import effective_settings
from app.services.security_envelope import rate_limit
from app.services.source_identity import current_index, source_mode
from app.services.repo_indexer import RepositoryIndexer
from app.services.repository_workspace import RepositoryAcquisitionError, RepositoryWorkspaceManager
from app.services.audit import record_audit

router = APIRouter()


class RepositoryAcquireRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ref: str | None = Field(default=None, max_length=255)
    max_files: int = Field(default=500, ge=1, le=5000)
    max_file_bytes: int = Field(default=120_000, ge=1_000, le=2_000_000)


@router.get("")
async def list_repositories(
    current_user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[dict[str, object]]:
    require_role(current_user, "viewer")
    result = await db.execute(
        select(Repository, Installation.github_installation_id)
        .join(Installation, Installation.id == Repository.installation_id)
        .order_by(Repository.created_at.desc())
    )
    repository_rows = result.all()
    return await _repository_payloads(db, repository_rows)


async def _repository_payloads(
    db: AsyncSession,
    repository_rows: list[tuple[Repository, str]],
    *, include_legacy: bool = True,
) -> list[dict[str, object]]:
    repositories = [repository for repository, _github_installation_id in repository_rows]
    if not repositories:
        return []
    github_installation_ids = {repository.id: installation_id for repository, installation_id in repository_rows}
    repository_ids = [repository.id for repository in repositories]
    index_rows = await db.scalars(select(RepositoryIndex).where(RepositoryIndex.id.in_(
        latest_ids(RepositoryIndex, RepositoryIndex.repository_id, RepositoryIndex.created_at,
                   RepositoryIndex.repository_id.in_(repository_ids))
    )))
    latest_indexes = {item.repository_id: item for item in index_rows}
    legacy = [
        repo_id for repo_id in repository_ids
        if repo_id not in latest_indexes or "display" not in latest_indexes[repo_id].metadata_json
    ]
    summaries = await _legacy_summaries(db, legacy) if include_legacy and legacy else {}
    responses: list[dict[str, object]] = []
    for repo in repositories:
        github_installation_id = github_installation_ids.get(repo.id, "")
        responses.append(
            _repository_response(
                repo=repo,
                github_installation_id=github_installation_id,
                legacy=summaries.get(repo.id, {}),
                latest_index=latest_indexes.get(repo.id),
            )
        )
    result = _canonicalize_repository_responses(responses)
    counts = dict((await db.execute(_issue_counts(result))).all())
    for item in result:
        item["issue_count"] = counts.get(UUID(str(item["id"])), 0)
    return result


def _issue_counts(repositories):
    """Return one row per workspace instead of transferring every historical issue."""
    aliases = {
        UUID(alias): UUID(item["id"])
        for item in repositories for alias in item["alias_ids"] if item["id"] != alias
    }
    repo_ids = [UUID(item["id"]) for item in repositories] + list(aliases)
    group = Issue.repository_id
    count = func.count()
    if aliases:
        # Only upstream issue numbers repeat across installations. A local
        # task with a negative number remains unique to its own checkout.
        group = case(aliases, value=Issue.repository_id, else_=Issue.repository_id)
        count = func.count(Issue.number.distinct()).filter(Issue.number >= 0) + func.count().filter(Issue.number < 0)
    return select(group, count).where(Issue.repository_id.in_(repo_ids)).group_by(group)


@router.get("/{repo_id}")
async def get_repository(
    repo_id: UUID,
    current_user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, object]:
    repository = await require_repository_access(db, repository_id=repo_id, current_user=current_user, action="read")
    aliases = await db.execute(
        select(Repository, Installation.github_installation_id)
        .join(Installation, Installation.id == Repository.installation_id)
        .where(
            func.lower(Repository.owner) == repository.owner.casefold(),
            func.lower(Repository.name) == repository.name.casefold(),
        )
        .order_by(Repository.created_at.desc())
    )
    responses = await _repository_payloads(db, list(aliases.all()))
    if not responses:
        raise HTTPException(status_code=404, detail="Repository installation record is missing.")
    return next(item for item in responses if str(repo_id) in item["alias_ids"])


def _repository_response(
    *,
    repo: Repository,
    github_installation_id: str,
    legacy: dict,
    latest_index: RepositoryIndex | None,
) -> dict[str, object]:
    acquirable = source_mode(github_installation_id) == "github_app"
    metadata = latest_index.metadata_json if latest_index else {}
    display = metadata.get("display", legacy)
    indexer = RepositoryIndexer()
    index_stale = indexer.index_metadata_is_stale(latest_index) if latest_index else bool(legacy)
    return {
        "id": str(repo.id),
        "installation_id": str(repo.installation_id),
        "source_mode": source_mode(github_installation_id),
        "acquirable": acquirable,
        "owner": repo.owner,
        "name": repo.name,
        "default_branch": repo.default_branch,
        "last_indexed_sha": repo.last_indexed_sha,
        "index_id": str(latest_index.id) if latest_index else None,
        "index_status": latest_index.status if latest_index else None,
        "indexed_at": latest_index.created_at if latest_index else None,
        "content_fingerprint": latest_index.content_fingerprint if latest_index else None,
        "chunker_version": latest_index.chunker_version if latest_index else None,
        "indexed_file_count": latest_index.files_indexed if latest_index else legacy.get("files", 0),
        "code_chunk_count": latest_index.chunks_indexed if latest_index else legacy.get("chunks", 0),
        "test_file_count": display.get("test_file_count", 0),
        "language": display.get("language"),
        "framework": display.get("framework"),
        "embedding_provider": latest_index.embedding_provider if latest_index else legacy.get("provider"),
        "embedding_model": latest_index.embedding_model if latest_index else legacy.get("model"),
        "embedding_dimensions": latest_index.embedding_dimensions if latest_index else legacy.get("dimensions"),
        "is_sample": bool(metadata.get("sample")),
        "snapshot": bool(metadata.get("snapshot_sha256")),
        "base_sha": metadata.get("base_sha"),
        **({"git_links": metadata["git_links"]} if metadata.get("git_links") else {}),
        "omitted_config_count": metadata.get("omitted_config_count", 0),
        "worktree_count": len(metadata.get("worktree_paths", [])),
        "index_stale": index_stale,
    }


def _canonicalize_repository_responses(
    responses: list[dict[str, object]],
) -> list[dict[str, object]]:
    groups: dict[str, list[dict[str, object]]] = {}
    for response in responses:
        canonical_id = _canonical_repository_id(str(response["owner"]), str(response["name"]))
        if response.get("source_mode") == "local":
            canonical_id = f"local:{response['id']}"
        groups.setdefault(canonical_id, []).append(response)

    canonical: list[dict[str, object]] = []
    index_fields = (
        "last_indexed_sha",
        "index_id",
        "index_status",
        "indexed_at",
        "content_fingerprint",
        "chunker_version",
        "indexed_file_count",
        "code_chunk_count",
        "test_file_count",
        "language",
        "framework",
        "embedding_provider",
        "embedding_model",
        "embedding_dimensions",
        "index_stale",
    )
    for canonical_id, aliases in groups.items():
        preferred = max(
            aliases,
            key=lambda item: (
                bool(item.get("acquirable")),
                item.get("indexed_at") is not None,
                _timestamp_value(item.get("indexed_at")),
            ),
        )
        index_evidence = max(
            aliases,
            key=lambda item: (item.get("indexed_at") is not None, _timestamp_value(item.get("indexed_at"))),
        )
        merged = dict(preferred)
        if index_evidence.get("indexed_at") is not None:
            for field in index_fields:
                merged[field] = index_evidence.get(field)
        alias_ids = [str(preferred["id"]), *sorted(str(item["id"]) for item in aliases if item is not preferred)]
        merged.update(
            {
                "canonical_id": canonical_id,
                "indexed_repository_id": str(index_evidence["id"]) if index_evidence.get("indexed_at") else None,
                "alias_ids": alias_ids,
                "installation_ids": sorted({str(item["installation_id"]) for item in aliases}),
                "source_modes": sorted({str(item["source_mode"]) for item in aliases}),
            }
        )
        canonical.append(merged)
    return canonical


def _canonical_repository_id(owner: str, name: str) -> str:
    return f"{owner.strip().casefold()}/{name.strip().casefold()}"


def _timestamp_value(value: object) -> float:
    if isinstance(value, datetime):
        return value.timestamp()
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
        except ValueError:
            return 0.0
    return 0.0


@router.post("/{repo_id}/index", status_code=202)
async def trigger_repository_index(
    repo_id: UUID,
    request: RepositoryIndexRequest,
    current_user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, object]:
    try:
        repository = await require_repository_access(db, repository_id=repo_id, current_user=current_user, action="write")
        installation = await db.get(Installation, repository.installation_id)
        if installation and source_mode(installation.github_installation_id) == "local":
            raise HTTPException(status_code=409, detail="Import a new snapshot to change local source files.")
        result = await RepositoryIndexer().index_repository(db, repository_id=repository.id, request=request)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return result.model_dump(mode="json")


@router.post("/{repo_id}/acquire", status_code=202)
async def acquire_and_index_repository(
    repo_id: UUID,
    request: RepositoryAcquireRequest | None = None,
    current_user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, object]:
    repository = await require_repository_access(db, repository_id=repo_id, current_user=current_user, action="write")
    installation = await db.get(Installation, repository.installation_id)
    if installation is None:
        raise HTTPException(status_code=409, detail="Repository installation record is missing.")
    if source_mode(installation.github_installation_id) == "local":
        raise HTTPException(status_code=409, detail="Local snapshots cannot be fetched from GitHub.")
    if installation.github_installation_id.startswith("oauth:"):
        raise HTTPException(
            status_code=409,
            detail="This repository was discovered through OAuth only. Install the GitHub App on it before acquisition.",
        )
    request = request or RepositoryAcquireRequest()
    try:
        acquired = await RepositoryWorkspaceManager().acquire(
            repository=repository,
            installation=installation,
            ref=request.ref,
        )
        indexed = await RepositoryIndexer().index_repository(
            db,
            repository_id=repository.id,
            request=RepositoryIndexRequest(
                source_path=acquired.source_path,
                commit_sha=acquired.commit_sha,
                max_files=request.max_files,
                max_file_bytes=request.max_file_bytes,
            ),
        )
    except RepositoryAcquisitionError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    await record_audit(
        db,
        actor_type="user",
        actor_id=current_user.username,
        action="repository.acquired",
        entity_type="repository",
        entity_id=str(repository.id),
        metadata={
            "ref": acquired.ref,
            "commit_sha": acquired.commit_sha,
            "files_extracted": acquired.files_extracted,
            "unpacked_bytes": acquired.unpacked_bytes,
            "index_id": indexed.index_id,
        },
    )
    await db.commit()
    return {
        "status": "ready",
        "acquisition": {
            "source_path": acquired.source_path,
            "ref": acquired.ref,
            "commit_sha": acquired.commit_sha,
            "files_extracted": acquired.files_extracted,
            "unpacked_bytes": acquired.unpacked_bytes,
        },
        "index": indexed.model_dump(mode="json"),
    }


class CheckoutReview(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request_id: UUID
    proposal: ConnectedChange


@router.post("/{repo_id}/changes", status_code=201)
async def connected_review(
    repo_id: UUID, request: CheckoutReview, x_repopilot_intent: str | None = Header(default=None),
    current_user: CurrentUser = Depends(get_current_user), db: AsyncSession = Depends(get_db),
    _limit: None = Depends(rate_limit("local-import", limit_attr="rate_limit_expensive_per_minute")),
) -> dict:
    """Import just the selected changes. This endpoint cannot push or execute anything."""
    if not is_local_owner(current_user) or x_repopilot_intent != "review-checkout":
        raise HTTPException(403, detail="Use the checkout helper on your local owner installation.")
    repo = await require_repository_access(db, repository_id=repo_id, current_user=current_user, action="admin")
    config = effective_settings()
    installation = await db.get(Installation, repo.installation_id)
    if config.sandbox_backend != "remote":
        raise HTTPException(409, detail="Start the isolated sandbox service for checkout reviews.")
    try:
        if not installation or verified_installation(config) != installation.github_installation_id:
            raise ValueError("Choose a repository connected through the verified GitHub App.")
        index = await current_index(db, repo_id)
        if not index or repo.last_indexed_sha != index.commit_sha or not await db.scalar(
            select(AuditLog.id).where(
                AuditLog.action == "repository.acquired", AuditLog.entity_id == str(repo_id),
                AuditLog.metadata_json["index_id"].as_string() == str(index.id),
                AuditLog.metadata_json["commit_sha"].as_string() == index.commit_sha,
            ).limit(1)
        ):
            raise ValueError("Fetch and index this repository from GitHub before submitting checkout changes.")
        _, preview = await asyncio.to_thread(preview_connected, index, request.proposal)
        issue = await propose_review(
            db, repo=repo, index=index, change=request.proposal, preview=preview,
            actor=current_user.username, request_id=request.request_id,
        )
        await db.commit()
    except ValueError as exc:
        raise HTTPException(409, detail=str(exc)) from exc
    return {"repository_id": str(repo.id), "issue_id": str(issue.id), "patch_hash": preview["patch_hash"]}


class ContextPreview(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    query: str = Field(min_length=1, max_length=8200)
    limit: int = Field(default=6, ge=1, le=20)


@router.post("/{repo_id}/context")
async def preview_context(
    repo_id: UUID,
    request: ContextPreview,
    current_user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, object]:
    # Keep draft prompts out of URLs, browser history and access logs.
    return await retrieve_repository_context(
        repo_id, query=request.query, limit=request.limit, current_user=current_user, db=db,
    )


@router.get("/{repo_id}/context")
async def retrieve_repository_context(
    repo_id: UUID,
    query: str = Query(min_length=1),
    limit: int = Query(default=6, ge=1, le=20),
    current_user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, object]:
    repository = await require_repository_access(db, repository_id=repo_id, current_user=current_user, action="read")
    context = await RepositoryIndexer().retrieve_context(db, repository_id=repository.id, query=query, limit=limit)
    return context.model_dump(mode="json")


@router.get("/{repo_id}/issues")
async def list_repository_issues(
    repo_id: UUID,
    current_user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, object]:
    repository = await require_repository_access(db, repository_id=repo_id, current_user=current_user, action="read")
    result = await db.execute(
        select(Issue).where(Issue.repository_id == repository.id).order_by(Issue.created_at.desc())
    )
    issues = result.scalars().all()
    return {
        "repo_id": str(repository.id),
        "issues": [
            {
                "id": str(issue.id),
                "number": issue.number,
                "title": issue.title,
                "issue_type": issue.issue_type,
                "complexity": issue.complexity,
                "risk_score": issue.risk_score,
                "status": issue.status,
                "created_at": issue.created_at,
            }
            for issue in issues
        ],
    }


async def _legacy_summaries(db: AsyncSession, repository_ids: list[UUID]) -> dict[UUID, dict]:
    """Pre-upgrade indexes have no display metadata. Never load vector or chunk bodies into the API."""
    excerpt = select(
        CodeChunk.repository_id, CodeChunk.file_path, CodeChunk.embedding_provider, CodeChunk.embedding_model,
        CodeChunk.embedding_dimensions, func.lower(func.left(CodeChunk.chunk_text, 1200)).label("snippet"),
    ).where(CodeChunk.repository_id.in_(repository_ids)).cte("excerpts").prefix_with("MATERIALIZED")
    text = excerpt.c.snippet
    framework = case(*(
        (or_(*(func.strpos(text, marker) > 0 for marker in markers)), position)
        for position, markers in enumerate(FRAMEWORKS.values())
    ), else_=len(FRAMEWORKS))
    rows = await db.execute(
        select(
            excerpt.c.repository_id, excerpt.c.file_path, func.count(), func.min(framework),
            func.min(excerpt.c.embedding_provider), func.min(excerpt.c.embedding_model),
            func.min(excerpt.c.embedding_dimensions),
        ).group_by(excerpt.c.repository_id, excerpt.c.file_path)
    )
    summaries: dict[UUID, dict] = {}
    for repo_id, path, count, rank, provider, model, dimensions in rows:
        item = summaries.setdefault(repo_id, {
            "paths": [], "chunks": 0, "rank": len(FRAMEWORKS), "provider": provider,
            "model": model, "dimensions": dimensions,
        })
        item["paths"].append(path)
        item["chunks"] += count
        item["rank"] = min(item["rank"], rank)
    for item in summaries.values():
        paths = item.pop("paths")
        item.update(summarize_files(paths, []))
        item["files"] = len(paths)
        rank = item.pop("rank")
        item["framework"] = list(FRAMEWORKS)[rank] if rank < len(FRAMEWORKS) else None
    return summaries
