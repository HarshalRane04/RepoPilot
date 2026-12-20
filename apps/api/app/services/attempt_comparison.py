"""Compare two attempts from the same immutable source for display only."""

import asyncio
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import AgentRun, Issue, Plan
from app.services.local_projects import read_plan_snapshot
from app.services.review_evidence import review_evidence
from app.services.review_patch import patch_for_review
from app.services.security_envelope import redact_text
from app.services.source_identity import current_index, source_identity
from app.services.validation import normalize_command
from app.services.workspace_evidence import recover_edits, replay_for_comparison, snapshot_diff, text_snapshot


def require_earlier(current: AgentRun, earlier: AgentRun) -> None:
    if (not current.issue_id or current.issue_id != earlier.issue_id or not current.plan_id or not earlier.plan_id
            or (current.started_at, current.id) <= (earlier.started_at, earlier.id)):
        raise ValueError("Choose an earlier attempt from this task.")


def compare_files(original: dict[str, str], earlier: dict, current: dict) -> dict:
    """Diff the two end states. Reverted edits may exist only on the left."""
    left = recover_edits(original, earlier)
    right = replay_for_comparison(original, current)
    shared = {path: original[path] for path in left.keys() | right.keys() if path in original}
    result = snapshot_diff(text_snapshot(shared | left), text_snapshot(shared | right))
    if result["truncated"] or redact_text(result["diff"]) != result["diff"]:
        raise ValueError("A complete comparison cannot be displayed. Inspect the full patches separately.")
    # No review ID or reusable patch hash. This view is not a patch on the original source.
    return {"changed_files": result["changed_files"], "diff": result["diff"]}


async def _checked(db: AsyncSession, run: AgentRun, issue_id: UUID, source: dict, digest: str) -> tuple[Plan, dict]:
    plan = await db.get(Plan, run.plan_id)
    if not plan or plan.issue_id != issue_id or plan.plan_json.get("source") != source:
        raise ValueError("Both attempts must use the same current snapshot.")
    patch = await patch_for_review(db, run, plan)
    if not patch or patch.get("patch_hash") != digest or not patch.get("verified"):
        raise ValueError("One of the patches changed or is unavailable. Refresh the task.")
    return plan, patch


def check_scope(plan: Plan) -> tuple[str, list[str]]:
    return (
        plan.plan_json.get("working_directory", "."),
        [normalize_command(command) for command in plan.plan_json.get("commands_to_run", [])],
    )


async def compare_attempts(
    db: AsyncSession, current: AgentRun, earlier: AgentRun, *, patch_hash: str, earlier_hash: str,
) -> dict:
    require_earlier(current, earlier)
    issue = await db.get(Issue, current.issue_id)
    index = await current_index(db, issue.repository_id) if issue else None
    if not index or not index.metadata_json.get("snapshot_sha256"):
        raise ValueError("Attempt comparison requires a local snapshot.")
    source = source_identity(index)
    prior, left = await _checked(db, earlier, issue.id, source, earlier_hash)
    plan, right = await _checked(db, current, issue.id, source, patch_hash)
    original = await asyncio.to_thread(read_plan_snapshot, index, plan)
    delta = await asyncio.to_thread(compare_files, original, left, right)
    before = await review_evidence(db, earlier, earlier_hash, prior)
    return {
        **delta, "earlier_run_id": str(earlier.id), "run_id": str(current.id),
        "earlier_hash": earlier_hash, "patch_hash": patch_hash,
        "earlier_validation": before["validation"]["status"], "earlier_scan": before["scan"]["status"],
        "same_checks": check_scope(prior) == check_scope(plan),
    }
