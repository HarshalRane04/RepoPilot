"""Progress from short-lived local CLI clients, separate from validation and worker status."""

from datetime import datetime, timedelta
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.routes.agent_handoff import local_owner, task_status
from app.db.models import AgentRun, CodingSession, Issue, Repository, utc_now
from app.db.session import get_db
from app.services.agent_repair import RepairSelection
from app.services.auth import CurrentUser
from app.services.security_envelope import rate_limit, redact_text

router = APIRouter()
open_limit = Depends(rate_limit("coding-session", limit_attr="rate_limit_expensive_per_minute"))


class Start(BaseModel, extra="forbid"):
    repair: RepairSelection | None = None
    client: Literal["codex", "claude"]
    plan: UUID | None
    proposing: bool


class Update(BaseModel, extra="forbid"):
    event: Literal["heartbeat", "task_status", "check_results", "read_failure", "read_lines", "finished", "failed"]


def receipt(row: CodingSession, now: datetime) -> dict:
    # A sleeping or disconnected CLI is not proof of either success or failure.
    state = row.status
    if state == "running" and now - row.updated_at > timedelta(seconds=75):
        state = "quiet"
    if state == "finished":
        if row.proposing:
            state = "proposed" if row.proposal_id else "no_proposal"
        elif not (row.calls.get("task_status") and row.calls.get("check_results")):
            state = "incomplete"
    return {
        "task": row.issue_id, "session": row.id, "client": row.client, "plan": row.plan_id, "version": row.version,
        "status": state, "proposing": row.proposing, "calls": row.calls, "last_tool": row.last_tool,
        "proposal": row.proposal_id, "proposal_version": row.proposal_version,
        "started_at": row.created_at, "updated_at": row.updated_at,
    }


def advance(row: CodingSession, change: Update, now: datetime) -> None:
    if row.status != "running":
        if row.status == change.event:
            return  # The first response may have been dropped.
        raise HTTPException(409, detail="This coding session has ended.")
    if change.event in {"finished", "failed"}:
        row.status = change.event
    elif change.event != "heartbeat":
        row.calls = {**row.calls, change.event: row.calls.get(change.event, 0) + 1}
        row.last_tool = change.event
    row.updated_at = now


@router.post("/tasks/{issue_id}/sessions", status_code=201)
async def start_session(
    issue_id: UUID, request: Start, x_repopilot_intent: str | None = Header(default=None),
    db: AsyncSession = Depends(get_db), user: CurrentUser = Depends(local_owner), _limit: None = open_limit,
) -> dict:
    if x_repopilot_intent != "start-coding-session":
        raise HTTPException(400, detail="Confirm the coding session.")
    scope = await task_status(issue_id, brief=False, db=db, user=user)
    plan = scope["plan"]
    if request.plan and request.plan != plan:
        raise HTTPException(409, detail="This plan changed. Copy an updated command.")
    if request.repair and (not scope["can_repair"] or request.repair.run != scope["run"]):
        raise HTTPException(409, detail="The failed attempt changed. Check the latest result.")
    if request.proposing and (not request.plan or not (request.repair or scope["can_propose"])):
        raise HTTPException(409, detail="This plan cannot accept a proposal.")
    row = CodingSession(issue_id=issue_id, client=request.client, plan_id=plan,
                        version=scope["version"], proposing=request.proposing)
    db.add(row)
    await db.commit()
    return receipt(row, utc_now())


@router.post("/tasks/{issue_id}/sessions/{session_id}")
async def record_progress(
    issue_id: UUID, session_id: UUID, request: Update, x_repopilot_intent: str | None = Header(default=None),
    db: AsyncSession = Depends(get_db), user: CurrentUser = Depends(local_owner),
) -> dict:
    if x_repopilot_intent != "report-coding-progress":
        raise HTTPException(400, detail="Confirm the coding session update.")
    row = await db.get(CodingSession, session_id, with_for_update=True)
    if not row or row.issue_id != issue_id:
        raise HTTPException(404, detail="Coding session not found.")
    now = utc_now()
    advance(row, request, now)
    await db.commit()
    return receipt(row, now)


@router.get("/sessions")
async def session_list(
    task: UUID | None = None, repository: list[UUID] | None = Query(default=None, max_length=200),
    db: AsyncSession = Depends(get_db), user: CurrentUser = Depends(local_owner),
) -> dict:
    # Only the single-user local owner may query these CLI records. Never store
    # or return terminal output, the prompt, credential material or tool arguments.
    proposal_run = select(AgentRun.id).where(
        AgentRun.issue_id == CodingSession.issue_id, AgentRun.plan_id == CodingSession.proposal_id,
    ).order_by(AgentRun.started_at.desc(), AgentRun.id.desc()).limit(1).scalar_subquery()
    query = select(CodingSession, Issue.title, Repository.owner, Repository.name, proposal_run).join(
        Issue, CodingSession.issue_id == Issue.id,
    ).join(Repository, Issue.repository_id == Repository.id)
    if task:
        query = query.where(CodingSession.issue_id == task)
    if repository:
        query = query.where(Issue.repository_id.in_(repository))
    now = utc_now()
    live = (CodingSession.status == "running") & (CodingSession.updated_at >= now - timedelta(seconds=75))
    rows = (await db.execute(query.order_by(live.desc(), CodingSession.updated_at.desc()).limit(5 if task else 12))).all()
    return {"sessions": [
        {**receipt(row, now), "proposal_run": run, **({} if task else {"title": redact_text(title), "repository": f"{owner}/{name}"})}
        for row, title, owner, name, run in rows
    ]}
