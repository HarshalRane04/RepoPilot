from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query
from repopilot_contracts import ActivityEvent, ActivitySummaryResponse, AuditLogPage
from sqlalchemy import Numeric, case, cast, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import (
    AgentRun,
    AgentStep,
    AuditLog,
    EvalRun,
    GitHubEvent,
    Issue,
    PullRequest,
    SecurityFinding,
    ValidationResult,
)
from app.db.session import get_db

router = APIRouter()


@router.get("/summary", response_model=ActivitySummaryResponse)
async def activity_summary(db: AsyncSession = Depends(get_db)) -> dict[str, int]:
    plans_approved = int(
        await db.scalar(
            select(func.count())
            .select_from(AuditLog)
            .where(AuditLog.action.in_(("plan.approved", "plan.approved_via_github_command")))
        )
        or 0
    )
    pull_request_records = int(await db.scalar(select(func.count()).select_from(PullRequest)) or 0)
    agent_runs = int(await db.scalar(select(func.count()).select_from(AgentRun)) or 0)
    reviewed_security_findings = int(
        await db.scalar(
            select(func.count())
            .select_from(SecurityFinding)
            .where(SecurityFinding.status != "open")
        )
        or 0
    )
    return _activity_summary_response(
        plans_approved=plans_approved,
        pull_request_records=pull_request_records,
        agent_runs=agent_runs,
        reviewed_security_findings=reviewed_security_findings,
    )


def _activity_summary_response(
    *,
    plans_approved: int,
    pull_request_records: int,
    agent_runs: int,
    reviewed_security_findings: int,
) -> dict[str, int]:
    return {
        "plans_approved": plans_approved,
        "pull_request_records": pull_request_records,
        "agent_runs": agent_runs,
        "reviewed_security_findings": reviewed_security_findings,
    }


