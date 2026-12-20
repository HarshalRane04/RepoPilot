from __future__ import annotations

import asyncio
from pathlib import Path
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.db.models import Issue, Plan, RepositoryIndex
from app.services.path_safety import UnsafePathError, existing_directory_under_root


def source_mode(installation_id: str) -> str:
    if installation_id == "local-prompts" or installation_id.startswith("local:"):
        return "local"
    return "oauth_discovery" if installation_id.startswith("oauth:") or not installation_id else "github_app"


async def current_index(db: AsyncSession, repository_id: UUID) -> RepositoryIndex | None:
    return await db.scalar(
        select(RepositoryIndex)
        .where(RepositoryIndex.repository_id == repository_id, RepositoryIndex.status == "ready")
        .order_by(RepositoryIndex.created_at.desc(), RepositoryIndex.id.desc())
        .limit(1)
    )


def source_identity(index: RepositoryIndex) -> dict[str, str]:
    return {
        "repository_id": str(index.repository_id),
        "commit_sha": index.commit_sha,
        "content_fingerprint": index.content_fingerprint,
    }


def read_only_paths(index: RepositoryIndex) -> set[str]:
    links = (getattr(index, "metadata_json", None) or {}).get("git_links", {})
    return links.keys() | set(links.values())


def require_editable_paths(index: RepositoryIndex, paths: list[str]) -> None:
    if read_only_paths(index).intersection(paths):
        raise ValueError("Git link copies and their targets are read-only. Choose other files or import without the links.")


def require_indexed_source(index: RepositoryIndex | None) -> Path:
    if index is None or not index.chunks_indexed:
        raise ValueError("Index the repository before planning. It has no searchable source files.")
    try:
        return existing_directory_under_root(
            index.source_path, root_value=settings.repository_workspace_root, label="Repository source"
        )
    except UnsafePathError as exc:
        raise ValueError("The indexed checkout is unavailable. Re-index the repository and refresh the plan.") from exc


async def verify_plan_source(db: AsyncSession, plan: Plan, *, path: str | None = None) -> None:
    """Pin new plans to the checkout the reviewer saw. Legacy plans still require an index at execution."""
    if "source" not in plan.plan_json:
        return
    issue = await db.get(Issue, plan.issue_id)
    if issue is None:
        raise ValueError("The task for this plan is unavailable.")
    index = await current_index(db, issue.repository_id)
    source = require_indexed_source(index)
    if plan.plan_json["source"] != source_identity(index):
        raise ValueError("The repository changed after planning. Generate a new plan for the current source.")
    if getattr(index, "metadata_json", {}).get("snapshot_sha256"):
        from app.services.local_projects import read_snapshot

        await asyncio.to_thread(read_snapshot, index)
    if path is not None or getattr(plan, "approval_status", None) == "approved":
        require_editable_paths(index, plan.plan_json.get("files_to_modify", []) + plan.plan_json.get("tests_to_add", []))
    if path is not None and source != await asyncio.to_thread(Path(path).resolve):
        raise ValueError("The selected workspace does not match the reviewed repository.")
