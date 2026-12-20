"""Return finished local work as reviewed file contents and allowed input hashes."""

import asyncio
import hashlib
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import AgentRun, Plan
from app.services.auth import CurrentUser
from app.services.change_review import load_change
from app.services.local_projects import SourceFile, read_plan_snapshot, validate_files, validate_git_copies
from app.services.planning import approved_plan_hash_matches
from app.services.review_evidence import require_complete_review, review_evidence, review_progress
from app.services.review_patch import patch_for_review
from app.services.source_identity import current_index
from app.services.workspace_evidence import recover_edits


def content_hashes(files: dict[str, str]) -> dict[str, str]:
    return {path: hashlib.sha256(value.encode("utf-8")).hexdigest() for path, value in files.items()}


def checkout_files(original: dict[str, str], patch: dict) -> dict[str, str]:
    # Round-trip the stored diff against its original bytes. Do not read the
    # worker's checkout or let the client select arbitrary server paths.
    edits = recover_edits(original, patch)
    validate_files([SourceFile(path=name, content=value) for name, value in (original | edits).items()])
    return edits


async def checkout_return(db: AsyncSession, run: AgentRun, user: CurrentUser, patch_hash: str) -> dict:
    if run.state != "LOCAL_REVIEWED" or not run.plan_id or not run.issue_id:
        raise ValueError("Finish the local review before bringing this patch back to Git.")
    plan = await db.get(Plan, run.plan_id)
    if (
        not plan or plan.issue_id != run.issue_id or plan.approval_status != "approved"
        or not approved_plan_hash_matches(plan)
    ):
        raise ValueError("The approved plan is missing or has changed.")
    progress = await review_progress(db, run, user, patch_hash)
    if not progress.completed_at:
        raise ValueError("This patch has no completed review for this user.")
    patch = await patch_for_review(db, run, plan)
    proof = await review_evidence(db, run, patch_hash, plan)
    require_complete_review(patch, patch_hash, progress, proof)
    source = plan.plan_json.get("source", {})
    if not source.get("repository_id"):
        raise ValueError("Missing original source.")
    index = await current_index(db, UUID(source["repository_id"]))
    metadata = index.metadata_json if index else {}
    links = metadata.get("git_links", {})
    identity = metadata.get("snapshot_sha256") if links or metadata.get("worktree_paths") else metadata.get("base_sha")
    if not index or not metadata.get("base_sha") or identity != index.commit_sha:
        raise ValueError("This review needs an original Git checkout export.")
    original = await asyncio.to_thread(read_plan_snapshot, index, plan)
    files = await asyncio.to_thread(checkout_files, original, patch)

    # A correction can supersede a first export. That exact input is the only
    # dirty copy permitted as an additional starting point, never a later draft.
    initial = plan if plan.version == 1 else await db.scalar(
        select(Plan).where(Plan.issue_id == run.issue_id, Plan.version == 1)
    )
    proposal = initial.plan_json.get("proposal", {}) if initial else {}
    imported = {}
    tip = None
    if proposal.get("kind") == "supplied" and (proposal.get("checkout") or proposal.get("head_sha")):
        if initial.plan_json.get("source") != source:
            raise ValueError("The first export belongs to another source.")
        if initial.id == plan.id:
            if proposal["patch_hash"] != patch_hash:
                raise ValueError("The exported patch differs from the approved change.")
            imported = files
        else:
            imported, _ = await load_change(db, initial)
        tip = proposal.get("head_sha")

    validate_git_copies(original, links, files.keys() | imported.keys(), metadata["base_sha"])
    return {
        **({"git_links": links} if links else {}),
        "version": 1, "run": str(run.id), "patch": patch_hash, "base": metadata["base_sha"], "tip": tip,
        "original": content_hashes(original), "imported": content_hashes(imported), "files": files,
    }
