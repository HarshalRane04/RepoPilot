"""Reproduce a problem on the pinned original without authorizing edits."""

import asyncio
from typing import get_args
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.db.models import AgentRun, Issue, Plan, SourceCheck
from app.services.audit import record_audit
from app.services.check_comparison import Inputs, job_payload, queue_original
from app.services.local_projects import local_project_blocker, read_plan_snapshot
from app.services.plan_contract import ReviewCommand
from app.services.planning import implementation_plan_from_db
from app.services.policy import PolicyEngine
from app.services.queue_health import dispatch_blocker, worker_status
from app.services.runtime_secrets import effective_settings
from app.services.security_envelope import stable_json_hash
from app.services.source_identity import current_index, source_identity
from app.services.validation import normalize_command, project_directory


class OriginalCheckBlocked(ValueError):
    """A known check precondition with guidance written for the workspace user."""

    def __init__(self, guidance: str):
        self.guidance = guidance
        super().__init__(guidance)


def check_key(plan: Plan, snapshot: str, directory: str, command: str) -> str:
    # The patch and plan version may change, but no input to this check can.
    return stable_json_hash({
        "issue": str(plan.issue_id), "source": plan.plan_json["source"],
        "snapshot": snapshot, "directory": directory, "command": command,
    })


def selected_command(plan: Plan) -> str:
    data = plan.plan_json
    if plan.approval_status != "waiting" or not data.get("execution_blocker") or data.get("proposal"):
        raise OriginalCheckBlocked("Choose a waiting plan that needs edits.")
    commands = data.get("commands_to_run") or []
    if len(commands) != 1 or commands[0] not in get_args(ReviewCommand):
        raise OriginalCheckBlocked("Choose one supported test, lint or type check in the plan.")
    decision = PolicyEngine().evaluate_plan(implementation_plan_from_db(plan))
    if data.get("policy_decision", {}).get("decision") != "allow" or decision.decision.value != "allow":
        raise OriginalCheckBlocked("This plan needs policy review.")
    return normalize_command(commands[0])


async def _original(db: AsyncSession, plan: Plan, run: AgentRun, *, verify: bool) -> tuple[Inputs, str]:
    if reason := local_project_blocker(effective_settings(settings)):
        raise OriginalCheckBlocked(reason)
    if not run or run.plan_id != plan.id or run.issue_id != plan.issue_id or run.state != "WAIT_FOR_APPROVAL":
        raise OriginalCheckBlocked("Refresh this task to check the current plan.")
    command = selected_command(plan)
    issue = await db.get(Issue, plan.issue_id)
    index = await current_index(db, issue.repository_id) if issue else None
    snapshot = index and index.metadata_json.get("snapshot_sha256")
    if not snapshot or plan.plan_json.get("source") != source_identity(index):
        raise OriginalCheckBlocked("The original snapshot changed. Refresh the plan.")
    directory = plan.plan_json.get("working_directory")
    files = {}
    if verify or not directory:
        files = await asyncio.to_thread(read_plan_snapshot, index, plan)
        paths = plan.plan_json.get("files_to_modify", []) + plan.plan_json.get("tests_to_add", [])
        actual = project_directory(paths, files.__contains__)
        if directory and directory != actual:
            raise OriginalCheckBlocked("The check directory changed. Refresh the plan.")
        directory = actual
    return Inputs(files, snapshot, directory, command, None, run.id), check_key(plan, snapshot, directory, command)


async def verified_source(db: AsyncSession, record: SourceCheck) -> Inputs:
    # Only the API receives local authentication headers. The worker checks
    # the identity persisted by that authenticated request.
    if settings.dev_auth_username != record.actor or settings.dev_auth_role != "owner":
        raise OriginalCheckBlocked("The local owner changed.")
    run = await db.get(AgentRun, record.run_id)
    plan = await db.get(Plan, run.plan_id) if run and run.plan_id else None
    if not plan:
        raise OriginalCheckBlocked("The original plan is missing.")
    inputs, key = await _original(db, plan, run, verify=True)
    if key != record.scope_hash:
        raise OriginalCheckBlocked("Check inputs no longer match the requested command.")
    return inputs


def source_result(record: SourceCheck) -> dict:
    return {
        **job_payload(record), "scope_hash": record.scope_hash, "source_run_id": str(record.run_id), "test_paths": [],
    }


