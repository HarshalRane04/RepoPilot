"""Load an exact proposed or captured patch and check it against its durable artifact."""

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import AgentRun, AgentStep, ArtifactRecord, Plan
from app.services.artifacts import ArtifactStore, ArtifactUnavailable
from app.services.change_review import load_change
from app.services.security_envelope import redact_text
from app.services.workspace_evidence import MAX_DIFF_BYTES


async def patch_for_review(
    db: AsyncSession, run: AgentRun, plan: Plan | None, *, show_scripts: bool = False,
) -> dict | None:
    captured = await db.scalar(
        select(AgentStep.output_json).where(
            AgentStep.run_id == run.id, AgentStep.step_name == "IMPLEMENT_PATCH",
            AgentStep.output_json["patch_hash"].as_string().is_not(None),
        ).order_by(AgentStep.created_at.desc(), AgentStep.id.desc()).limit(1)
    )
    if not captured:
        if not plan or not plan.plan_json.get("proposal"):
            return None
        _, preview = await load_change(db, plan, show_scripts=show_scripts)
        return {**preview, "origin": "proposed", "verified": True, "artifact_id": None, "warning": None}

    patch_hash = captured["patch_hash"]
    ref = captured.get("diff_artifact") or {}
    payload = {
        "origin": "captured", "verified": False, "artifact_id": None, "patch_hash": patch_hash,
        "changed_files": captured.get("changed_files", []), "diff": "", "warning": None,
    }
    try:
        record = await db.get(ArtifactRecord, UUID(ref["id"]))
        if (
            not record or record.run_id != run.id or record.artifact_type != "patch.diff"
            or record.deleted_at is not None or record.sha256 != ref.get("sha256")
            or record.byte_size > MAX_DIFF_BYTES
        ):
            raise ValueError
        diff = ArtifactStore().resolve_record(record).read_bytes().decode()
        if not diff or diff != captured.get("diff") or redact_text(diff) != diff:
            raise ValueError
        metadata = record.metadata_json
        if not metadata.get("complete"):
            payload.update(diff=diff, warning="This older patch has no completeness record. Generate a new patch for export.")
        elif (
            metadata.get("patch_hash") == patch_hash
            and metadata.get("changed_files") == [entry["path"] for entry in payload["changed_files"]]
            and (not plan or not plan.plan_json.get("proposal") or plan.plan_json["proposal"]["patch_hash"] == patch_hash)
        ):
            payload.update(verified=True, artifact_id=str(record.id), diff=diff)
        else:
            raise ValueError
    except (KeyError, AttributeError, TypeError, ValueError, OSError, ArtifactUnavailable):
        payload["warning"] = "The original patch is unavailable or failed verification. Create a fresh run for export."
    return payload
