"""One-item intake. Looking up a link never queries a provider or creates a task."""

from typing import Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field, SecretStr
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.db.models import Issue, Repository
from app.db.session import get_db
from app.services.audit import record_audit
from app.services.auth import CurrentUser, get_current_user
from app.services.authorization import require_role
from app.services.report_links import ReportLink
from app.services.report_reader import ReportError, read_report
from app.services.runtime_secrets import effective_settings, runtime_secret_store
from app.services.security_envelope import rate_limit

router = APIRouter()
PrivateReader = Literal["linear", "slack"]
SECRET_NAMES = {"linear": "REPOPILOT_LINEAR_API_KEY", "slack": "REPOPILOT_SLACK_BOT_TOKEN"}
read_limit = Depends(rate_limit("reports", limit_attr="rate_limit_expensive_per_minute"))


class ReportInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    url: str = Field(min_length=1, max_length=2048)

    def reference(self) -> ReportLink:
        try:
            return ReportLink.parse(self.url)
        except ValueError as exc:
            raise HTTPException(422, detail=str(exc)) from exc


class ReadInput(ReportInput):
    provider: Literal["github", "linear", "slack"]
    credential: SecretStr | None = Field(default=None, max_length=2048)
    remember: bool = False


def is_local_owner(user: CurrentUser) -> bool:
    return (
        settings.environment == "local" and settings.dev_header_auth_enabled
        and user.role == "owner" and user.username == settings.dev_auth_username and not user.github_user_id
    )


def _require_local_owner(user: CurrentUser) -> None:
    if not is_local_owner(user):
        raise HTTPException(403, detail="Only the owner of a single-user local installation can read Linear or Slack.")


@router.get("")
async def status(response: Response, user: CurrentUser = Depends(get_current_user)) -> dict:
    require_role(user, "viewer")
    response.headers["Cache-Control"] = "private, no-store"
    local = is_local_owner(user)
    config = effective_settings(settings)
    return {
        "local_owner": local,
        "linear": local and bool(config.linear_api_key),
        "slack": local and bool(config.slack_bot_token),
    }


@router.post("/link")
async def inspect_link(
    request: ReportInput, response: Response, db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
) -> dict:
    require_role(user, "write")
    response.headers["Cache-Control"] = "private, no-store"
    ref = request.reference()
    records = await db.execute(
        select(Issue.id, Issue.title, Issue.number, Issue.repository_id, Repository.owner, Repository.name)
        .join(Repository, Issue.repository_id == Repository.id)
        .where(Issue.reference_url == ref.url).order_by(Issue.created_at.desc()).limit(5)
    )
    return {
        "url": ref.url, "label": ref.label, "provider": ref.provider,
        "can_read": ref.provider == "github" or (ref.readable and is_local_owner(user)),
        "related": [dict(row) for row in records.mappings()],
    }


@router.post("/read")
async def fetch_report(
    request: ReadInput, response: Response, db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user), _limit: None = read_limit,
    x_repopilot_intent: str | None = Header(default=None),
) -> dict:
    require_role(user, "write")
    response.headers["Cache-Control"] = "private, no-store"
    ref = request.reference()
    if ref.provider != request.provider or not ref.readable:
        raise HTTPException(422, detail="Check the source type and link again.")
    supplied = request.credential.get_secret_value().strip() if request.credential else ""
    credential = supplied
    if ref.provider in SECRET_NAMES:
        _require_local_owner(user)
        config = effective_settings(settings)
        credential = supplied or (config.linear_api_key if ref.provider == "linear" else config.slack_bot_token) or ""
    elif request.credential is not None or request.remember:
        raise HTTPException(422, detail="GitHub issue lookup only uses public access.")
    if request.remember and x_repopilot_intent != "save-reader":
        raise HTTPException(400, detail="An explicit request is required to save a credential.")
    if request.remember and not supplied:
        raise HTTPException(422, detail="Enter the credential to save.")
    try:
        result = await read_report(ref, credential)
    except ReportError as exc:
        raise HTTPException(exc.status, detail=str(exc)) from exc
    if request.remember:
        runtime_secret_store(settings).save_values({SECRET_NAMES[request.provider]: supplied})
        await _record_connection(db, user, request.provider, "saved")
    return {"url": ref.url, **result}


@router.delete("/{provider}", status_code=204)
async def forget(
    provider: PrivateReader, db: AsyncSession = Depends(get_db), user: CurrentUser = Depends(get_current_user),
    x_repopilot_intent: str | None = Header(default=None),
) -> Response:
    _require_local_owner(user)
    if x_repopilot_intent != "remove-reader":
        raise HTTPException(400, detail="Confirm credential removal.")
    runtime_secret_store(settings).delete_values({SECRET_NAMES[provider]})
    await _record_connection(db, user, provider, "removed")
    return Response(status_code=204)


async def _record_connection(db: AsyncSession, user: CurrentUser, provider: str, decision: str) -> None:
    await record_audit(
        db, actor_type="user", actor_id=user.username, action=f"integration.{decision}",
        entity_type="integration", entity_id=provider, metadata={"provider": provider},
    )
    await db.commit()
