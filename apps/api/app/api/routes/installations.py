import httpx
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Installation, Repository
from app.db.session import get_db
from app.services.audit import record_audit
from app.services.github_app import GitHubIntegrationError
from app.services.installation_catalog import PAGE_SIZE, InventoryPage, available_repositories, verified_installation
from app.services.runtime_secrets import effective_settings
from app.services.security_envelope import rate_limit
from app.services.source_identity import source_mode
from app.services.auth import CurrentUser, get_current_user
from app.services.authorization import require_role

router = APIRouter()


@router.get("")
async def list_installations(
    current_user: CurrentUser = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[dict[str, object]]:
    require_role(current_user, "viewer")
    result = await db.execute(select(Installation).order_by(Installation.created_at.desc()))
    installations = result.scalars().all()
    repository_result = await db.execute(select(Repository))
    repository_keys_by_installation: dict[str, set[str]] = {}
    for repository in repository_result.scalars().all():
        repository_keys_by_installation.setdefault(str(repository.installation_id), set()).add(
            _canonical_repository_id(repository.owner, repository.name)
        )
    responses: list[dict[str, object]] = []
    for installation in installations:
        installation_id = str(installation.id)
        responses.append(
            {
                "id": installation_id,
                "github_installation_id": installation.github_installation_id,
                "account_name": installation.account_name,
                "repository_count": len(repository_keys_by_installation.get(installation_id, set())),
                "created_at": installation.created_at,
                "source_mode": source_mode(installation.github_installation_id),
                "_repository_keys": repository_keys_by_installation.get(installation_id, set()),
            }
        )
    return _canonicalize_installation_responses(responses)


def _canonicalize_installation_responses(
    responses: list[dict[str, object]],
) -> list[dict[str, object]]:
    groups: dict[str, list[dict[str, object]]] = {}
    for response in responses:
        canonical_id = str(response["account_name"]).strip().casefold()
        if response.get("source_mode") == "local":
            canonical_id = "local:snapshots"
        groups.setdefault(canonical_id, []).append(response)

    canonical: list[dict[str, object]] = []
    for canonical_id, aliases in groups.items():
        preferred = max(
            aliases,
            key=lambda item: (
                item.get("source_mode") == "github_app",
                str(item.get("created_at") or ""),
            ),
        )
        repository_keys: set[str] = set()
        for alias in aliases:
            raw_keys = alias.get("_repository_keys", set())
            if isinstance(raw_keys, set):
                repository_keys.update(str(key) for key in raw_keys)
        merged = {key: value for key, value in preferred.items() if key != "_repository_keys"}
        merged.update(
            {
                "canonical_id": canonical_id,
                "alias_ids": [
                    str(preferred["id"]),
                    *sorted(str(item["id"]) for item in aliases if item is not preferred),
                ],
                "github_installation_ids": sorted(
                    {str(item["github_installation_id"]) for item in aliases}
                ),
                "source_modes": sorted({str(item["source_mode"]) for item in aliases}),
                "repository_count": len(repository_keys),
            }
        )
        canonical.append(merged)
    return canonical


def _canonical_repository_id(owner: str, name: str) -> str:
    return f"{owner.strip().casefold()}/{name.strip().casefold()}"


class ConnectRepository(BaseModel):
    model_config = ConfigDict(extra="forbid")
    page: int = Field(ge=1, le=10000)
    github_id: int = Field(gt=0, strict=True)
    full_name: str = Field(min_length=3, max_length=140)


async def _inventory(user: CurrentUser, page: int) -> tuple[str, InventoryPage]:
    require_role(user, "owner")
    config = effective_settings()
    try:
        installation_id = verified_installation(config)
    except ValueError as exc:
        raise HTTPException(409, detail=str(exc)) from exc
    try:
        return installation_id, await available_repositories(config, page)
    except (GitHubIntegrationError, httpx.HTTPError, ValueError, OSError) as exc:
        raise HTTPException(502, detail="Unable to list repositories. Verify the App and its repository selection.") from exc


@router.get("/available")
async def available(
    page: int = Query(default=1, ge=1, le=10000), current_user: CurrentUser = Depends(get_current_user),
    _limit: None = Depends(rate_limit("installation-catalog", limit_attr="rate_limit_expensive_per_minute")),
) -> dict:
    _, inventory = await _inventory(current_user, page)
    return {"page": page, "more": page * PAGE_SIZE < inventory.total_count, **inventory.model_dump()}


@router.post("/connect")
async def connect_repository(
    request: ConnectRepository, db: AsyncSession = Depends(get_db), current_user: CurrentUser = Depends(get_current_user),
    _limit: None = Depends(rate_limit("installation-connect", limit_attr="rate_limit_expensive_per_minute")),
) -> dict:
    # Reconfirm the selected ID and slug with GitHub, even for public repositories.
    installation_id, inventory = await _inventory(current_user, request.page)
    chosen = next((r for r in inventory.repositories if r.id == request.github_id and r.full_name == request.full_name), None)
    if not chosen or chosen.disabled:
        raise HTTPException(409, detail="This repository is no longer available on this page. Refresh the list.")
    owner, name = chosen.names
    # Serialize imports on this installation. Do not discard existing indexes,
    # issues or aliases when the owner reconnects the same repository.
    local_id = await db.scalar(
        insert(Installation).values(github_installation_id=installation_id, account_name=owner)
        .on_conflict_do_update(index_elements=[Installation.github_installation_id], set_={"account_name": owner})
        .returning(Installation.id)
    )
    repo = await db.scalar(select(Repository).where(
        Repository.installation_id == local_id, func.lower(Repository.owner) == owner.lower(),
        func.lower(Repository.name) == name.lower(),
    ))
    if not repo:
        repo = Repository(installation_id=local_id, owner=owner, name=name, default_branch=chosen.default_branch)
        db.add(repo)
    else:
        repo.default_branch = chosen.default_branch
    await db.flush()
    await record_audit(
        db, actor_type="user", actor_id=current_user.username, action="repository.connected",
        entity_type="repository", entity_id=str(repo.id), metadata={"github_repository_id": chosen.id},
    )
    await db.commit()
    return {"repository_id": str(repo.id), "full_name": chosen.full_name}