@router.get("/audit", response_model=AuditLogPage)
async def list_audit_logs(
    limit: int = Query(default=200, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    db: AsyncSession = Depends(get_db),
    q: Annotated[str, Query(max_length=120)] = "",
    risk: Literal["all", "low", "medium", "high", "unknown"] = "all",
) -> dict[str, object]:
    statement = select(AuditLog)
    if term := q.strip():
        statement = statement.where(or_(
            AuditLog.action.icontains(term, autoescape=True),
            AuditLog.actor_id.icontains(term, autoescape=True),
            AuditLog.entity_type.icontains(term, autoescape=True),
            AuditLog.entity_id.istartswith(term, autoescape=True),
        ))
    if risk != "all":
        value = AuditLog.metadata_json["risk_score"]
        score = case((func.jsonb_typeof(value) == "number", cast(value.as_string(), Numeric)))
        statement = statement.where({
            "low": (score >= 0) & (score < 30),
            "medium": (score >= 30) & (score < 70),
            "high": score.between(70, 100),
            "unknown": or_(score.is_(None), ~score.between(0, 100)),
        }[risk])
    total = int(await db.scalar(select(func.count()).select_from(statement.subquery())) or 0)
    result = await db.execute(
        statement.order_by(AuditLog.created_at.desc(), AuditLog.id.desc()).offset(offset).limit(limit)
    )
    audits = result.scalars().all()
    return _audit_log_page(audits, total=total, limit=limit, offset=offset)


def _audit_log_page(
    audits: list[AuditLog], *, total: int, limit: int, offset: int
) -> dict[str, object]:
    items = [_audit_log_item(audit) for audit in audits]
    returned_end = offset + len(items)
    return {
        "items": items,
        "total": total,
        "limit": limit,
        "offset": offset,
        "has_more": returned_end < total,
        "is_complete": offset == 0 and returned_end >= total,
    }


@router.get("", response_model=list[ActivityEvent])
async def list_activity(
    limit: int = Query(default=120, ge=1, le=500),
    db: AsyncSession = Depends(get_db),
) -> list[dict[str, object]]:
    activities: list[dict[str, object]] = []
    activities.extend(await _audit_activity(db))
    activities.extend(await _step_activity(db))
    activities.extend(await _event_activity(db))
    activities.extend(await _issue_activity(db))
    activities.extend(await _run_activity(db))
    activities.extend(await _validation_activity(db))
    activities.extend(await _security_activity(db))
    activities.extend(await _pr_activity(db))
    activities.extend(await _eval_activity(db))
    activities.sort(key=lambda item: str(item["created_at"]), reverse=True)
    return activities[:limit]


async def _audit_activity(db: AsyncSession) -> list[dict[str, object]]:
    result = await db.execute(select(AuditLog).order_by(AuditLog.created_at.desc()).limit(100))
    return [
        _activity(
            source="audit",
            action=audit.action,
            status="recorded",
            created_at=audit.created_at,
            entity_type=audit.entity_type,
            entity_id=audit.entity_id,
            metadata=audit.metadata_json,
        )
        for audit in result.scalars().all()
    ]


async def _step_activity(db: AsyncSession) -> list[dict[str, object]]:
    result = await db.execute(select(AgentStep).order_by(AgentStep.created_at.desc()).limit(100))
    return [
        _activity(
            source="agent_step",
            action=step.step_name,
            status=step.status,
            created_at=step.created_at,
            entity_type="agent_run",
            entity_id=str(step.run_id),
            metadata={"error": step.error, "latency_ms": step.latency_ms},
        )
        for step in result.scalars().all()
    ]


async def _event_activity(db: AsyncSession) -> list[dict[str, object]]:
    result = await db.execute(select(GitHubEvent).order_by(GitHubEvent.received_at.desc()).limit(80))
    return [
        _activity(
            source="github_event",
            action=event.event_type,
            status=event.status,
            created_at=event.received_at,
            entity_type="github_event",
            entity_id=str(event.id),
            metadata={"delivery_id": event.delivery_id, "processed_at": event.processed_at},
        )
        for event in result.scalars().all()
    ]


async def _issue_activity(db: AsyncSession) -> list[dict[str, object]]:
    result = await db.execute(select(Issue).order_by(Issue.created_at.desc()).limit(80))
    return [
        _activity(
            source="issue",
            action=issue.title,
            status=issue.status,
            created_at=issue.created_at,
            entity_type="issue",
            entity_id=str(issue.id),
            metadata={"number": issue.number, "risk_score": issue.risk_score, "issue_type": issue.issue_type},
        )
        for issue in result.scalars().all()
    ]


async def _run_activity(db: AsyncSession) -> list[dict[str, object]]:
    result = await db.execute(select(AgentRun).order_by(AgentRun.started_at.desc()).limit(80))
    return [
        _activity(
            source="agent_run",
            action=run.state,
            status=run.state,
            created_at=run.started_at,
            entity_type="agent_run",
            entity_id=str(run.id),
            metadata={"issue_id": str(run.issue_id) if run.issue_id else None, "plan_id": str(run.plan_id) if run.plan_id else None},
        )
        for run in result.scalars().all()
    ]


async def _validation_activity(db: AsyncSession) -> list[dict[str, object]]:
    result = await db.execute(select(ValidationResult).limit(80))
    return [
        _activity(
            source="validation",
            action=validation.command,
            status=validation.status,
            created_at=validation.created_at,
            entity_type="agent_run",
            entity_id=str(validation.run_id),
            metadata={"duration_ms": validation.duration_ms, "summary": validation.parsed_summary},
        )
        for validation in result.scalars().all()
    ]


async def _security_activity(db: AsyncSession) -> list[dict[str, object]]:
    result = await db.execute(select(SecurityFinding).limit(80))
    return [
        _activity(
            source="security",
            action=finding.tool,
            status=finding.status,
            created_at=finding.created_at,
            entity_type="agent_run",
            entity_id=str(finding.run_id),
            metadata={"severity": finding.severity, "file_path": finding.file_path, "description": finding.description},
        )
        for finding in result.scalars().all()
    ]


async def _pr_activity(db: AsyncSession) -> list[dict[str, object]]:
    result = await db.execute(select(PullRequest).order_by(PullRequest.created_at.desc()).limit(80))
    return [
        _activity(
            source="pull_request",
            action=f"Local patch {abs(pr.pr_number)}" if pr.url.startswith("local://") else f"PR #{pr.pr_number}",
            status=pr.status,
            created_at=pr.created_at,
            entity_type="pull_request",
            entity_id=str(pr.id),
            metadata={"url": pr.url, "ci_status": pr.ci_status, "risk_score": pr.risk_score},
        )
        for pr in result.scalars().all()
    ]


async def _eval_activity(db: AsyncSession) -> list[dict[str, object]]:
    result = await db.execute(select(EvalRun).order_by(EvalRun.created_at.desc()).limit(40))
    return [
        _activity(
            source="eval",
            action=eval_run.benchmark_version,
            status="reported",
            created_at=eval_run.created_at,
            entity_type="eval_run",
            entity_id=str(eval_run.id),
            metadata={"report_uri": eval_run.report_uri, "metrics": eval_run.metrics_json},
        )
        for eval_run in result.scalars().all()
    ]


def _activity(
    *,
    source: str,
    action: str,
    status: str,
    created_at: datetime,
    entity_type: str,
    entity_id: str | None,
    metadata: dict[str, object],
) -> dict[str, object]:
    return {
        "source": source,
        "action": action,
        "status": status,
        "created_at": created_at,
        "entity_type": entity_type,
        "entity_id": entity_id,
        "metadata": metadata,
    }


def _audit_log_item(audit: AuditLog) -> dict[str, object]:
    metadata = audit.metadata_json if isinstance(audit.metadata_json, dict) else {}
    risk = metadata.get("risk_score")
    risk_score = int(risk) if isinstance(risk, (int, float)) and not isinstance(risk, bool) and 0 <= risk <= 100 else None
    result = next(
        (
            str(metadata[key])
            for key in ("result", "status", "conclusion")
            if isinstance(metadata.get(key), str) and str(metadata[key]).strip()
        ),
        "recorded",
    )
    return {
        "id": str(audit.id),
        "actor_type": audit.actor_type,
        "actor_id": audit.actor_id,
        "action": audit.action,
        "entity_type": audit.entity_type,
        "entity_id": audit.entity_id,
        "result": result,
        "risk_score": risk_score,
        "created_at": audit.created_at,
        "metadata": metadata,
    }
