"""Explicitly link a repository using GitHub's current installation inventory."""

import re
from contextlib import suppress

import httpx
from pydantic import BaseModel, Field

from app.core.config import Settings
from app.services.github_app import GitHubAppTokenProvider, GitHubIntegrationError
from app.services.url_safety import github_api_base_url

PAGE_SIZE = 50


class AvailableRepository(BaseModel):
    id: int = Field(gt=0, strict=True)
    full_name: str = Field(max_length=140, pattern=r"^[a-zA-Z0-9][a-zA-Z0-9-]{0,38}/[a-zA-Z0-9_.-]{1,100}$")
    private: bool = Field(strict=True)
    default_branch: str = Field(min_length=1, max_length=255)
    archived: bool = False
    disabled: bool = False

    @property
    def names(self) -> tuple[str, str]:
        owner, name = self.full_name.split("/")
        if name in {".", ".."} or re.search(r"[\x00-\x20\x7f]", self.default_branch):
            raise ValueError("GitHub returned invalid repository metadata.")
        return owner, name


class InventoryPage(BaseModel):
    total_count: int = Field(strict=True, ge=0)
    repositories: list[AvailableRepository] = Field(max_length=PAGE_SIZE)


def verified_installation(config: Settings) -> str:
    installation = config.github_installation_id
    if (
        not installation or not installation.isdecimal() or not config.github_app_verified_at
        or config.github_app_verified_installation_id != installation
    ):
        raise ValueError("Verify the GitHub App installation in Settings before choosing a repository.")
    return installation


async def available_repositories(config: Settings, page: int) -> InventoryPage:
    installation = verified_installation(config)
    token = await GitHubAppTokenProvider(config).create_installation_access_token(installation, metadata_only=True)
    async with httpx.AsyncClient(
        base_url=github_api_base_url(config.github_api_base_url), timeout=15, trust_env=False, follow_redirects=False,
        headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2026-03-10"},
    ) as client:
        try:
            response = await client.get("/installation/repositories", params={"per_page": PAGE_SIZE, "page": page})
            if response.status_code != 200 or len(response.content) > 2_000_000:
                raise GitHubIntegrationError("Could not list the repositories for this GitHub installation.")
            inventory = InventoryPage.model_validate_json(response.content)
            for row in inventory.repositories:
                _ = row.names
            return inventory
        except ValueError as exc:
            raise GitHubIntegrationError("GitHub returned invalid repository metadata.") from exc
        finally:
            with suppress(httpx.HTTPError):
                await client.delete("/installation/token")
