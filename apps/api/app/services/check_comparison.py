"""Run the exact recorded check on its original trusted local snapshot, on request."""

import asyncio
import json
import re
import shutil
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path, PurePosixPath
from uuid import UUID, uuid4

from repopilot_contracts import SandboxCommandRequest, SandboxCommandResult
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.db.models import AgentRun, ArtifactRecord, CheckComparison, Issue, OriginalJob, Plan, SourceCheck, ValidationResult, utc_now
from app.services.artifacts import ArtifactStore, ArtifactUnavailable
from app.services.audit import record_audit
from app.services.local_projects import SourceFile, local_project_blocker, read_snapshot, validate_files
from app.services.planning import approved_plan_hash_matches
from app.services.queue_health import dispatch_blocker, worker_status
from app.services.review_patch import patch_for_review
from app.services.runtime_secrets import effective_settings
from app.services.sandbox import WORKSPACE_ROOT, SandboxRunner
from app.services.security_envelope import redact_text, stable_json_hash
from app.services.source_identity import current_index, source_identity
from app.services.validation import command_for_working_directory, normalize_command
from app.services.workspace_evidence import recover_edits

# A job may spend up to two minutes waiting for capacity plus two executing.
# Only an explicit retry can replace a stale claim. Late messages check job_id.
_TIMEOUT_SECONDS = 120
_STALE_AFTER = timedelta(minutes=8)


@dataclass(frozen=True)
class Inputs:
    files: dict[str, str]
    snapshot_hash: str
    directory: str
    command: str
    patch_hash: str | None
    run_id: UUID


def changed_test_paths(patch: dict | None, command: str | None = None) -> list[str]:
    """Offer only recognizable test modules in a mixed code and test change."""
    if not patch or not patch.get("verified") or patch.get("origin") != "captured":
        return []
    files = patch.get("changed_files") or []
    if not 2 <= len(files) <= 5 or any(f.get("change_type") not in {"create", "modify"} for f in files):
        return []
    paths = [
        f["path"] for f in files
        if re.fullmatch(r"(?:test_.*|.*_test)\.py|.*\.(?:test|spec)\.[cm]?[jt]sx?", PurePosixPath(f["path"]).name)
    ]
    if len(paths) == len(files):
        return []
    # A file for a different test suite can make an unrelated green run look
    # like regression evidence. Only offer whole-project test commands here.
    if command is None:
        return sorted(paths)
    if command == "python -m pytest":
        return sorted(path for path in paths if path.endswith(".py"))
    if command == "npm test":
        return sorted(path for path in paths if not path.endswith(".py"))
    return []


def original_with_tests(
    files: dict[str, str], patch: dict | None, paths: list[str], digest: str, command: str,
) -> dict[str, str]:
    if not paths or not patch or changed_test_paths(patch, command) != paths or patch.get("patch_hash") != digest:
        raise ValueError("The selected test files do not match the captured patch.")
    # Reconstruct bytes only from verified evidence, never from a browser body
    # or a mutable worker checkout. Keep production files at the original version.
    edits = recover_edits(files, patch)
    updated = files | {path: edits[path] for path in paths}
    return validate_files([SourceFile(path=name, content=text) for name, text in updated.items()])


def comparison_state(record: OriginalJob) -> str:
    if record.status in {"queued", "running"} and utc_now() - (record.started_at or record.created_at) > _STALE_AFTER:
        return "interrupted"
    return record.status


def comparison_payload(record: CheckComparison | None, check: ValidationResult) -> dict | None:
    if not record or record.evidence_hash != check.evidence_hash:
        return None
    return {**job_payload(record), "test_paths": record.test_paths}


def job_payload(record: OriginalJob) -> dict:
    state = comparison_state(record)
    return {
        "status": state, "job_id": str(record.job_id), "snapshot_hash": record.snapshot_hash,
        "artifact_id": str(record.artifact_id) if record.artifact_id else None,
        "duration_ms": record.duration_ms, "completed_at": record.completed_at,
        "reason": "Worker did not report a result. Retry the comparison." if state == "interrupted" else record.reason,
    }


def _log_directory(record: ArtifactRecord, check: ValidationResult) -> str:
    try:
        value = json.loads(ArtifactStore().resolve_record(record).read_bytes())
        evidence = {k: value[k] for k in (
            "command", "status", "summary", "stdout", "stderr", "working_directory", "patch_hash", "sandbox_backend",
        )}
    except (ValueError, KeyError, TypeError, OSError, ArtifactUnavailable) as exc:
        raise ValueError("The check log is missing or could not be verified.") from exc
    if (
        stable_json_hash(evidence) != check.evidence_hash or evidence["command"] != check.command
        or evidence["patch_hash"] != check.patch_hash or evidence["status"] != check.status
        or evidence["sandbox_backend"] != "remote" or not isinstance(evidence["working_directory"], str)
    ):
        raise ValueError("The recorded command or source could not be verified.")
    directory = evidence["working_directory"]
    path = PurePosixPath(directory)
    if path.is_absolute() or ".." in path.parts or path.as_posix() != directory or "\\" in directory:
        raise ValueError("The check directory must be inside the original snapshot.")
    return directory


