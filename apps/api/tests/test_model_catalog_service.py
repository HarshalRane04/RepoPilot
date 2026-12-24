from __future__ import annotations

import asyncio
from threading import get_ident

from app.services import model_catalog
from app.services.model_catalog import _is_free_openrouter_model


def test_openrouter_free_flag_is_derived_from_zero_pricing() -> None:
    assert _is_free_openrouter_model(
        model_id="google/gemma-3-27b-it",
        pricing={"prompt": "0", "completion": "0", "request": "0"},
    )


def test_openrouter_free_flag_rejects_nonzero_pricing() -> None:
    assert not _is_free_openrouter_model(
        model_id="google/gemini-2.5-pro",
        pricing={"prompt": "0.00000125", "completion": "0.000005", "request": "0"},
    )


def test_openrouter_free_flag_falls_back_to_suffix_when_request_pricing_missing() -> None:
    assert _is_free_openrouter_model(
        model_id="meta-llama/llama-3.3-70b-instruct:free",
        pricing={"prompt": "0", "completion": "0"},
    )


def test_openrouter_free_flag_accepts_zero_token_pricing_without_request_field() -> None:
    assert _is_free_openrouter_model(
        model_id="custom/provider-model",
        pricing={"prompt": "0", "completion": "0"},
    )


def test_dynamic_model_ids_uses_live_provider_models(monkeypatch) -> None:
    model_catalog._dynamic_model_cache.clear()

    async def fake_fetch_provider_models(
        *,
        provider_id: str,
        timeout_seconds: int = 10,
        api_key: str | None = None,
        base_url: str | None = None,
    ) -> list[dict[str, object]]:
        assert provider_id == "openai"
        assert api_key == "sk-test"
        assert timeout_seconds == 9
        assert base_url == "https://api.openai.com/v1"
        return [
            {
                "id": "gpt-live-only",
                "name": "GPT Live",
                "context_window": "128K",
                "capabilities": (),
                "reasoning_levels": (),
            }
        ]

    monkeypatch.setattr(model_catalog, "fetch_provider_models", fake_fetch_provider_models)

    model_ids = asyncio.run(
        model_catalog.dynamic_model_ids_for_provider(
            provider_id="openai",
            timeout_seconds=9,
            api_key="sk-test",
            base_url="https://api.openai.com/v1",
        )
    )

    assert model_ids == {"gpt-live-only"}


def test_provider_catalog_runtime_falls_back_to_static_on_fetch_error(monkeypatch) -> None:
    model_catalog._dynamic_model_cache.clear()

    async def fake_fetch_provider_models(
        *,
        provider_id: str,
        timeout_seconds: int = 10,
        api_key: str | None = None,
        base_url: str | None = None,
    ) -> list[dict[str, object]]:
        if provider_id == "openai":
            return [
                {
                    "id": "gpt-live-only",
                    "name": "GPT Live",
                    "context_window": "128K",
                    "capabilities": ("tools",),
                    "reasoning_levels": (),
                }
            ]
        raise RuntimeError("provider unavailable")

    monkeypatch.setattr(model_catalog, "fetch_provider_models", fake_fetch_provider_models)

    catalog = asyncio.run(
        model_catalog.provider_catalog_runtime(
            timeout_seconds=8,
            preferred_provider_id="openai",
            preferred_api_key="sk-test",
            preferred_base_url="https://api.openai.com/v1",
        )
    )
    providers = {provider["id"]: provider for provider in catalog["providers"]}

    assert providers["openai"]["model_source"] == "dynamic_live"
    assert any(model["id"] == "gpt-live-only" for model in providers["openai"]["models"])
    assert providers["anthropic"]["model_source"] == "static_fallback"
    assert providers["anthropic"]["models"]


def test_model_discovery_is_concurrent_across_providers_and_scoped_to_the_credential(monkeypatch):
    model_catalog._dynamic_model_cache.clear()
    requested = []
    two_providers = asyncio.Event()

    async def fetch(**kwargs):
        provider = kwargs["provider_id"]
        key = kwargs.get("api_key")
        requested.append((provider, key))
        if len(requested) == 2:
            two_providers.set()
        await asyncio.wait_for(two_providers.wait(), timeout=1)
        if key == "reject":
            raise RuntimeError("do not echo a provider payload")
        return [{"id": f"item-{len(requested)}"}]

    async def run():
        lookup = model_catalog.get_dynamic_models_for_provider
        first, other, same = await asyncio.gather(
            lookup(provider_id="openai", api_key="one"),
            lookup(provider_id="anthropic", api_key="two"),
            lookup(provider_id="openai", api_key="one"),
        )
        assert first[0] and other[0] and same == first and len(requested) == 2
        rotated = await lookup(provider_id="openai", api_key="different")
        assert rotated[0] != first[0] and len(requested) == 3
        failed = await lookup(provider_id="openai", api_key="reject")
        assert not failed[0] and "echo" not in failed[2]
        assert "reject" not in repr(model_catalog._dynamic_model_cache)
        monkeypatch.setattr(model_catalog, "_CACHE_SALT", b"replacement salt")
        fresh = await lookup(provider_id="openai", api_key="one")
        assert fresh[0] != first[0] and len(requested) == 5

    monkeypatch.setattr(model_catalog, "fetch_provider_models", fetch)
    try:
        asyncio.run(run())
    finally:
        model_catalog._dynamic_model_cache.clear()


def test_private_catalog_scope_runs_off_the_event_loop_and_skips_anonymous_requests(monkeypatch):
    main_thread = get_ident()
    workers = []
    derive = model_catalog._credential_scope

    def scoped(value):
        workers.append(get_ident())
        return derive(value)

    async def fetch(**kwargs):
        return [{"id": "private" if kwargs["api_key"] else "public"}]

    async def run():
        lookup = model_catalog.get_dynamic_models_for_provider
        private = await lookup(provider_id="openai", api_key="test-account")
        public = await lookup(provider_id="openai")
        assert private[0] == [{"id": "private"}] and public[0] == [{"id": "public"}]
        assert "test-account" not in repr(model_catalog._dynamic_model_cache)

    monkeypatch.setattr(model_catalog, "_dynamic_model_cache", {})
    monkeypatch.setattr(model_catalog, "_credential_scope", scoped)
    monkeypatch.setattr(model_catalog, "fetch_provider_models", fetch)
    asyncio.run(run())
    assert len(workers) == 1 and workers[0] != main_thread


def test_provider_model_list_urls_and_gemini_generation_capabilities():
    endpoints = model_catalog.provider_model_endpoints
    assert endpoints(provider_id="anthropic", base_url="https://api.anthropic.com") == ["https://api.anthropic.com/v1/models"]
    assert endpoints(provider_id="google", base_url="https://example.org/v1beta") == ["https://example.org/v1beta/models"]
    normalize = model_catalog._normalize_generic_model
    model = normalize({
        "name": "models/gemini-3-flash-preview", "displayName": "Gemini Flash",
        "inputTokenLimit": 32000, "supportedGenerationMethods": ["generateContent"],
    }, provider_id="google")
    assert model["id"] == "gemini-3-flash-preview" and model["name"] == "Gemini Flash"
    assert model["context_window"] == "32,000" and "low" in model["reasoning_levels"]
    assert not normalize({"name": "embed", "supportedGenerationMethods": ["embedContent"]}, provider_id="google")["id"]
    assert "high" in normalize({"id": "claude-sonnet-4-6"}, provider_id="anthropic")["reasoning_levels"]
