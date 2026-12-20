"""Bind a repair to one failed attempt, verified patch and user-previewed check."""

import asyncio
import json
from dataclasses import dataclass
from uuid import UUID

from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import AgentRun, ArtifactRecord, Plan, RepositoryIndex, ValidationResult
from app.services.artifacts import ArtifactStore, ArtifactUnavailable
from app.services.handoff_failure import failure_lines
from app.services.line_edits import LineEdit, edited_files
from app.services.local_projects import read_plan_snapshot, validate_files
from app.services.plan_contract import SourceFile
from app.services.planning import approved_plan_hash_matches
from app.services.review_patch import patch_for_review
from app.services.security_envelope import stable_json_hash
from app.services.source_identity import require_editable_paths
from app.services.validation import authorized_invocations
from app.services.workspace_evidence import recover_edits


class RepairSelection(BaseModel, extra="forbid"):
    run: UUID
    digest: str = Field(pattern="^[a-f0-9]{64}$")


@dataclass(frozen=True)
class Repair:
    preview: dict
    original: dict[str, str]
    prior: dict[str, str]

    def revised(self, edits: list[LineEdit]) -> tuple[list[SourceFile], list[str]]:
        # Coordinates belong to the captured patch, including its added files.
        # The next proposal is always the full cumulative diff against the base.
        current = self.original | self.prior
        revised = self.prior | {f.path: f.content for f in edited_files(current, edits)}
        if revised == self.prior:
            raise ValueError("The correction must change the failed patch.")
        files = [SourceFile(path=p, content=c) for p, c in sorted(revised.items()) if self.original.get(p) != c]
        if not 1 <= len(files) <= 5:
            raise ValueError("A repair must leave one to five changes against the original snapshot.")
        return files, sorted(revised.keys() - self.original.keys())


def check_excerpt(plan: Plan, item: ValidationResult, log: ArtifactRecord) -> dict:
    try:
        if (log.deleted_at or log.artifact_type != "validation.log" or log.run_id != item.run_id
                or log.uri != item.log_uri or log.byte_size > 200_000):
            raise ValueError
        data = json.loads(ArtifactStore().resolve_record(log).read_bytes())
        evidence = {key: data[key] for key in (
            "command", "status", "summary", "stdout", "stderr", "working_directory", "patch_hash", "sandbox_backend",
        )}
        directory = plan.plan_json.get("working_directory", ".")
        if (not isinstance(data["stdout"], str) or not isinstance(data["stderr"], str)
                or item.status != "failed" or item.status != data["status"] or item.command != data["command"]
                or data["working_directory"] != directory
                or data["command"] not in authorized_invocations(plan.plan_json["commands_to_run"], directory)
                or item.sandbox_backend != "remote" or data["sandbox_backend"] != item.sandbox_backend
                or not item.patch_hash or item.patch_hash != data["patch_hash"]
                or stable_json_hash(evidence) != item.evidence_hash or data["evidence_hash"] != item.evidence_hash):
            raise ValueError
    except (KeyError, TypeError, OSError, ValueError, ArtifactUnavailable) as exc:
        raise ValueError("The failed check could not be verified. Open Checks to inspect the saved result.") from exc
    lines = failure_lines(data["stdout"] + "\n" + data["stderr"])
    if not lines:
        raise ValueError("No shareable failure lines were found. Use Fix this patch to edit the change directly.")
    payload = {
        "task": str(plan.issue_id), "plan": str(plan.id), "run": str(item.run_id), "patch_hash": item.patch_hash,
        "command": item.command, "working_directory": data["working_directory"], "lines": lines,
    }
    return {**payload, "digest": stable_json_hash({"check": str(item.id), "evidence": item.evidence_hash, "payload": payload})}


async def failed_patch(
    db: AsyncSession, plan: Plan, index: RepositoryIndex, run_id: UUID, digest: str | None = None,
) -> Repair:
    run = await db.scalar(select(AgentRun).where(AgentRun.issue_id == plan.issue_id)
                          .order_by(AgentRun.started_at.desc(), AgentRun.id.desc()).limit(1))
    if (not run or run.id != run_id or run.plan_id != plan.id or run.state != "FAILED"
            or plan.approval_status != "approved" or not approved_plan_hash_matches(plan)):
        raise ValueError("Choose the latest failed attempt with an approved plan.")
    patch = await patch_for_review(db, run, plan)
    if not patch or not patch.get("verified") or patch["origin"] != "captured":
        raise ValueError("The tested patch is unavailable or no longer matches this attempt.")
    row = (await db.execute(
        select(ValidationResult, ArtifactRecord)
        .join(ArtifactRecord, (ArtifactRecord.run_id == ValidationResult.run_id) & (ArtifactRecord.uri == ValidationResult.log_uri))
        .where(ValidationResult.run_id == run_id, ValidationResult.patch_hash == patch["patch_hash"],
               ValidationResult.status == "failed", ValidationResult.sandbox_backend == "remote")
        .order_by(ValidationResult.created_at.desc(), ValidationResult.id.desc()).limit(1)
    )).first()
    if not row:
        raise ValueError("This patch has no recorded failed sandbox check.")
    preview = await asyncio.to_thread(check_excerpt, plan, *row)
    if digest is not None and digest != preview["digest"]:
        raise ValueError("The failed check changed. Choose the lines to share again.")
    original = await asyncio.to_thread(read_plan_snapshot, index, plan)
    prior = await asyncio.to_thread(recover_edits, original, patch)
    scope = set(plan.plan_json.get("files_to_modify", []) + plan.plan_json.get("tests_to_add", []))
    if prior.keys() - scope:
        raise ValueError("The patch includes files outside the plan.")
    require_editable_paths(index, list(scope))
    await asyncio.to_thread(validate_files, [SourceFile(path=k, content=v) for k, v in (original | prior).items()])
    return Repair(preview, original, prior)