async def _inputs(db: AsyncSession, check: ValidationResult, test_paths: list[str] | None = None) -> Inputs:
    if reason := local_project_blocker(effective_settings(settings)):
        raise ValueError(reason)
    run = await db.get(AgentRun, check.run_id)
    plan = await db.get(Plan, run.plan_id) if run and run.plan_id else None
    if not plan or plan.approval_status != "approved" or not approved_plan_hash_matches(plan):
        raise ValueError("Only checks from a current approved plan can run on the original.")
    issue = await db.get(Issue, plan.issue_id)
    index = await current_index(db, issue.repository_id) if issue else None
    if (
        not index or not index.metadata_json.get("snapshot_sha256") or plan.plan_json.get("source") != source_identity(index)
        or run.issue_id != issue.id
    ):
        raise ValueError("Comparison requires the same trusted local snapshot used by this plan.")
    if (
        not check.patch_hash or not check.evidence_hash or check.status not in {"failed", "passed"}
        or check.sandbox_backend != "remote"
    ):
        raise ValueError("Choose a completed approved check on this patch.")
    record = await db.scalar(select(ArtifactRecord).where(
        ArtifactRecord.run_id == run.id, ArtifactRecord.uri == check.log_uri,
        ArtifactRecord.artifact_type == "validation.log", ArtifactRecord.deleted_at.is_(None),
    ))
    if record is None:
        raise ValueError("This check no longer has a validation log.")
    directory = await asyncio.to_thread(_log_directory, record, check)
    if plan.plan_json.get("working_directory", directory) != directory:
        raise ValueError("The recorded directory differs from the approved plan.")
    authorized = {
        command_for_working_directory(normalize_command(cmd), working_directory=directory)
        for cmd in plan.plan_json.get("commands_to_run", [])
    }
    if check.command not in authorized:
        raise ValueError("The recorded command was not approved for this directory.")
    files = await asyncio.to_thread(read_snapshot, index)
    snapshot_hash = index.metadata_json["snapshot_sha256"]
    if test_paths:
        patch = await patch_for_review(db, run, plan)
        files = await asyncio.to_thread(original_with_tests, files, patch, test_paths, check.patch_hash, check.command)
        snapshot_hash = stable_json_hash(files)
    if directory != "." and not any(name.startswith(f"{directory}/") for name in files):
        raise ValueError("The check directory is missing from the original snapshot.")
    return Inputs(files, snapshot_hash, directory, check.command, check.patch_hash, run.id)


async def request_comparison(
    db: AsyncSession, *, validation_id: UUID, run_id: UUID, actor: str, patch_hash: str,
    test_paths: list[str] | None = None, patch: dict | None = None,
) -> tuple[dict, UUID | None]:
    # The parent exists before a first request. Lock it to serialize concurrent clicks.
    check = await db.get(ValidationResult, validation_id, with_for_update=True)
    if not check or check.run_id != run_id or check.patch_hash != patch_hash:
        raise ValueError("This check does not belong to the selected patch.")
    if test_paths and (not patch or patch.get("patch_hash") != patch_hash
                       or test_paths != changed_test_paths(patch, check.command)):
        raise ValueError("Select only the changed test files for this command.")
    mode = "tests" if test_paths else "original"
    current = await db.get(CheckComparison, (validation_id, mode), with_for_update=True)
    existing = comparison_payload(current, check)
    # Jobs recorded before per-suite selection may include other languages.
    # Never reuse them. A new claim invalidates late results from the old job.
    if existing and existing["test_paths"] != (test_paths or []):
        existing = None
    if existing and existing["status"] not in {"blocked", "interrupted"}:
        return existing, None
    if reason := dispatch_blocker(await worker_status()):
        raise ValueError(reason)
    inputs = await _inputs(db, check, test_paths)
    if current is None:
        current = CheckComparison(validation_id=validation_id, mode=mode)
        db.add(current)
    current.test_paths = test_paths or []
    current.evidence_hash = check.evidence_hash
    queue_original(current, inputs, actor)
    await record_audit(
        db, actor_type="user", actor_id=actor, action="validation.compare_requested",
        entity_type="validation_result", entity_id=str(check.id),
        metadata={"run_id": str(run_id), "job_id": str(current.job_id), "patch_hash": patch_hash, "mode": mode},
    )
    await db.commit()
    return comparison_payload(current, check), current.job_id


