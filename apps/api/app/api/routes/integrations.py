"""One-item intake. Looking up a link never queries a provider or creates a task."""

import json
from typing import Literal

import httpx

from fastapi import APIRouter, Depends, Header, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field, SecretStr
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, settings
from app.db.models import Installation, Issue, Repository
from app.db.session import get_db
from app.services.audit import record_audit
from app.services.auth import CurrentUser, get_current_user
from app.services.authorization import require_role
from app.services.github_app import GitHubAppTokenProvider, GitHubIntegrationError
from app.services.installation_catalog import verified_installation
from app.services.report_links import Provider, ReportLink
from app.services.report_reader import ReportError, read_report
from app.services.runtime_secrets import effective_settings, runtime_secret_store
from app.services.security_envelope import rate_limit

router = APIRouter()
PrivateReader = Literal["linear", "slack", "gitlab", "jira", "sentry"]
SECRET_NAMES = {name: f"REPOPILOT_{name.upper()}_READER" for name in ("linear", "slack", "gitlab", "jira", "sentry")}
LEGACY_CREDENTIALS = {"linear": "REPOPILOT_LINEAR_API_KEY", "slack": "REPOPILOT_SLACK_BOT_TOKEN"}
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
    provider: Provider
    email: SecretStr | None = Field(default=None, max_length=254)
    use_saved: bool = False
    use_installation: bool = False
    credential: SecretStr | None = Field(default=None, max_length=2048)
    remember: bool = False


def is_local_owner(user: CurrentUser) -> bool:
    return (
        settings.environment == "local" and settings.dev_header_auth_enabled
        and user.role == "owner" and user.username == settings.dev_auth_username and not user.github_user_id
    )


def _require_local_owner(user: CurrentUser) -> None:
    if not is_local_owner(user):
        raise HTTPException(403, detail="Private reports require the owner of a single-user local installation.")


def _saved(config: Settings, provider: str, workspace: str | None = None) -> tuple[str, str]:
    """Bind new credentials to the site, project or organization verified on first use."""
    if provider not in SECRET_NAMES:
        return "", ""
    stored = getattr(config, provider + "_reader", None)
    if stored:
        try:
            record = json.loads(stored)
        except (ValueError, RecursionError):
            return "", ""
        if not isinstance(record, dict) or not all(isinstance(record.get(k), str) for k in ("workspace", "key", "email")):
            return "", ""
        if record["workspace"] and (workspace is None or record["workspace"] == workspace):
            return record["key"], record["email"]
        return "", ""
    # Older connections still have provider-side workspace checks in the reader.
    legacy = {"linear": config.linear_api_key, "slack": config.slack_bot_token}
    return legacy.get(provider) or "", ""


async def _connected_repo(db: AsyncSession, config: Settings, ref: ReportLink) -> str | None:
    if ref.provider != "github" or config.github_api_base_url.rstrip("/") != "https://api.github.com":
        return None
    try:
        installation = verified_installation(config)
    except ValueError:
        return None
    owner, name = ref.workspace.split("/")
    return await db.scalar(
        select(Repository.name).join(Installation)
        .where(
            Installation.github_installation_id == installation,
            func.lower(Repository.owner) == owner, func.lower(Repository.name) == name,
        ).limit(1)
    )


async def _github_token(db: AsyncSession, config: Settings, ref: ReportLink) -> str:
    repo = await _connected_repo(db, config, ref)
    if not repo:
        raise HTTPException(403, detail="Connect this repository to the verified GitHub App first.")
    try:
        return await GitHubAppTokenProvider(config).create_installation_access_token(
            verified_installation(config), issue_repository=repo,
        )
    except (GitHubIntegrationError, httpx.HTTPError, ValueError) as exc:
        raise HTTPException(403, detail="Check the connected GitHub App's Issues read permission.") from exc


@router.get("")
async def status(response: Response, user: CurrentUser = Depends(get_current_user)) -> dict:
    require_role(user, "viewer")
    response.headers["Cache-Control"] = "private, no-store"
    local = is_local_owner(user)
    config = effective_settings(settings)
    return {
        "local_owner": local,
        **{provider: local and bool(_saved(config, provider)[0]) for provider in SECRET_NAMES},
    }


@router.post("/link")
async def inspect_link(
    request: ReportInput, response: Response, db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
) -> dict:
    require_role(user, "write")
    response.headers["Cache-Control"] = "private, no-store"
    ref = request.reference()
    local = is_local_owner(user)
    config = effective_settings(settings)
    records = await db.execute(
        select(Issue.id, Issue.title, Issue.number, Issue.repository_id, Repository.owner, Repository.name)
        .join(Repository, Issue.repository_id == Repository.id)
        .where(Issue.reference_url == ref.url).order_by(Issue.created_at.desc()).limit(5)
    )
    return {
        "url": ref.url, "label": ref.label, "provider": ref.provider,
        "can_read": ref.public_read or (ref.readable and local),
        "can_use_installation": local and bool(await _connected_repo(db, config, ref)),
        "saved": local and bool(_saved(config, ref.provider, ref.workspace)[0]),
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
    email = request.email.get_secret_value().strip() if request.email else ""
    credential = supplied
    if not ref.public_read or supplied or email or request.remember or request.use_saved or request.use_installation:
        _require_local_owner(user)
    config = effective_settings(settings)
    if ref.provider == "github" and (request.credential is not None or email or request.remember or request.use_saved):
        raise HTTPException(422, detail="Use public access or a connected GitHub App.")
    if request.use_installation and ref.provider != "github":
        raise HTTPException(422, detail="GitHub App access only applies to GitHub issues.")
    if request.use_saved and (supplied or email or request.remember):
        raise HTTPException(422, detail="Choose either a saved credential or a new one.")
    if request.use_saved or (not ref.public_read and not supplied and not email):
        credential, email = _saved(config, ref.provider, ref.workspace)
        if not credential:
            raise HTTPException(422, detail="Enter a read credential for this workspace or attach the link alone.")
    if request.remember and x_repopilot_intent != "save-reader":
        raise HTTPException(400, detail="An explicit request is required to save a credential.")
    if request.remember and not supplied:
        raise HTTPException(422, detail="Enter the credential to save.")
    kwargs = {}
    if email:
        kwargs["email"] = email
    if request.use_installation:
        kwargs["installation_token"] = await _github_token(db, config, ref)
    try:
        result = await read_report(ref, credential, **kwargs)
    except ReportError as exc:
        raise HTTPException(exc.status, detail=str(exc)) from exc
    if request.remember:
        scoped = json.dumps({"workspace": ref.workspace, "key": supplied, "email": email})
        runtime_secret_store(settings).save_values(
            {SECRET_NAMES[request.provider]: scoped},
            clear={LEGACY_CREDENTIALS[request.provider]} if request.provider in LEGACY_CREDENTIALS else set(),
        )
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
    names = {SECRET_NAMES[provider]}
    if provider in LEGACY_CREDENTIALS:
        names.add(LEGACY_CREDENTIALS[provider])
    runtime_secret_store(settings).delete_values(names)
    await _record_connection(db, user, provider, "removed")
    return Response(status_code=204)


async def _record_connection(db: AsyncSession, user: CurrentUser, provider: str, decision: str) -> None:
    await record_audit(
        db, actor_type="user", actor_id=user.username, action=f"integration.{decision}",
        entity_type="integration", entity_id=provider, metadata={"provider": provider},
    )
    await db.commit()
