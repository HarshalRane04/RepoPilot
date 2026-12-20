"""One evidence calculation for the diff viewer, local completion and live publication."""

from sqlalchemy import and_, select
from sqlalchemy.orm import aliased
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import AgentRun, AgentStep, ArtifactRecord, CheckComparison, PatchReview, Plan, SecurityFinding, ValidationResult
from app.services.auth import CurrentUser
from app.services.check_comparison import comparison_payload
from app.services.evidence_state import REVIEW_STEPS, reviewed_validation, security_scan_evidence_summary
from app.services.security_envelope import redact_text


async def review_evidence(db: AsyncSession, run: AgentRun, patch_hash: str | None, plan: Plan | None) -> dict:
    # Join the two comparison variants independently. Each validation is
    # counted exactly once even when the reviewer has requested both.
    tests = aliased(CheckComparison)
    checks = (await db.execute(
        select(ValidationResult, CheckComparison, tests)
        .outerjoin(CheckComparison, and_(
            CheckComparison.validation_id == ValidationResult.id, CheckComparison.mode == "original",
        ))
        .outerjoin(tests, and_(tests.validation_id == ValidationResult.id, tests.mode == "tests"))
        .where(ValidationResult.run_id == run.id).order_by(ValidationResult.created_at.desc())
    )).all()
    validations = [validation for validation, _, _ in checks]
    findings = (await db.scalars(
        select(SecurityFinding).where(SecurityFinding.run_id == run.id, SecurityFinding.patch_hash == patch_hash)
        .order_by(SecurityFinding.created_at.desc())
    )).all()
    steps = (await db.scalars(
        select(AgentStep).where(
            AgentStep.run_id == run.id,
            AgentStep.step_name.in_(REVIEW_STEPS),
        ).order_by(AgentStep.created_at, AgentStep.id)
    )).all()
    validation, remaining = reviewed_validation(
        validations, steps, patch_hash=patch_hash,
        planned=plan.plan_json.get("commands_to_run", []) if plan and plan.plan_json.get("source") else None,
    )
    logs = dict((await db.execute(
        select(ArtifactRecord.uri, ArtifactRecord.id).where(
            ArtifactRecord.run_id == run.id, ArtifactRecord.deleted_at.is_(None), ArtifactRecord.artifact_type == "validation.log",
        )
    )).all())
    return {
        "validation": validation,
        "pending_commands": remaining,
        "scan": security_scan_evidence_summary(steps, patch_hash=patch_hash, findings=findings),
        "checks": [{
            "id": str(v.id), "status": v.status, "command": v.command, "duration_ms": v.duration_ms,
            "current": bool(patch_hash and patch_hash == v.patch_hash), "summary": v.parsed_summary,
            "backend": v.sandbox_backend, "artifact_id": str(logs[v.log_uri]) if v.log_uri in logs else None,
            "comparison": comparison_payload(comparison, v),
            "regression": comparison_payload(regression, v),
        } for v, comparison, regression in checks],
        "findings": [{
            "id": str(f.id), "path": f.file_path, "severity": f.severity, "status": f.status,
            "tool": f.tool, "description": redact_text(f.description)[:1000],
        } for f in findings],
    }


def reviewer_key(user: CurrentUser) -> str:
    return f"github:{user.github_user_id}" if user.github_user_id else f"local:{user.username}"[:255]


async def review_progress(db: AsyncSession, run: AgentRun, user: CurrentUser, patch_hash: str) -> PatchReview:
    reviewer = reviewer_key(user)
    existing = await db.scalar(select(PatchReview).where(
        PatchReview.run_id == run.id, PatchReview.reviewer == reviewer, PatchReview.patch_hash == patch_hash,
    ))
    return existing or PatchReview(run_id=run.id, reviewer=reviewer, patch_hash=patch_hash, viewed_files=[], notes={})


def require_complete_review(patch: dict | None, patch_hash: str, progress: PatchReview, proof: dict) -> None:
    if (
        not patch or not patch.get("verified") or patch.get("origin") != "captured"
        or patch.get("patch_hash") != patch_hash or progress.patch_hash != patch_hash
    ):
        raise ValueError("Reload the captured patch. The reviewed version is unavailable or changed.")
    paths = {change["path"] for change in patch["changed_files"]}
    if not paths or paths != set(progress.viewed_files):
        raise ValueError("Inspect and mark every file in this patch as viewed first.")
    validation, scan = proof["validation"], proof["scan"]
    if (
        validation["patch_hash"] != patch_hash or validation["status"] != "passed"
        or not validation["total"] or validation["passed"] != validation["total"] or proof["pending_commands"]
        or scan["patch_hash"] != patch_hash or not scan["completed"] or scan["status"] != "passed"
        or scan["finding_count"] != len(proof["findings"])
        or any(f["severity"] in {"high", "critical"} and f["status"] == "open" for f in proof["findings"])
    ):
        raise ValueError("Every planned check and the security scan must pass on the current patch.")
