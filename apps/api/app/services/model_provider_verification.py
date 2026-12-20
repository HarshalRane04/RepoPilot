from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from time import perf_counter
from typing import Any

import httpx

from app.services.model_catalog import ModelProviderOption, provider_model_endpoints, provider_request_auth
from app.services.url_safety import provider_base_url as safe_provider_base_url


@dataclass(frozen=True)
class ModelProviderVerificationResult:
    ok: bool
    provider: str
    model: str
    detail: str
    checked_at: str
    latency_ms: int

    def as_dict(self) -> dict[str, object]:
        return {
            "ok": self.ok,
            "provider": self.provider,
            "model": self.model,
            "detail": self.detail,
            "checked_at": self.checked_at,
            "latency_ms": self.latency_ms,
        }


async def verify_model_provider(
    *,
    provider: ModelProviderOption,
    model: str,
    api_key: str,
    base_url: str,
    timeout_seconds: int,
) -> ModelProviderVerificationResult:
    started = perf_counter()
    checked_at = datetime.now(UTC).isoformat()
    try:
        safe_base_url = safe_provider_base_url(base_url, default_base_url=provider.default_base_url, provider_id=provider.id)
    except ValueError:
        return _result(False, provider.id, model, "Provider base URL failed safety validation.", checked_at, started)
    endpoint = provider_model_endpoints(provider_id=provider.id, base_url=safe_base_url)[0]
    headers, _ = provider_request_auth(provider_id=provider.id, api_key=api_key)

    try:
        async with httpx.AsyncClient(timeout=min(max(timeout_seconds, 5), 30)) as client:
            response = await client.get(endpoint, headers=headers)
    except httpx.HTTPError as exc:
        return _result(False, provider.id, model, f"Provider request failed: {exc.__class__.__name__}", checked_at, started)

    if response.status_code in {401, 403}:
        return _result(False, provider.id, model, "Provider rejected the API key.", checked_at, started)
    if response.status_code >= 400:
        return _result(False, provider.id, model, f"Provider returned HTTP {response.status_code}.", checked_at, started)

    found = _response_mentions_model(response=response, model=model)
    detail = (
        "Provider responded and selected model was present in the model list."
        if found
        else "Provider responded; model list did not explicitly include the selected model."
    )
    return _result(found, provider.id, model, detail, checked_at, started)


def _response_mentions_model(*, response: httpx.Response, model: str) -> bool:
    try:
        payload = response.json()
    except ValueError:
        return False
    return _contains_model(payload, model)


def _contains_model(value: Any, model: str) -> bool:
    if isinstance(value, dict):
        value = value.get("data") or value.get("models") or value.get("items") or value.get("results")
    if not isinstance(value, list):
        return False
    for entry in value:
        identifier = (entry.get("id") or entry.get("name")) if isinstance(entry, dict) else entry
        if isinstance(identifier, str) and identifier.removeprefix("models/") == model.removeprefix("models/"):
            return True
    return False


def _result(
    ok: bool,
    provider: str,
    model: str,
    detail: str,
    checked_at: str,
    started: float,
) -> ModelProviderVerificationResult:
    return ModelProviderVerificationResult(
        ok=ok,
        provider=provider,
        model=model,
        detail=detail,
        checked_at=checked_at,
        latency_ms=max(0, round((perf_counter() - started) * 1000)),
    )
