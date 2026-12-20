from __future__ import annotations

from datetime import datetime
from uuid import UUID

from repopilot_contracts import ImplementationRunRequest, ValidationStatus
from sqlalchemy import and_, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.exc import StaleDataError

from app.core.config import settings
from app.db.models import AgentRun, AgentStep, Issue, Plan, RepositoryIndex
from app.services.artifacts import maybe_externalize_json
from app.services.audit import record_audit
from app.services.draft_pr import DraftPullRequestService
from app.services.implementation_agent import ImplementationAgent
from app.services.model_gateway import RunStopped
from app.services.planning import approved_plan_hash_matches
from app.services.runtime_secrets import effective_settings
from app.services.security_scanner import SecurityScanner
from app.services.security_envelope import redact_text
from app.services.state_machine import TERMINAL_STATES, next_states, transition_run


class RunOrchestrationError(RuntimeError):
    pass


class RunOrchestrator:
    """Execute an approved run until a human or external CI boundary is reached."""

    async def execute(self, db: AsyncSession, *, run_id: UUID, actor_id: str | None = None) -> dict[str, object]:
        try:
            return await self._execute(db, run_id=run_id, actor_id=actor_id)
        except (RunStopped, StaleDataError):
            # The UI may stop an in-flight operation. Only treat an optimistic
            # concurrency conflict as cancellation if the database confirms it.
            await db.rollback()
            run = await db.get(AgentRun, run_id)
            if run is None or run.state != "CANCELLED":
                raise
            return {"run_id": str(run_id), "status": "cancelled", "boundary": run.state}

    async def _execute(self, db: AsyncSession, *, run_id: UUID, actor_id: str | None = None) -> dict[str, object]:
        run = await db.scalar(select(AgentRun).where(AgentRun.id == run_id).with_for_update())
        if run is None:
            raise RunOrchestrationError(f"Agent run not found: {run_id}")
        active_step = await db.scalar(
            select(AgentStep)
            .where(
                AgentStep.run_id == run.id,
                AgentStep.step_name == "ORCHESTRATE_RUN",
            )
            .order_by(AgentStep.created_at.desc())
            .limit(1)
        )
        if run.state in TERMINAL_STATES or (active_step and active_step.status in {"succeeded", "blocked", "failed"}):
            return {"run_id": str(run.id), "status": "already_finished", "boundary": run.state}
        if active_step is not None and active_step.status == "running":
            return {"run_id": str(run.id), "status": "already_running", "boundary": run.state}
        if run.state not in {"WAIT_FOR_APPROVAL", "CREATE_BRANCH"}:
            raise RunOrchestrationError(
                f"Run orchestration can start only from WAIT_FOR_APPROVAL or CREATE_BRANCH; current state is {run.state}."
            )
        plan = await db.get(Plan, run.plan_id) if run.plan_id else None
        if plan is None or plan.approval_status != "approved" or not approved_plan_hash_matches(plan):
            raise RunOrchestrationError("Run requires a current approved plan before execution.")
        source_path = await self._source_path(db, run=run)

        db.add(
            AgentStep(
                run_id=run.id,
                step_name="ORCHESTRATE_RUN",
                output_json={"phase": "started", "target_boundary": "REVIEW"},
                status="running",
            )
        )
        await record_audit(
            db,
            actor_type="user" if actor_id else "system",
            actor_id=actor_id,
            action="run.orchestration_started",
            entity_type="agent_run",
            entity_id=str(run.id),
            metadata={"target_boundary": "REVIEW"},
        )
        await db.commit()

        implementation = await ImplementationAgent().execute(
            db,
            run_id=run.id,
            request=ImplementationRunRequest(workspace_path=source_path),
        )
        await db.get(AgentRun, run_id, populate_existing=True)
        if run.state == "CANCELLED":
            return {"run_id": str(run_id), "status": "cancelled", "boundary": run.state}
        if implementation.status != ValidationStatus.PASSED:
            failed_check = implementation.validation is not None
            return await self._finish(
                db,
                run=run,
                status=implementation.status.value,
                boundary=run.state,
                failure_stage="checks" if failed_check else "edits",
                reason=implementation.blocked_reason or (
                    f"Check failed. Inspect {implementation.validation.command} in Checks." if failed_check else None
                ),
                detail={"implementation": implementation.model_dump(mode="json")},
            )

        security = await SecurityScanner().scan_run(db, run_id=run.id)
        if security.status != ValidationStatus.PASSED:
            return await self._finish(
                db,
                run=run,
                status=security.status.value,
                boundary=run.state,
                failure_stage="checks",
                reason=security.summary or "The security check did not pass. Inspect the findings.",
                detail={"security": security.model_dump(mode="json")},
            )

        await db.get(AgentRun, run_id, populate_existing=True, with_for_update=True)
        if run.state == "CANCELLED":
            return {"run_id": str(run_id), "status": "cancelled", "boundary": run.state}
        if effective_settings(settings).github_writes_enabled:
            await transition_run(
                db, run=run, next_state="PUBLISH_REVIEW", actor_type="agent",
                reason="Review the checked patch and explicitly publish a GitHub draft when ready.",
            )
            return await self._finish(
                db, run=run, status="succeeded", boundary=run.state,
                detail={"patch_hash": implementation.patch.patch_hash if implementation.patch else None},
            )
        pull_request = await DraftPullRequestService().open_draft_pr(db, run_id=run.id, allow_github_write=False)
        return await self._finish(
            db,
            run=run,
            status="succeeded",
            boundary=run.state,
            detail={
                "patch_hash": implementation.patch.patch_hash if implementation.patch else None,
                "pull_request": pull_request.model_dump(mode="json"),
            },
        )

    async def create_retry_run(self, db: AsyncSession, *, run_id: UUID, actor_id: str) -> AgentRun:
        run = await db.scalar(select(AgentRun).where(AgentRun.id == run_id).with_for_update())
        if run is None:
            raise RunOrchestrationError(f"Agent run not found: {run_id}")
        latest_orchestration = await db.scalar(
            select(AgentStep)
            .where(AgentStep.run_id == run.id, AgentStep.step_name == "ORCHESTRATE_RUN")
            .order_by(AgentStep.created_at.desc())
            .limit(1)
        )
        if latest_orchestration is None or latest_orchestration.status not in {"blocked", "failed"}:
            raise RunOrchestrationError("Only a blocked or failed orchestration attempt can be retried.")
        plan = await db.get(Plan, run.plan_id) if run.plan_id else None
        if plan is None or plan.approval_status != "approved" or not approved_plan_hash_matches(plan):
            raise RunOrchestrationError("Retry requires the same current approved plan.")
        recoverable_states = {
            "CREATE_BRANCH",
            "IMPLEMENT_PATCH",
            "GENERATE_TESTS",
            "RUN_LOCAL_VALIDATION",
            "RUN_SECURITY_CHECKS",
            "OPEN_DRAFT_PR",
            "FAILED",
        }
        if run.state not in recoverable_states:
            raise RunOrchestrationError(f"Run cannot be retried from state {run.state}.")
        if run.state not in TERMINAL_STATES:
            await transition_run(
                db,
                run=run,
                next_state="FAILED",
                actor_type="user",
                actor_id=actor_id,
                reason="Blocked orchestration attempt was superseded by a fresh retry run.",
                metadata={"retry_requested": True},
            )
        retry_run = AgentRun(
            issue_id=run.issue_id,
            plan_id=run.plan_id,
            state="CREATE_BRANCH",
            model_used=effective_settings(settings).model_name,
        )
        db.add(retry_run)
        await db.flush()
        db.add(
            AgentStep(
                run_id=retry_run.id,
                step_name="RETRY_CREATED",
                output_json={"retry_of_run_id": str(run.id), "approved_plan_id": str(run.plan_id)},
                status="succeeded",
            )
        )
        await record_audit(
            db,
            actor_type="user",
            actor_id=actor_id,
            action="run.retry_created",
            entity_type="agent_run",
            entity_id=str(retry_run.id),
            metadata={"retry_of_run_id": str(run.id), "plan_id": str(run.plan_id)},
        )
        await db.flush()
        return retry_run

    async def reconcile_stale_runs(
        self,
        db: AsyncSession,
        *,
        stale_before: datetime,
        limit: int = 100,
    ) -> dict[str, int]:
        latest_steps = (
            select(
                AgentStep.run_id.label("run_id"),
                func.max(AgentStep.created_at).label("created_at"),
            )
            .where(AgentStep.step_name == "ORCHESTRATE_RUN")
            .group_by(AgentStep.run_id)
            .subquery()
        )
        result = await db.execute(
            select(AgentStep)
            .join(
                latest_steps,
                and_(
                    AgentStep.run_id == latest_steps.c.run_id,
                    AgentStep.created_at == latest_steps.c.created_at,
                ),
            )
            .where(
                AgentStep.step_name == "ORCHESTRATE_RUN",
                AgentStep.status.in_({"queued", "running"}),
                AgentStep.created_at <= stale_before,
            )
            .order_by(AgentStep.created_at.asc())
            .limit(max(1, min(limit, 500)))
        )
        candidates = result.scalars().all()
        recovered = 0
        failed_runs = 0
        for candidate in candidates:
            if candidate.created_at is None or candidate.created_at > stale_before:
                continue
            run = await db.scalar(
                select(AgentRun)
                .where(AgentRun.id == candidate.run_id)
                .with_for_update(skip_locked=True)
            )
            if run is None or run.state in TERMINAL_STATES:
                continue
            latest = await db.scalar(
                select(AgentStep)
                .where(AgentStep.run_id == run.id, AgentStep.step_name == "ORCHESTRATE_RUN")
                .order_by(AgentStep.created_at.desc(), AgentStep.id.desc())
                .limit(1)
            )
            if latest is None or latest.id != candidate.id or latest.status not in {"queued", "running"}:
                continue

            reason = "Orchestration attempt exceeded the worker time limit without completion evidence."
            db.add(
                AgentStep(
                    run_id=run.id,
                    step_name="ORCHESTRATE_RUN",
                    output_json={
                        "phase": "reconciled_stale",
                        "stale_step_id": str(candidate.id),
                        "stale_status": candidate.status,
                        "stale_before": stale_before.isoformat(),
                    },
                    status="failed",
                    error=reason,
                )
            )
            if "FAILED" in next_states(run.state):
                await transition_run(
                    db,
                    run=run,
                    next_state="FAILED",
                    actor_type="system",
                    reason=reason,
                    metadata={"stale_step_id": str(candidate.id), "reconciled": True},
                )
                failed_runs += 1
            await record_audit(
                db,
                actor_type="system",
                action="run.orchestration_reconciled",
                entity_type="agent_run",
                entity_id=str(run.id),
                metadata={
                    "stale_step_id": str(candidate.id),
                    "stale_status": candidate.status,
                    "run_state": run.state,
                },
            )
            recovered += 1

        if recovered:
            await db.commit()
        return {
            "candidates": len(candidates),
            "recovered": recovered,
            "runs_failed": failed_runs,
        }

    async def _source_path(self, db: AsyncSession, *, run: AgentRun) -> str:
        if run.issue_id is None:
            raise RunOrchestrationError("Run has no issue and cannot resolve repository source.")
        issue = await db.get(Issue, run.issue_id)
        if issue is None:
            raise RunOrchestrationError("Run issue was not found.")
        index = await db.scalar(
            select(RepositoryIndex)
            .where(RepositoryIndex.repository_id == issue.repository_id, RepositoryIndex.status == "ready")
            .order_by(RepositoryIndex.created_at.desc())
            .limit(1)
        )
        if index is None:
            raise RunOrchestrationError("Repository has no ready index. Acquire and index it before execution.")
        return index.source_path

    async def _finish(
        self,
        db: AsyncSession,
        *,
        run: AgentRun,
        status: str,
        boundary: str,
        detail: dict[str, object],
        failure_stage: str | None = None,
        reason: str | None = None,
    ) -> dict[str, object]:
        bounded_detail = maybe_externalize_json(
            db,
            run_id=run.id,
            artifact_type="orchestration.result",
            payload=detail,
            metadata={"status": status, "boundary": boundary},
        )
        db.add(
            AgentStep(
                run_id=run.id,
                step_name="ORCHESTRATE_RUN",
                output_json={
                    "phase": "completed", "status": status, "boundary": boundary, "detail": bounded_detail,
                    **({"failure_stage": failure_stage} if failure_stage else {}),
                    **({"reason": redact_text(reason)[:500]} if reason else {}),
                },
                status=status if status in {"succeeded", "blocked", "cancelled"} else "failed",
            )
        )
        await record_audit(
            db,
            actor_type="agent",
            action="run.orchestration_completed",
            entity_type="agent_run",
            entity_id=str(run.id),
            metadata={"status": status, "boundary": boundary},
        )
        await db.commit()
        return {"run_id": str(run.id), "status": status, "boundary": boundary, "detail": bounded_detail}
