from __future__ import annotations

import hashlib
import hmac
import json
from uuid import uuid4
from urllib.parse import parse_qs, urlparse

import pytest
from fastapi.testclient import TestClient

from app.core.config import settings
from app.main import app
from app.services.model_provider_verification import ModelProviderVerificationResult
from app.services.runtime_secrets import runtime_secret_store
from app.services.security_envelope import rate_limiter

DEV_AUTH_HEADERS = {"X-RepoPilot-User": "harshal", "X-RepoPilot-Role": "owner"}


def isolate_runtime_secret_store(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(settings, "runtime_secrets_key", None)
    monkeypatch.setattr(settings, "runtime_secrets_key_path", str(tmp_path / "runtime-secrets.key"))
    monkeypatch.setattr(settings, "runtime_secrets_store_path", str(tmp_path / "runtime-secrets.json"))


def enable_dev_header_auth(monkeypatch) -> None:
    monkeypatch.setattr(settings, "dev_header_auth_enabled", True)
    monkeypatch.setattr(settings, "environment", "local")
    monkeypatch.setattr(settings, "github_writes_enabled", False)
    monkeypatch.setattr(settings, "github_write_smoke_verified_at", None)


def authenticated(headers: dict[str, str] | None = None) -> dict[str, str]:
    return {**DEV_AUTH_HEADERS, **(headers or {})}


def sign(body: bytes) -> str:
    return "sha256=" + hmac.new(settings.github_webhook_secret.encode("utf-8"), body, hashlib.sha256).hexdigest()


def test_health_route() -> None:
    client = TestClient(app)

    response = client.get("/health")

    assert response.status_code == 200
    assert response.json()["status"] == "ok"


def test_protected_route_requires_authenticated_user(monkeypatch) -> None:
    monkeypatch.setattr(settings, "dev_header_auth_enabled", False)
    client = TestClient(app)

    response = client.get("/settings/readiness")

    assert response.status_code == 401


def test_runtime_policy_exposes_cost_limit_with_explicit_currency(monkeypatch) -> None:
    enable_dev_header_auth(monkeypatch)
    monkeypatch.setattr(settings, "max_cost_per_run", 7.25)
    client = TestClient(app)

    response = client.get("/settings/policy", headers=authenticated())

    assert response.status_code == 200
    assert response.json()["max_cost_per_run"] == 7.25
    assert response.json()["cost_currency"] == "USD"


def test_operator_data_routes_require_authenticated_user(monkeypatch) -> None:
    monkeypatch.setattr(settings, "dev_header_auth_enabled", False)
    client = TestClient(app)
    issue_id = uuid4()
    pr_id = uuid4()

    requests = [
        ("get", "/repos", None),
        ("get", "/installations", None),
        ("get", f"/repos/{uuid4()}", None),
        ("get", f"/repos/{uuid4()}/issues", None),
        ("get", "/issues", None),
        ("get", f"/issues/{issue_id}", None),
        ("post", f"/issues/{issue_id}/triage", {"body": "safe local triage body"}),
        ("get", "/runs", None),
        ("get", "/prs", None),
        ("get", f"/prs/{pr_id}/summary", None),
        ("get", "/evals/reports", None),
        ("get", "/activity/audit", None),
        ("get", "/activity/summary", None),
    ]

    for method, path, json_body in requests:
        if json_body is None:
            response = getattr(client, method)(path)
        else:
            response = getattr(client, method)(path, json=json_body)
        assert response.status_code == 401, path


def test_session_route_uses_dev_headers(monkeypatch) -> None:
    enable_dev_header_auth(monkeypatch)
    client = TestClient(app)

    response = client.get("/auth/session", headers=DEV_AUTH_HEADERS)

    assert response.status_code == 200
    assert response.json()["username"] == "harshal"
    assert response.json()["role"] == "owner"


def test_github_login_reports_setup_when_oauth_credentials_are_missing(monkeypatch, tmp_path) -> None:
    isolate_runtime_secret_store(monkeypatch, tmp_path)
    monkeypatch.setattr(settings, "github_client_id", None)
    monkeypatch.setattr(settings, "github_client_secret", None)
    client = TestClient(app)

    response = client.get("/auth/github/login")

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "placeholder"
    assert body["authorize_url"] is None
    assert "Settings -> GitHub" in body["next_step"]


def test_github_login_sets_state_cookie_and_returns_authorize_url(monkeypatch, tmp_path) -> None:
    isolate_runtime_secret_store(monkeypatch, tmp_path)
    monkeypatch.setattr(settings, "github_client_id", "client-123")
    monkeypatch.setattr(settings, "github_client_secret", "secret-123")
    monkeypatch.setattr(settings, "github_oauth_callback_url", "http://localhost:8000/auth/github/callback")
    client = TestClient(app)

    response = client.get("/auth/github/login")

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "configured"
    assert body["authorize_url"]
    parsed_url = urlparse(body["authorize_url"])
    params = parse_qs(parsed_url.query)
    assert parsed_url.netloc == "github.com"
    assert parsed_url.path == "/login/oauth/authorize"
    assert params["client_id"] == ["client-123"]
    assert params["redirect_uri"] == ["http://localhost:8000/auth/github/callback"]
    assert params["scope"] == ["repo read:user user:email"]
    assert params["state"]
    assert "repopilot_oauth_state=" in response.headers["set-cookie"]
    assert "HttpOnly" in response.headers["set-cookie"]


def test_github_oauth_config_save_is_encrypted_and_used(monkeypatch, tmp_path) -> None:
    isolate_runtime_secret_store(monkeypatch, tmp_path)
    enable_dev_header_auth(monkeypatch)
    monkeypatch.setattr(settings, "github_client_id", None)
    monkeypatch.setattr(settings, "github_client_secret", None)
    monkeypatch.setattr(settings, "session_secret_key", "change-me-session-secret")
    client = TestClient(app)
    payload = {
        "github_client_id": "runtime-client",
        "github_client_secret": "runtime-secret-value",
        "github_owner_login": "harshalrane",
        "session_secret_key": "runtime-session-secret-0123456789abcdef0123456789abcdef",
        "github_oauth_callback_url": "http://localhost:8000/auth/github/callback",
        "web_app_url": "http://127.0.0.1:3001",
        "github_api_base_url": "https://api.github.com",
        "github_web_base_url": "https://github.com",
    }

    response = client.post(
        "/settings/github/oauth",
        json=payload,
        headers=authenticated({"X-RepoPilot-Intent": "save-oauth-secrets"}),
    )

    assert response.status_code == 200
    body = response.json()
    assert all(field["configured"] for field in body["fields"])
    assert "runtime-secret-value" not in response.text
    store_text = (tmp_path / "runtime-secrets.json").read_text(encoding="utf-8")
    assert "runtime-secret-value" not in store_text
    assert "runtime-session-secret" not in store_text
    assert (tmp_path / "runtime-secrets.json").stat().st_mode & 0o077 == 0
    assert (tmp_path / "runtime-secrets.key").stat().st_mode & 0o077 == 0

    login = client.get("/auth/github/login")
    params = parse_qs(urlparse(login.json()["authorize_url"]).query)
    assert params["client_id"] == ["runtime-client"]
    assert params["redirect_uri"] == ["http://localhost:8000/auth/github/callback"]


def test_github_oauth_config_partial_update_preserves_saved_secrets(monkeypatch, tmp_path) -> None:
    isolate_runtime_secret_store(monkeypatch, tmp_path)
    enable_dev_header_auth(monkeypatch)
    runtime_secret_store().save_values(
        {
            "GITHUB_CLIENT_ID": "saved-client",
            "GITHUB_CLIENT_SECRET": "saved-secret-value",
            "SESSION_SECRET_KEY": "saved-session-secret-0123456789abcdef0123456789abcdef",
            "GITHUB_OAUTH_CALLBACK_URL": "http://localhost:8000/auth/github/callback",
            "WEB_APP_URL": "http://127.0.0.1:3001",
            "GITHUB_API_BASE_URL": "https://api.github.com",
            "GITHUB_WEB_BASE_URL": "https://github.com",
        }
    )
    client = TestClient(app)

    response = client.post(
        "/settings/github/oauth",
        json={
            "github_client_id": "",
            "github_client_secret": "",
            "github_owner_login": "HarshalRane04",
            "session_secret_key": "",
            "github_oauth_callback_url": "",
            "web_app_url": "",
            "github_api_base_url": "",
            "github_web_base_url": "",
        },
        headers=authenticated({"X-RepoPilot-Intent": "save-oauth-secrets"}),
    )

    assert response.status_code == 200
    saved = runtime_secret_store().load_values()
    assert saved["GITHUB_CLIENT_ID"] == "saved-client"
    assert saved["GITHUB_CLIENT_SECRET"] == "saved-secret-value"
    assert saved["SESSION_SECRET_KEY"].startswith("saved-session-secret-")
    assert saved["REPOPILOT_GITHUB_OWNER_LOGIN"] == "HarshalRane04"


def test_github_oauth_config_save_requires_intent_header(monkeypatch, tmp_path) -> None:
    isolate_runtime_secret_store(monkeypatch, tmp_path)
    enable_dev_header_auth(monkeypatch)
    client = TestClient(app)

    response = client.post(
        "/settings/github/oauth",
        json={
            "github_client_id": "runtime-client",
            "github_client_secret": "runtime-secret-value",
            "github_owner_login": "harshalrane",
            "session_secret_key": "runtime-session-secret-0123456789abcdef0123456789abcdef",
            "github_oauth_callback_url": "http://localhost:8000/auth/github/callback",
            "web_app_url": "http://127.0.0.1:3001",
        },
        headers=authenticated(),
    )

    assert response.status_code == 400
    assert not (tmp_path / "runtime-secrets.json").exists()


def test_github_app_config_save_is_encrypted_and_marks_unverified(monkeypatch, tmp_path, dummy_pem) -> None:
    isolate_runtime_secret_store(monkeypatch, tmp_path)
    enable_dev_header_auth(monkeypatch)
    monkeypatch.setattr(settings, "github_app_id", None)
    monkeypatch.setattr(settings, "github_private_key", None)
    monkeypatch.setattr(settings, "github_private_key_path", None)
    monkeypatch.setattr(settings, "github_installation_id", None)
    client = TestClient(app)

    response = client.post(
        "/settings/github/app",
        json={
            "github_webhook_secret": "runtime-webhook-secret-0123456789",
            "github_app_id": "12345",
            "github_app_slug": "repopilot-demo",
            "github_private_key": dummy_pem().replace("\n", "\\n"),
            "github_installation_id": "67890",
        },
        headers=authenticated({"X-RepoPilot-Intent": "save-github-app-secrets"}),
    )

    assert response.status_code == 200
    body = response.json()
    configured_fields = {field["name"] for field in body["fields"] if field["configured"]}
    assert {"GITHUB_WEBHOOK_SECRET", "GITHUB_APP_ID", "GITHUB_APP_PRIVATE_KEY", "GITHUB_INSTALLATION_ID"} <= configured_fields
    assert "runtime-webhook-secret" not in response.text
    assert "BEGIN PRIVATE KEY" not in response.text
    store_text = (tmp_path / "runtime-secrets.json").read_text(encoding="utf-8")
    assert "runtime-webhook-secret" not in store_text
    assert "BEGIN PRIVATE KEY" not in store_text

    readiness = client.get("/settings/readiness", headers=authenticated()).json()
    app_gate = next(item for item in readiness["integrations"] if item["name"] == "GitHub App installation credentials")
    assert app_gate["state"] == "unverified"
    assert readiness["github_mode"] == "credentials_unverified"


def test_github_app_verify_persists_verified_read_only_state(monkeypatch, tmp_path, dummy_pem) -> None:
    isolate_runtime_secret_store(monkeypatch, tmp_path)
    enable_dev_header_auth(monkeypatch)
    client = TestClient(app)
    client.post(
        "/settings/github/app",
        json={
            "github_webhook_secret": "runtime-webhook-secret-0123456789",
            "github_app_id": "12345",
            "github_private_key": dummy_pem().replace("\n", "\\n"),
            "github_installation_id": "67890",
        },
        headers=authenticated({"X-RepoPilot-Intent": "save-github-app-secrets"}),
    )

    async def fake_create_installation_access_token(self, installation_id: str) -> str:
        assert installation_id == "67890"
        return "ghs_runtime_token"

    monkeypatch.setattr(
        "app.api.routes.settings.GitHubAppTokenProvider.create_installation_access_token",
        fake_create_installation_access_token,
    )

    response = client.post("/settings/github/app/verify", headers=authenticated())

    assert response.status_code == 200
    assert response.json()["ok"] is True
    assert "ghs_runtime_token" not in response.text

    readiness = client.get("/settings/readiness", headers=authenticated()).json()
    app_gate = next(item for item in readiness["integrations"] if item["name"] == "GitHub App installation credentials")
    assert app_gate["state"] == "verified"
    assert app_gate["mode"] == "read_only_verified"
    assert readiness["github_mode"] == "read_only_verified"


def test_github_app_config_save_clears_stale_verification_markers(monkeypatch, tmp_path, dummy_pem) -> None:
    isolate_runtime_secret_store(monkeypatch, tmp_path)
    enable_dev_header_auth(monkeypatch)
    runtime_secret_store().save_values(
        {
            "GITHUB_APP_VERIFIED_AT": "2026-06-11T00:00:00+00:00",
            "GITHUB_APP_VERIFIED_INSTALLATION_ID": "old-installation",
            "GITHUB_WRITE_SMOKE_VERIFIED_AT": "2026-06-11T00:05:00+00:00",
        }
    )
    client = TestClient(app)

    response = client.post(
        "/settings/github/app",
        json={
            "github_webhook_secret": "runtime-webhook-secret-0123456789",
            "github_app_id": "12345",
            "github_private_key": dummy_pem().replace("\n", "\\n"),
            "github_installation_id": "67890",
        },
        headers=authenticated({"X-RepoPilot-Intent": "save-github-app-secrets"}),
    )

    assert response.status_code == 200
    values = runtime_secret_store().load_values()
    assert values["GITHUB_APP_VERIFIED_AT"] == ""
    assert values["GITHUB_APP_VERIFIED_INSTALLATION_ID"] == ""
    assert values["GITHUB_WRITE_SMOKE_VERIFIED_AT"] == ""
    readiness = client.get("/settings/readiness", headers=authenticated()).json()
    assert readiness["github_mode"] == "credentials_unverified"


def test_model_catalog_exposes_verified_provider_models(monkeypatch) -> None:
    enable_dev_header_auth(monkeypatch)
    client = TestClient(app)
    from app.services import model_catalog as model_catalog_service

    model_catalog_service._dynamic_model_cache.clear()

    async def fake_fetch_openrouter_models(*, timeout_seconds: int = 10, base_url: str | None = None) -> list[dict[str, object]]:
        assert timeout_seconds >= 5
        assert base_url is None or base_url.startswith("https://")
        return [
            {
                "id": "openrouter/auto",
                "name": "Auto Router",
                "context_window": "2,000,000",
                "capabilities": ("tools",),
                "reasoning_levels": (),
                "is_free": False,
                "pricing": {"prompt": "-1", "completion": "-1"},
            },
            {
                "id": "google/gemma-3-27b-it:free",
                "name": "Gemma 3 27B (Free)",
                "context_window": "131,072",
                "capabilities": ("text",),
                "reasoning_levels": (),
                "is_free": True,
                "pricing": {"prompt": "0", "completion": "0", "request": "0"},
            },
        ]

    monkeypatch.setattr("app.services.model_catalog.fetch_openrouter_models", fake_fetch_openrouter_models)

    response = client.get("/settings/models/catalog", headers=authenticated())

    assert response.status_code == 200
    providers = {provider["id"]: provider for provider in response.json()["providers"]}
    assert "openai" in providers
    assert "anthropic" in providers
    assert "google" in providers
    assert "openrouter" in providers
    assert any(model["id"] == "gpt-5.5" for model in providers["openai"]["models"])
    assert any(model["id"] == "claude-sonnet-4-6" for model in providers["anthropic"]["models"])
    assert any(model["id"] == "gemini-3-pro-preview" for model in providers["google"]["models"])
    openrouter_models = {model["id"]: model for model in providers["openrouter"]["models"]}
    assert openrouter_models["openrouter/auto"]["pricing_currency"] == "USD"
    assert openrouter_models["openrouter/auto"]["pricing_unit"] == "token"
    assert any("high" in model["reasoning_levels"] for model in providers["openai"]["models"])
    assert any(model["id"] == "google/gemma-3-27b-it:free" and model["is_free"] for model in providers["openrouter"]["models"])


def test_model_config_save_is_encrypted_and_updates_readiness(monkeypatch, tmp_path) -> None:
    isolate_runtime_secret_store(monkeypatch, tmp_path)
    enable_dev_header_auth(monkeypatch)
    monkeypatch.setattr(settings, "model_provider", "mock")
    monkeypatch.setattr(settings, "model_name", "mock-planner")
    monkeypatch.setattr(settings, "model_api_key", None)
    monkeypatch.setattr(settings, "model_base_url", None)
    client = TestClient(app)

    response = client.post(
        "/settings/models/config",
        json={
            "provider": "anthropic",
            "model": "claude-sonnet-4-6",
            "model_api_key": "sk-ant-runtime-secret",
            "model_base_url": "https://api.anthropic.com",
            "model_reasoning_level": "high",
        },
        headers=authenticated({"X-RepoPilot-Intent": "save-model-provider"}),
    )

    assert response.status_code == 200
    body = response.json()
    assert body["provider"] == "anthropic"
    assert body["model"] == "claude-sonnet-4-6"
    assert body["status"] == "configured"
    assert body["api_key_configured"] is True
    assert body["configured_api_key_providers"] == ["anthropic"]
    assert body["reasoning_level"] == "high"
    assert "sk-ant-runtime-secret" not in response.text
    store_text = (tmp_path / "runtime-secrets.json").read_text(encoding="utf-8")
    assert "sk-ant-runtime-secret" not in store_text

    readiness = client.get("/settings/readiness", headers=authenticated()).json()
    model_gate = next(item for item in readiness["integrations"] if item["name"] == "LLM model gateway")
    assert model_gate["state"] == "unverified"
    assert model_gate["mode"] == "live_model_unverified"
    assert "claude-sonnet-4-6" in model_gate["detail"]


def test_switching_model_provider_never_reuses_another_providers_key(monkeypatch, tmp_path) -> None:
    isolate_runtime_secret_store(monkeypatch, tmp_path)
    enable_dev_header_auth(monkeypatch)
    runtime_secret_store().save_values(
        {
            "MODEL_PROVIDER": "openrouter",
            "MODEL_NAME": "openrouter/free",
            "MODEL_API_KEY": "sk-openrouter-runtime-secret",
            "MODEL_BASE_URL": "https://openrouter.ai/api/v1",
        }
    )
    observed_keys: list[tuple[str, str | None]] = []

    async def available_models(*, provider_id, api_key=None, **_kwargs):
        observed_keys.append((provider_id, api_key))
        return {
            "anthropic": {"claude-sonnet-4-6"},
            "openrouter": {"openrouter/free"},
        }[provider_id]

    async def selected_model(*, provider_id, model_id, api_key=None, **_kwargs):
        observed_keys.append((provider_id, api_key))
        return {"id": model_id, "reasoning_levels": ()}

    monkeypatch.setattr("app.api.routes.settings.dynamic_model_ids_for_provider", available_models)
    monkeypatch.setattr("app.api.routes.settings.dynamic_model_by_id", selected_model)
    client = TestClient(app)

    switched = client.post(
        "/settings/models/config",
        json={"provider": "anthropic", "model": "claude-sonnet-4-6"},
        headers=authenticated({"X-RepoPilot-Intent": "save-model-provider"}),
    )

    assert switched.status_code == 200
    assert switched.json()["provider"] == "anthropic"
    assert switched.json()["api_key_configured"] is False
    assert switched.json()["configured_api_key_providers"] == ["openrouter"]
    assert switched.json()["status"] == "missing"
    assert any(provider == "anthropic" for provider, _key in observed_keys)
    assert all(key is None for provider, key in observed_keys if provider == "anthropic")
    stored = runtime_secret_store().load_values()
    assert stored["MODEL_API_KEY_PROVIDER"] == "openrouter"
    assert stored["MODEL_API_KEY"] == "sk-openrouter-runtime-secret"

    observed_keys.clear()
    restored = client.post(
        "/settings/models/config",
        json={"provider": "openrouter", "model": "openrouter/free"},
        headers=authenticated({"X-RepoPilot-Intent": "save-model-provider"}),
    )

    assert restored.status_code == 200
    assert restored.json()["api_key_configured"] is True
    assert restored.json()["configured_api_key_providers"] == ["openrouter"]
    assert any(provider == "openrouter" for provider, _key in observed_keys)
    assert all(key == "sk-openrouter-runtime-secret" for provider, key in observed_keys if provider == "openrouter")


def test_model_config_save_clears_stale_verification_markers(monkeypatch, tmp_path) -> None:
    isolate_runtime_secret_store(monkeypatch, tmp_path)
    enable_dev_header_auth(monkeypatch)
    runtime_secret_store().save_values(
        {
            "MODEL_PROVIDER": "openai",
            "MODEL_NAME": "gpt-5.5",
            "MODEL_API_KEY": "sk-old-runtime-secret",
            "MODEL_PROVIDER_VERIFIED_AT": "2026-06-11T00:00:00+00:00",
            "MODEL_PROVIDER_VERIFIED_MODEL": "openai:gpt-5.5",
        }
    )
    client = TestClient(app)

    response = client.post(
        "/settings/models/config",
        json={
            "provider": "openai",
            "model": "gpt-5.5",
            "model_api_key": "sk-new-runtime-secret",
        },
        headers=authenticated({"X-RepoPilot-Intent": "save-model-provider"}),
    )

    assert response.status_code == 200
    assert response.json()["verified"] is False
    values = runtime_secret_store().load_values()
    assert values["MODEL_PROVIDER_VERIFIED_AT"] == ""
    assert values["MODEL_PROVIDER_VERIFIED_MODEL"] == ""
    readiness = client.get("/settings/readiness", headers=authenticated()).json()
    model_gate = next(item for item in readiness["integrations"] if item["name"] == "LLM model gateway")
    assert model_gate["state"] == "unverified"


def test_failed_model_verification_revokes_stale_success(monkeypatch, tmp_path) -> None:
    isolate_runtime_secret_store(monkeypatch, tmp_path)
    enable_dev_header_auth(monkeypatch)
    runtime_secret_store().save_values(
        {
            "MODEL_PROVIDER": "openai",
            "MODEL_NAME": "gpt-5.5",
            "MODEL_API_KEY": "sk-runtime-secret",
            "MODEL_BASE_URL": "https://api.openai.com/v1",
            "MODEL_PROVIDER_VERIFIED_AT": "2026-06-11T00:00:00+00:00",
            "MODEL_PROVIDER_VERIFIED_MODEL": "openai:gpt-5.5",
        }
    )

    async def available_models(**_kwargs):
        return {"gpt-5.5"}

    async def failed_verification(**_kwargs):
        return ModelProviderVerificationResult(
            ok=False,
            provider="openai",
            model="gpt-5.5",
            detail="Provider rejected the API key.",
            checked_at="2026-07-12T08:30:00+00:00",
            latency_ms=12,
        )

    monkeypatch.setattr("app.api.routes.settings.dynamic_model_ids_for_provider", available_models)
    monkeypatch.setattr("app.api.routes.settings.verify_model_provider", failed_verification)
    client = TestClient(app)

    response = client.post("/settings/models/verify", headers=authenticated())

    assert response.status_code == 200
    assert response.json()["ok"] is False
    values = runtime_secret_store().load_values()
    assert values["MODEL_PROVIDER_VERIFIED_AT"] == ""
    assert values["MODEL_PROVIDER_VERIFIED_MODEL"] == ""


def test_model_config_save_rejects_unsupported_reasoning_level(monkeypatch, tmp_path) -> None:
    isolate_runtime_secret_store(monkeypatch, tmp_path)
    enable_dev_header_auth(monkeypatch)
    client = TestClient(app)

    response = client.post(
        "/settings/models/config",
        json={
            "provider": "mistral",
            "model": "codestral-2508",
            "model_api_key": "sk-runtime-secret",
            "model_reasoning_level": "high",
        },
        headers=authenticated({"X-RepoPilot-Intent": "save-model-provider"}),
    )

    assert response.status_code == 422
    assert not (tmp_path / "runtime-secrets.json").exists()


def test_model_config_save_rejects_unknown_model(monkeypatch, tmp_path) -> None:
    isolate_runtime_secret_store(monkeypatch, tmp_path)
    enable_dev_header_auth(monkeypatch)
    client = TestClient(app)

    response = client.post(
        "/settings/models/config",
        json={
            "provider": "openai",
            "model": "gpt-made-up",
            "model_api_key": "sk-runtime-secret",
        },
        headers=authenticated({"X-RepoPilot-Intent": "save-model-provider"}),
    )

    assert response.status_code == 422
    assert not (tmp_path / "runtime-secrets.json").exists()


def test_model_config_save_requires_intent_header(monkeypatch, tmp_path) -> None:
    isolate_runtime_secret_store(monkeypatch, tmp_path)
    enable_dev_header_auth(monkeypatch)
    client = TestClient(app)

    response = client.post(
        "/settings/models/config",
        json={
            "provider": "openai",
            "model": "gpt-5.5",
            "model_api_key": "sk-runtime-secret",
        },
        headers=authenticated(),
    )

    assert response.status_code == 400
    assert not (tmp_path / "runtime-secrets.json").exists()


def test_model_provider_verify_requires_saved_api_key(monkeypatch, tmp_path) -> None:
    isolate_runtime_secret_store(monkeypatch, tmp_path)
    enable_dev_header_auth(monkeypatch)
    monkeypatch.setattr(settings, "model_provider", "openai")
    monkeypatch.setattr(settings, "model_name", "gpt-5.5")
    monkeypatch.setattr(settings, "model_api_key", None)
    client = TestClient(app)

    response = client.post("/settings/models/verify", headers=authenticated())

    assert response.status_code == 409
    assert "API key" in response.text


def test_model_provider_verify_is_rate_limited(monkeypatch, tmp_path) -> None:
    isolate_runtime_secret_store(monkeypatch, tmp_path)
    enable_dev_header_auth(monkeypatch)
    monkeypatch.setattr(settings, "rate_limit_expensive_per_minute", 1)
    monkeypatch.setattr(settings, "rate_limit_window_seconds", 60)
    monkeypatch.setattr(settings, "model_provider", "openai")
    monkeypatch.setattr(settings, "model_name", "gpt-5.5")
    monkeypatch.setattr(settings, "model_api_key", None)
    rate_limiter.clear()
    client = TestClient(app)

    try:
        first = client.post("/settings/models/verify", headers=authenticated())
        second = client.post("/settings/models/verify", headers=authenticated())
    finally:
        rate_limiter.clear()

    assert first.status_code == 409
    assert second.status_code == 429
    assert second.headers["Retry-After"]


def test_model_provider_verify_calls_provider_without_returning_secret(monkeypatch, tmp_path) -> None:
    isolate_runtime_secret_store(monkeypatch, tmp_path)
    enable_dev_header_auth(monkeypatch)
    monkeypatch.setattr(settings, "model_provider", "mock")
    monkeypatch.setattr(settings, "model_name", "mock-planner")
    monkeypatch.setattr(settings, "model_api_key", None)
    monkeypatch.setattr(settings, "model_base_url", None)
    client = TestClient(app)
    client.post(
        "/settings/models/config",
        json={
            "provider": "openai",
            "model": "gpt-5.5",
            "model_api_key": "sk-runtime-secret",
        },
        headers=authenticated({"X-RepoPilot-Intent": "save-model-provider"}),
    )

    async def fake_verify_model_provider(**kwargs):
        assert kwargs["api_key"] == "sk-runtime-secret"
        return type(
            "Result",
            (),
            {
                "ok": True,
                "checked_at": "2026-05-24T00:00:00+00:00",
                "as_dict": lambda self: {
                    "ok": True,
                    "provider": kwargs["provider"].id,
                    "model": kwargs["model"],
                    "detail": "Provider responded and selected model was present in the model list.",
                    "checked_at": "2026-05-24T00:00:00+00:00",
                    "latency_ms": 12,
                }
            },
        )()

    monkeypatch.setattr("app.api.routes.settings.verify_model_provider", fake_verify_model_provider)

    response = client.post("/settings/models/verify", headers=authenticated())

    assert response.status_code == 200
    assert response.json()["ok"] is True
    assert response.json()["model"] == "gpt-5.5"
    assert "sk-runtime-secret" not in response.text


def test_model_provider_verify_does_not_persist_when_model_is_unconfirmed(monkeypatch, tmp_path) -> None:
    isolate_runtime_secret_store(monkeypatch, tmp_path)
    enable_dev_header_auth(monkeypatch)
    monkeypatch.setattr(settings, "model_provider", "mock")
    monkeypatch.setattr(settings, "model_name", "mock-planner")
    monkeypatch.setattr(settings, "model_api_key", None)
    monkeypatch.setattr(settings, "model_base_url", None)
    client = TestClient(app)
    client.post(
        "/settings/models/config",
        json={
            "provider": "openai",
            "model": "gpt-5.5",
            "model_api_key": "sk-runtime-secret",
        },
        headers=authenticated({"X-RepoPilot-Intent": "save-model-provider"}),
    )

    async def fake_verify_model_provider(**kwargs):
        return type(
            "Result",
            (),
            {
                "ok": False,
                "checked_at": "2026-05-24T00:00:00+00:00",
                "as_dict": lambda self: {
                    "ok": False,
                    "provider": kwargs["provider"].id,
                    "model": kwargs["model"],
                    "detail": "Provider responded; model list did not explicitly include the selected model.",
                    "checked_at": "2026-05-24T00:00:00+00:00",
                    "latency_ms": 12,
                },
            },
        )()

    monkeypatch.setattr("app.api.routes.settings.verify_model_provider", fake_verify_model_provider)

    response = client.post("/settings/models/verify", headers=authenticated())

    assert response.status_code == 200
    assert response.json()["ok"] is False
    values = runtime_secret_store().load_values()
    assert values["MODEL_PROVIDER_VERIFIED_AT"] == ""
    assert values["MODEL_PROVIDER_VERIFIED_MODEL"] == ""


def test_settings_readiness_route_exposes_production_gates(monkeypatch) -> None:
    enable_dev_header_auth(monkeypatch)
    client = TestClient(app)

    response = client.get("/settings/readiness", headers=authenticated())

    assert response.status_code == 200
    body = response.json()
    assert "production_ready" in body
    assert body["local_record_mode"] is True
    assert any(item["name"] == "GitHub App installation credentials" for item in body["integrations"])
    assert any(item["name"] == "Embedding source transfer policy" for item in body["integrations"])


def test_eval_run_requires_admin_or_owner_role(monkeypatch) -> None:
    enable_dev_header_auth(monkeypatch)
    client = TestClient(app)

    response = client.post(
        "/evals/run",
        json={"benchmark_version": "v1-local", "task_count": 1},
        headers=authenticated({"X-RepoPilot-Role": "viewer"}),
    )

    assert response.status_code == 403


def test_webhook_route_rejects_bad_signature() -> None:
    client = TestClient(app)
    body = json.dumps({"zen": "nope"}).encode("utf-8")

    response = client.post(
        "/webhooks/github",
        content=body,
        headers={
            "X-GitHub-Event": "issues",
            "X-GitHub-Delivery": "delivery-1",
            "X-Hub-Signature-256": "sha256=bad",
        },
    )

    assert response.status_code == 401


def test_local_browser_access_is_limited_to_the_workspace(monkeypatch, tmp_path):
    from app.main import create_app

    isolate_runtime_secret_store(monkeypatch, tmp_path)
    enable_dev_header_auth(monkeypatch)
    monkeypatch.setattr(settings, "web_app_url", "http://localhost:3188/")
    client = TestClient(create_app(), base_url="http://127.0.0.1:8000")
    for origin in ("http://localhost:3188", "http://127.0.0.1:3188"):
        response = client.get("/auth/session", headers={"Origin": origin})
        assert response.status_code == 200 and response.headers["access-control-allow-origin"] == origin
    for origin in ("http://localhost:3000", "https://outside.example", "null"):
        response = client.get("/auth/session", headers={"Origin": origin})
        assert "access-control-allow-origin" not in response.headers
        assert client.post("/local/sample", headers={"Origin": origin}).status_code == 403
    assert client.post("/local/sample", headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
    assert client.get("/auth/session", headers={"Host": "outside.example"}).status_code == 400
    assert client.get("/auth/session", headers={"Host": "api:8000"}).status_code == 200


def test_invalid_nested_edit_never_echoes_the_source(monkeypatch, tmp_path):
    isolate_runtime_secret_store(monkeypatch, tmp_path)
    enable_dev_header_auth(monkeypatch)
    client = TestClient(app, base_url="http://localhost:8000")
    response = client.post(f"/plans/{uuid4()}/edits", json={"proposal": {"files": [{"content": "private fixture text"}]}})
    assert response.status_code == 422
    assert "private fixture text" not in response.text
    assert all("input" not in error and "ctx" not in error for error in response.json()["detail"])


def test_source_free_model_probe_requires_intent_and_renews_and_clears_verification(monkeypatch, tmp_path):
    import httpx

    isolate_runtime_secret_store(monkeypatch, tmp_path)
    enable_dev_header_auth(monkeypatch)
    monkeypatch.setattr(settings, "embedding_source_transfer_enabled", False)
    monkeypatch.setattr(settings, "allow_model_fallback", True)
    rate_limiter.clear()
    client = TestClient(app)
    store = runtime_secret_store()
    store.save_values({
        "MODEL_PROVIDER": "openai", "MODEL_NAME": "gpt-5.5", "MODEL_API_KEY": "unit-test-only",
        "MODEL_BASE_URL": "https://api.openai.com/v1", "MODEL_REASONING_LEVEL": "low",
    })
    requests = []

    async def send(client, **kwargs):
        requests.append(kwargs)
        if len(requests) > 1:
            raise httpx.ReadTimeout("private response")
        return httpx.Response(200, json={
            "choices": [{"message": {"content": '{"ready":true}'}}],
            "usage": {"prompt_tokens": 20, "completion_tokens": 11, "total_tokens": 31},
        })

    monkeypatch.setattr("app.services.model_gateway._post_json_with_retries", send)
    path = "/settings/models/test"
    target = {"provider": "openai", "model": "gpt-5.5"}
    headers = authenticated({"X-RepoPilot-Intent": "test-model-completion"})
    assert client.post(path, headers=authenticated(), json=target).status_code == 400
    assert client.post(path, headers=headers, json=dict(target, model="wrong")).status_code == 409
    assert not requests
    response = client.post(path, headers=headers, json=target)
    assert response.status_code == 200
    assert "unit-test-only" not in response.text
    assert requests[0]["url"] == "https://api.openai.com/v1/chat/completions"
    assert requests[0]["max_retries"] == 0
    payload = requests[0]["json_payload"]
    assert payload["reasoning_effort"] == "low" and "temperature" not in payload
    assert payload["max_completion_tokens"] == 1024 and "max_tokens" not in payload
    assert payload["response_format"]["type"] == "json_object"
    assert len(payload["messages"]) == 2 and len(json.dumps(payload)) < 500
    assert store.load_values()["MODEL_COMPLETION_TESTED_AT"] == response.json()["checked_at"]
    failure = client.post(path, headers=headers, json=target)
    assert failure.status_code == 502 and "private response" not in failure.text
    assert not store.load_values()["MODEL_COMPLETION_TESTED_AT"]
    assert len(requests) == 2

    assert client.post("/settings/models/local", headers=authenticated()).status_code == 400
    assert client.post("/settings/models/local", headers=authenticated({"X-RepoPilot-Intent": "use-local-planner"})).status_code == 200
    config = client.get("/settings/models/options", headers=authenticated()).json()["config"]
    assert config["provider"] == "mock" and not config["api_key_configured"]
    assert config["configured_api_key_providers"] == ["openai"]
    assert not config["reasoning_level"] and not config["base_url"] and not config["tested_at"]
    assert store.load_values()["MODEL_API_KEY_PROVIDER"] == "openai"
    rate_limiter.clear()


def test_a_slow_probe_cannot_verify_a_new_configuration(monkeypatch, tmp_path):
    import httpx

    isolate_runtime_secret_store(monkeypatch, tmp_path)
    enable_dev_header_auth(monkeypatch)
    rate_limiter.clear()
    store = runtime_secret_store()
    store.save_values({"MODEL_PROVIDER": "openai", "MODEL_NAME": "gpt-5.5", "MODEL_API_KEY": "unit-test-only"})

    async def send(client, **kwargs):
        store.save_values({"MODEL_API_KEY": "replacement-test"})
        return httpx.Response(200, json={"choices": [{"message": {"content": '{"ready":true}'}}]})

    monkeypatch.setattr("app.services.model_gateway._post_json_with_retries", send)
    result = TestClient(app).post(
        "/settings/models/test", headers=authenticated({"X-RepoPilot-Intent": "test-model-completion"}),
        json={"provider": "openai", "model": "gpt-5.5"},
    )
    assert result.status_code == 409 and "replacement-test" not in result.text
    assert not store.load_values().get("MODEL_COMPLETION_TESTED_AT")
    rate_limiter.clear()


@pytest.mark.parametrize("use_local", [True, False])
def test_forget_key_only_clears_confirmed_saved_revision(monkeypatch, tmp_path, use_local):
    isolate_runtime_secret_store(monkeypatch, tmp_path)
    enable_dev_header_auth(monkeypatch)
    monkeypatch.setattr(settings, "model_api_key", "environment-only-test")
    monkeypatch.setattr(settings, "model_api_key_provider", "openai")
    monkeypatch.setattr(settings, "embedding_source_transfer_enabled", False)
    rate_limiter.clear()
    client = TestClient(app)
    store = runtime_secret_store()
    path = "/settings/models/forget"
    headers = authenticated({"X-RepoPilot-Intent": "forget-model-key"})

    def options():
        response = client.get("/settings/models/options", headers=authenticated())
        assert response.status_code == 200
        for marker in ("first-test", "second-test", "environment-only-test", "unrelated-test"):
            assert marker not in response.text
        return response.json()

    assert options()["saved_key"] is None
    assert client.post(path, headers=headers, json={"provider": "openai", "revision": "fake"}).status_code == 409
    store.save_values({"MODEL_PROVIDER": "openai", "MODEL_API_KEY": "first-test", "MODEL_NAME": "test-model",
                       "MODEL_API_KEY_PROVIDER": "openai", "GITHUB_CLIENT_SECRET": "unrelated-test",
                       "MODEL_PROVIDER_VERIFIED_AT": "2026-04-01", "MODEL_REASONING_LEVEL": "low"})
    if use_local:
        local = authenticated({"X-RepoPilot-Intent": "use-local-planner"})
        assert client.post("/settings/models/local", headers=local).status_code == 200
    first = options()["saved_key"]
    assert first["provider"] == "openai" and set(first) == {"provider", "revision"}
    assert client.post(path, headers=authenticated(), json=first).status_code == 400
    assert client.post(path, headers={**headers, "X-RepoPilot-Role": "viewer"}, json=first).status_code == 403
    assert client.post(path, headers=headers, json=dict(first, provider="anthropic")).status_code == 409
    assert store.load_values()["MODEL_API_KEY"] == "first-test"
    store.save_values({"MODEL_API_KEY": "second-test"})
    assert client.post(path, headers=headers, json=first).status_code == 409
    second = options()["saved_key"]
    monkeypatch.setattr(settings, "embedding_source_transfer_enabled", True)
    assert client.post(path, headers=headers, json=second).status_code == 409
    assert store.load_values()["MODEL_API_KEY"] == "second-test"
    monkeypatch.setattr(settings, "embedding_source_transfer_enabled", False)
    assert client.post(path, headers=headers, json=second).json() == {"provider": "mock"}
    assert client.post(path, headers=headers, json=second).status_code == 409
    values = store.load_values()
    assert values["GITHUB_CLIENT_SECRET"] == "unrelated-test"
    assert not any(values[key] for key in ("MODEL_API_KEY", "MODEL_API_KEY_PROVIDER", "MODEL_PROVIDER_VERIFIED_AT",
                                           "MODEL_REASONING_LEVEL", "MODEL_BASE_URL"))
    result = options()
    assert result["saved_key"] is None
    assert result["config"]["configured_api_key_providers"] == [] and result["config"]["provider"] == "mock"
    rate_limiter.clear()