async def recorded_original(db: AsyncSession, plan: Plan, *, run_id: UUID, actor: str) -> dict:
    """Recover only the original check that actually ran on this earlier attempt."""
    data = plan.plan_json
    if plan.approval_status not in {"revised", "rejected"} or not data.get("execution_blocker") or data.get("proposal"):
        return {"available": False}
    commands = data.get("commands_to_run") or []
    directory = data.get("working_directory")
    if len(commands) != 1 or commands[0] not in get_args(ReviewCommand) or not directory:
        return {"available": False}
    run = await db.get(AgentRun, run_id)
    if (
        not run or run.id != run_id or run.issue_id != plan.issue_id or run.plan_id != plan.id
        or run.state not in {"CANCELLED", "REJECTED"}
    ):
        return {"available": False}
    issue = await db.get(Issue, plan.issue_id)
    index = await current_index(db, issue.repository_id) if issue else None
    snapshot = index and index.metadata_json.get("snapshot_sha256")
    if not snapshot or data.get("source") != source_identity(index):
        return {"available": False}
    command = normalize_command(commands[0])
    key = check_key(plan, snapshot, directory, command)
    row = await db.get(SourceCheck, key)
    # A later plan can reuse the same command and scope. Never attribute that
    # plan's comparison, or a replacement job, to this attempt.
    if (
        not row or row.scope_hash != key or row.run_id != run.id or row.actor != actor
        or row.snapshot_hash != snapshot or row.status not in {"blocked", "passed", "failed"}
    ):
        return {"available": False}
    return {
        "available": True, "scope_hash": key, "command": command, "working_directory": directory,
        "snapshot_hash": snapshot, "result": source_result(row),
    }


async def original_check(
    db: AsyncSession, plan: Plan, *, actor: str, confirm: str | None = None,
) -> tuple[dict, UUID | None]:
    if confirm:
        await db.refresh(plan, with_for_update=True)
    run = await db.scalar(select(AgentRun).where(AgentRun.plan_id == plan.id)
                          .order_by(AgentRun.started_at.desc(), AgentRun.id.desc()).limit(1))
    inputs, key = await _original(db, plan, run, verify=bool(confirm))
    if confirm and confirm != key:
        raise OriginalCheckBlocked("The command or original files changed. Check the current plan before trying again.")
    row = await db.get(SourceCheck, key, with_for_update=bool(confirm))
    response = {
        "available": True, "scope_hash": key, "command": inputs.command, "working_directory": inputs.directory,
        "snapshot_hash": inputs.snapshot_hash, "result": source_result(row) if row else None,
    }
    if not confirm or (row and response["result"]["status"] not in {"blocked", "interrupted"}):
        return response, None
    if reason := dispatch_blocker(await worker_status()):
        raise OriginalCheckBlocked(reason)
    if not row:
        row = SourceCheck(scope_hash=key)
        db.add(row)
    row.run_id = run.id
    queue_original(row, inputs, actor)
    await record_audit(
        db, actor_type="user", actor_id=actor, action="validation.source_requested",
        entity_type="agent_run", entity_id=str(run.id),
        metadata={"scope": key, "job_id": str(row.job_id), "plan_id": str(plan.id), "command": inputs.command},
    )
    await db.commit()
    return {**response, "result": source_result(row)}, row.job_id


async def attach_prior_result(db: AsyncSession, plan: Plan, checks: list[dict]) -> None:
    """Annotate a review. Never feed source checks into patch readiness."""
    commands = plan.plan_json.get("commands_to_run", [])
    if len(commands) != 1 or commands[0] not in get_args(ReviewCommand):
        return
    command = normalize_command(commands[0])
    match = next((c for c in checks if c["current"] and not c["comparison"] and c["command"] == command
                  and c["backend"] == "remote" and c["status"] in {"failed", "passed"}), None)
    directory = plan.plan_json.get("working_directory")
    if not match or not directory:
        return
    issue = await db.get(Issue, plan.issue_id)
    index = await current_index(db, issue.repository_id) if issue else None
    snapshot = index and index.metadata_json.get("snapshot_sha256")
    if not snapshot or plan.plan_json.get("source") != source_identity(index):
        return
    row = await db.get(SourceCheck, check_key(plan, snapshot, directory, command))
    if row and row.status in {"passed", "failed"} and row.snapshot_hash == snapshot and row.artifact_id:
        match["comparison"] = {**source_result(row), "working_directory": directory}