def queue_original(current: OriginalJob, inputs: Inputs, actor: str) -> None:
    current.job_id = uuid4()
    current.status = "queued"
    current.actor = actor
    current.snapshot_hash = inputs.snapshot_hash
    current.created_at = utc_now()
    current.started_at = current.completed_at = current.artifact_id = current.duration_ms = current.reason = None


def _copy_original(workspace: Path, files: dict[str, str]) -> None:
    # read_snapshot verifies the manifest and returns only allowed relative paths.
    for name, content in files.items():
        path = workspace / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content.encode("utf-8"))


async def _execute(job_id: UUID, inputs: Inputs) -> SandboxCommandResult:
    workspace = WORKSPACE_ROOT / str(job_id)
    workspace.mkdir(mode=0o700)
    try:
        await asyncio.to_thread(_copy_original, workspace, inputs.files)
        return await SandboxRunner().run_command_async(SandboxCommandRequest(
            workspace_path=str(workspace), working_directory=inputs.directory, command=inputs.command,
            timeout_seconds=_TIMEOUT_SECONDS,
        ), run_id=job_id)
    finally:
        await asyncio.to_thread(shutil.rmtree, workspace, ignore_errors=True)


async def block_comparison(
    db: AsyncSession, job_id: UUID, reason: str, *, queued_only: bool = False, model: type[OriginalJob] = CheckComparison,
) -> None:
    row = await db.scalar(select(model).where(model.job_id == job_id).with_for_update()
                          .execution_options(populate_existing=True))
    if row and (row.status == "queued" or (row.status == "running" and not queued_only)):
        row.status = "blocked"
        row.reason = reason
        row.completed_at = utc_now()
        await db.commit()


async def compare_original(db: AsyncSession, job_id: UUID, *, before_edits: bool = False) -> str:
    model = SourceCheck if before_edits else CheckComparison
    record = await db.scalar(select(model).where(model.job_id == job_id).with_for_update())
    if not record or comparison_state(record) != "queued":
        return "skipped"
    record.status = "running"
    record.started_at = utc_now()
    await db.commit()
    try:
        if before_edits:
            from app.services.original_check import verified_source

            inputs = await verified_source(db, record)
            mode, entity_type, entity_id = "before_edits", "agent_run", str(inputs.run_id)
            details = {"scope_hash": record.scope_hash}
        else:
            check = await db.get(ValidationResult, record.validation_id)
            if not check or record.evidence_hash != check.evidence_hash:
                raise ValueError("The original validation record changed.")
            if record.mode != ("tests" if record.test_paths else "original"):
                raise ValueError("The comparison input no longer matches this request.")
            inputs = await _inputs(db, check, record.test_paths)
            mode, entity_type, entity_id = record.mode, "validation_result", str(check.id)
            details = {"validation_id": entity_id, "test_paths": record.test_paths, "compared_patch_hash": inputs.patch_hash}
        if inputs.snapshot_hash != record.snapshot_hash:
            raise ValueError("The original snapshot changed.")
        # Do not retain a connection or a transaction across the sandbox call.
        await db.commit()
        result = await _execute(job_id, inputs)
        if result.command != inputs.command:
            raise ValueError("The runner returned a different command.")
        record = await db.scalar(select(model).where(model.job_id == job_id).with_for_update()
                                 .execution_options(populate_existing=True))
        if not record or record.status != "running":
            return "superseded"
        record.status = result.status.value
        record.reason = redact_text(result.blocked_reason)[:500] if result.blocked_reason else None
        record.duration_ms = result.duration_ms
        record.completed_at = utc_now()
        artifact = ArtifactStore().write_json(db, run_id=inputs.run_id, artifact_type="baseline.log", payload={
            **details, "job_id": str(job_id), "snapshot_hash": inputs.snapshot_hash, "working_directory": inputs.directory,
            "command": inputs.command, "status": result.status.value, "exit_code": result.exit_code,
            "duration_ms": result.duration_ms, "stdout": redact_text(result.stdout), "stderr": redact_text(result.stderr),
        })
        await db.flush()
        record.artifact_id = artifact.id
        await record_audit(
            db, actor_type="worker", action="validation.compared", entity_type=entity_type, entity_id=entity_id,
            metadata={"run_id": str(inputs.run_id), "job_id": str(job_id), "status": record.status, "mode": mode},
        )
        await db.commit()
        return record.status
    except Exception:
        await db.rollback()
        await block_comparison(db, job_id, "Check the original snapshot and sandbox, then retry.", model=model)
        raise
