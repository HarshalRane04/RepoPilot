from __future__ import annotations

import asyncio
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from pydantic import BaseModel
from repopilot_contracts import LLMCallMode, LLMResponse, TokenUsage
from repopilot_llm_client import extract_completion_cost, reported_completion_cost, provider_catalog as package_provider_catalog

from app.core.config import settings
from app.db.models import AgentRun, LLMTrace
from app.services.model_catalog import provider_catalog
from app.services.model_gateway import (
    ModelGateway,
    _bounded_retry_count,
    _completion_request,
    _extract_provider_completion_content,
    _normalize_embedding,
    _post_json_with_retries,
)
from app.services.security_envelope import BudgetExceeded


class GatewayPayload(BaseModel):
    summary: str
    items: list[str]


class FakeGatewayDb:
    def __init__(self, run: AgentRun) -> None:
        self.run = run
        self.added: list[object] = []
        self.flushes = 0
        self.execute_calls = 0

    async def get(self, model, item_id):
        if model is AgentRun and item_id == self.run.id:
            return self.run
        return None

    async def scalar(self, _statement):
        return 0

    async def execute(self, _statement):
        self.execute_calls += 1
        return SimpleNamespace(one=lambda: (0, 0, 0.0))

    def add(self, item: object) -> None:
        self.added.append(item)

    async def flush(self) -> None:
        self.flushes += 1


class FakeRetryResponse:
    def __init__(self, status_code: int) -> None:
        self.status_code = status_code

    def json(self) -> dict[str, object]:
        return {"ok": True}

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            request = httpx.Request("POST", "https://provider.example.test")
            response = httpx.Response(self.status_code, request=request)
            raise httpx.HTTPStatusError("provider error", request=request, response=response)


class FakeProviderResponse:
    def __init__(self, payload: dict[str, object]) -> None:
        self.payload = payload
        self.status_code = 200

    def json(self) -> dict[str, object]:
        return self.payload


class FakeRetryClient:
    def __init__(self, statuses: list[int]) -> None:
        self.statuses = statuses
        self.calls = 0

    async def post(self, *_args, **_kwargs) -> FakeRetryResponse:
        status = self.statuses[min(self.calls, len(self.statuses) - 1)]
        self.calls += 1
        return FakeRetryResponse(status)


def test_api_model_catalog_reexports_llm_client_package() -> None:
    assert provider_catalog() == package_provider_catalog()


def configure_mock_model(monkeypatch) -> None:
    monkeypatch.setattr(settings, "model_provider", "mock")
    monkeypatch.setattr(settings, "model_name", "mock-planner")
    monkeypatch.setattr(settings, "model_api_key", None)
    monkeypatch.setattr(settings, "embedding_provider", "mock")
    monkeypatch.setattr(settings, "embedding_model", "mock-embedding")
    monkeypatch.setattr(settings, "embedding_dimensions", 16)
    monkeypatch.setattr(settings, "embedding_source_transfer_enabled", False)
    monkeypatch.setattr(settings, "max_llm_calls_per_run", 40)
    monkeypatch.setattr(settings, "max_tokens_per_run", 250_000)
    monkeypatch.setattr(settings, "max_cost_per_run", 5.0)


def test_model_gateway_mock_completion_records_trace(monkeypatch) -> None:
    configure_mock_model(monkeypatch)
    run = AgentRun(id=uuid4(), state="WAIT_FOR_APPROVAL", total_tokens=0, total_cost=0.0)
    db = FakeGatewayDb(run)

    response = asyncio.run(
        ModelGateway().complete(
            db,
            run_id=run.id,
            agent_name="planning",
            system_prompt="Return JSON.",
            user_prompt="Plan a docs update.",
        )
    )

    assert response.mode == LLMCallMode.MOCK
    assert response.prompt_hash
    assert response.response_hash
    assert run.total_tokens == response.tokens.total
    trace = next(item for item in db.added if isinstance(item, LLMTrace) and item.agent_name == "planning")
    assert trace.provider == "mock"
    assert trace.mode == "mock"
    assert trace.response_hash == response.response_hash
    assert trace.metadata_json == {"context_citations": []}
    assert db.flushes == 1
    assert db.execute_calls == 1


def test_model_gateway_complete_json_validates_schema(monkeypatch) -> None:
    configure_mock_model(monkeypatch)
    run = AgentRun(id=uuid4(), state="WAIT_FOR_APPROVAL", total_tokens=0, total_cost=0.0)
    db = FakeGatewayDb(run)

    result = asyncio.run(
        ModelGateway().complete_json(
            db,
            run_id=run.id,
            agent_name="triage",
            system_prompt="Return JSON.",
            user_prompt="Return a summary and items array.",
            response_model=GatewayPayload,
        )
    )

    assert result.summary == "Mock model response."
    assert result.items == []
    traces = [item for item in db.added if isinstance(item, LLMTrace)]
    assert traces
    assert all(trace.metadata_json["json_mode"] is True for trace in traces)


def test_model_gateway_complete_json_supplies_schema_and_accepts_fenced_json(monkeypatch) -> None:
    gateway = ModelGateway()
    calls: list[dict[str, object]] = []

    async def scripted_complete(_db, **kwargs) -> LLMResponse:
        calls.append(kwargs)
        return LLMResponse(
            content='```json\n{"summary":"Focused","items":["edit"]}\n```',
            model="scripted",
        )

    monkeypatch.setattr(gateway, "complete", scripted_complete)
    result = asyncio.run(
        gateway.complete_json(
            object(),
            run_id=None,
            agent_name="implementation_agent",
            system_prompt="Return a tool plan.",
            user_prompt="Make the smallest change.",
            response_model=GatewayPayload,
        )
    )

    assert result == GatewayPayload(summary="Focused", items=["edit"])
    assert len(calls) == 1
    assert "Required output JSON Schema" in str(calls[0]["system_prompt"])
    assert '"summary"' in str(calls[0]["system_prompt"])
    assert calls[0]["json_mode"] is True


def test_model_gateway_repair_receives_schema_and_recovers_embedded_json(monkeypatch) -> None:
    gateway = ModelGateway()
    calls: list[dict[str, object]] = []
    responses = iter(
        [
            LLMResponse(content="I cannot format that yet.", model="scripted"),
            LLMResponse(content='Repaired: {"summary":"Recovered","items":[]}', model="scripted"),
        ]
    )

    async def scripted_complete(_db, **kwargs) -> LLMResponse:
        calls.append(kwargs)
        return next(responses)

    monkeypatch.setattr(gateway, "complete", scripted_complete)
    result = asyncio.run(
        gateway.complete_json(
            object(),
            run_id=None,
            agent_name="implementation_agent",
            system_prompt="Return a tool plan.",
            user_prompt="Make the smallest change.",
            response_model=GatewayPayload,
        )
    )

    assert result.summary == "Recovered"
    assert len(calls) == 2
    assert "Required output JSON Schema" in str(calls[1]["system_prompt"])
    assert "Original request" in str(calls[1]["user_prompt"])
    assert "Make the smallest change." in str(calls[1]["user_prompt"])
    assert "Candidate response to repair" in str(calls[1]["user_prompt"])


def test_model_gateway_mock_embeddings_are_deterministic(monkeypatch) -> None:
    configure_mock_model(monkeypatch)
    run = AgentRun(id=uuid4(), state="RETRIEVE_CONTEXT", total_tokens=0, total_cost=0.0)
    db = FakeGatewayDb(run)

    first = asyncio.run(ModelGateway().embed(db, run_id=run.id, texts=["dashboard pagination bug"]))
    second = asyncio.run(ModelGateway().embed(db, run_id=run.id, texts=["dashboard pagination bug"]))

    assert first.mode == LLMCallMode.MOCK
    assert first.dimensions == 16
    assert first.embeddings == second.embeddings
    trace = next(item for item in db.added if isinstance(item, LLMTrace) and item.agent_name == "embedding")
    assert trace.provider == "mock"
    assert trace.mode == "mock"
    assert trace.response_hash
    assert trace.metadata_json == {
        "embedding_count": 1,
        "embedding_dimensions": 16,
        "embedding_mode": "mock",
        "live_embedding_allowed": True,
        "live_embedding_blocked_by_policy": False,
    }


def test_model_gateway_uses_local_embeddings_when_live_source_transfer_is_not_allowed(monkeypatch) -> None:
    monkeypatch.setattr(settings, "embedding_provider", "openai")
    monkeypatch.setattr(settings, "embedding_model", "text-embedding-3-small")
    monkeypatch.setattr(settings, "embedding_dimensions", 8)
    monkeypatch.setattr(settings, "model_api_key", "sk-test")
    monkeypatch.setattr(settings, "model_base_url", "https://api.openai.com/v1")
    monkeypatch.setattr(settings, "allow_model_fallback", False)
    monkeypatch.setattr(settings, "embedding_source_transfer_enabled", False)
    run = AgentRun(id=uuid4(), state="RETRIEVE_CONTEXT", total_tokens=0, total_cost=0.0)
    db = FakeGatewayDb(run)

    response = asyncio.run(ModelGateway().embed(db, run_id=run.id, texts=["secret source"], allow_live=False))

    assert response.mode == LLMCallMode.FALLBACK
    assert response.provider == "mock"
    assert response.model == "mock-embedding"
    assert response.dimensions == 8
    trace = next(item for item in db.added if isinstance(item, LLMTrace) and item.agent_name == "embedding")
    assert trace.provider == "openai"
    assert trace.mode == "fallback"
    assert trace.metadata_json["live_embedding_allowed"] is False
    assert trace.metadata_json["live_embedding_blocked_by_policy"] is True


def test_model_gateway_normalizes_live_embedding_dimensions() -> None:
    vector = _normalize_embedding([3, 4, 0, 99], dimensions=3)

    assert vector == [0.6, 0.8, 0.0]
    assert _normalize_embedding([1], dimensions=3) == [1.0, 0.0, 0.0]


def test_model_gateway_builds_anthropic_messages_request() -> None:
    request = _completion_request(
        provider_id="anthropic",
        model="claude-sonnet-4-6",
        api_key="sk-test",
        base_url="https://api.anthropic.com",
        system_prompt="Return JSON.",
        user_prompt="Plan a focused patch.",
        temperature=0.1,
        max_tokens=512,
    )

    assert request["url"] == "https://api.anthropic.com/v1/messages"
    assert request["headers"]["x-api-key"] == "sk-test"
    assert request["headers"]["anthropic-version"] == "2023-06-01"
    assert request["json_payload"]["system"] == "Return JSON."
    assert request["json_payload"]["messages"] == [
        {"role": "user", "content": [{"type": "text", "text": "Plan a focused patch."}]}
    ]


def test_model_gateway_builds_gemini_generate_content_request() -> None:
    request = _completion_request(
        provider_id="google",
        model="gemini-2.5-pro",
        api_key="gemini-test",
        base_url="https://generativelanguage.googleapis.com",
        system_prompt="Return JSON.",
        user_prompt="Plan a focused patch.",
        temperature=0.2,
        max_tokens=768,
    )

    assert request["url"] == "https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-pro:generateContent"
    assert request["headers"]["x-goog-api-key"] == "gemini-test"
    assert request["json_payload"]["systemInstruction"] == {"parts": [{"text": "Return JSON."}]}
    assert request["json_payload"]["contents"] == [{"role": "user", "parts": [{"text": "Plan a focused patch."}]}]
    assert request["json_payload"]["generationConfig"] == {"temperature": 0.2, "maxOutputTokens": 768}


def test_model_gateway_requests_native_json_modes() -> None:
    openai_request = _completion_request(
        provider_id="openai",
        model="gpt-5.5",
        api_key="sk-test",
        base_url="https://api.openai.com/v1",
        system_prompt="Return JSON.",
        user_prompt="Plan a patch.",
        temperature=0.0,
        max_tokens=512,
        json_mode=True,
    )
    google_request = _completion_request(
        provider_id="google",
        model="gemini-2.5-pro",
        api_key="gemini-test",
        base_url="https://generativelanguage.googleapis.com",
        system_prompt="Return JSON.",
        user_prompt="Plan a patch.",
        temperature=0.0,
        max_tokens=512,
        json_mode=True,
    )

    assert openai_request["json_payload"]["response_format"] == {"type": "json_object"}
    assert google_request["json_payload"]["generationConfig"]["responseMimeType"] == "application/json"


def test_provider_reported_cost_is_bounded_and_explicit() -> None:
    assert extract_completion_cost(provider_id="openrouter", payload={"usage": {"cost": "0.0125"}}) == 0.0125
    assert extract_completion_cost(provider_id="openrouter", payload={"usage": {"cost": -1}}) == 0.0
    assert extract_completion_cost(provider_id="openrouter", payload={"usage": {"cost": "nan"}}) == 0.0


def test_model_gateway_extracts_anthropic_and_gemini_content() -> None:
    assert (
        _extract_provider_completion_content(
            provider_id="anthropic",
            payload={"content": [{"type": "text", "text": "First "}, {"type": "text", "text": "second."}]},
        )
        == "First second."
    )
    assert (
        _extract_provider_completion_content(
            provider_id="google",
            payload={"candidates": [{"content": {"parts": [{"text": "First "}, {"text": "second."}]}}]},
        )
        == "First second."
    )


def test_model_gateway_anthropic_live_completion_uses_native_adapter(monkeypatch) -> None:
    calls: list[dict[str, object]] = []

    async def fake_post_json_with_retries(_client, **kwargs) -> FakeProviderResponse:
        calls.append(kwargs)
        return FakeProviderResponse(
            {
                "content": [{"type": "text", "text": '{"summary":"Claude plan","items":["edit"]}'}],
                "usage": {"input_tokens": 11, "output_tokens": 7},
            }
        )

    monkeypatch.setattr("app.services.model_gateway._post_json_with_retries", fake_post_json_with_retries)

    response = asyncio.run(
        ModelGateway()._complete_live_or_fallback(
            provider_id="anthropic",
            model="claude-sonnet-4-6",
            api_key="sk-test",
            base_url="https://api.anthropic.com",
            prompt_hash="prompt-hash",
            started=0.0,
            system_prompt="Return JSON.",
            user_prompt="Plan a patch.",
            temperature=0.0,
            max_tokens=1024,
            timeout_seconds=10,
            max_retries=0,
            retry_backoff_seconds=0,
        )
    )

    assert calls[0]["url"] == "https://api.anthropic.com/v1/messages"
    assert calls[0]["headers"]["x-api-key"] == "sk-test"
    assert response.mode == LLMCallMode.LIVE
    assert response.content == '{"summary":"Claude plan","items":["edit"]}'
    assert response.tokens.prompt == 11
    assert response.tokens.completion == 7
    assert response.tokens.total == 18


def test_model_gateway_google_live_completion_uses_generate_content(monkeypatch) -> None:
    calls: list[dict[str, object]] = []

    async def fake_post_json_with_retries(_client, **kwargs) -> FakeProviderResponse:
        calls.append(kwargs)
        return FakeProviderResponse(
            {
                "candidates": [{"content": {"parts": [{"text": '{"summary":"Gemini plan","items":["test"]}'}]}}],
                "usageMetadata": {"promptTokenCount": 13, "candidatesTokenCount": 9, "totalTokenCount": 22},
            }
        )

    monkeypatch.setattr("app.services.model_gateway._post_json_with_retries", fake_post_json_with_retries)

    response = asyncio.run(
        ModelGateway()._complete_live_or_fallback(
            provider_id="google",
            model="gemini-2.5-pro",
            api_key="gemini-test",
            base_url="https://generativelanguage.googleapis.com",
            prompt_hash="prompt-hash",
            started=0.0,
            system_prompt="Return JSON.",
            user_prompt="Plan a patch.",
            temperature=0.0,
            max_tokens=1024,
            timeout_seconds=10,
            max_retries=0,
            retry_backoff_seconds=0,
        )
    )

    assert calls[0]["url"] == "https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-pro:generateContent"
    assert calls[0]["headers"]["x-goog-api-key"] == "gemini-test"
    assert response.mode == LLMCallMode.LIVE
    assert response.content == '{"summary":"Gemini plan","items":["test"]}'
    assert response.tokens.prompt == 13
    assert response.tokens.completion == 9
    assert response.tokens.total == 22


def test_provider_retry_helper_retries_transient_status() -> None:
    client = FakeRetryClient([429, 200])

    response = asyncio.run(
        _post_json_with_retries(
            client,
            url="https://provider.example.test/chat/completions",
            headers={},
            json_payload={"model": "mock"},
            max_retries=1,
            retry_backoff_seconds=0,
        )
    )

    assert response.status_code == 200
    assert client.calls == 2


def test_provider_retry_helper_caps_configured_retry_count() -> None:
    client = FakeRetryClient([503, 503, 503, 503, 200])

    with pytest.raises(httpx.HTTPStatusError):
        asyncio.run(
            _post_json_with_retries(
                client,
                url="https://provider.example.test/chat/completions",
                headers={},
                json_payload={"model": "mock"},
                max_retries=99,
                retry_backoff_seconds=0,
            )
        )

    assert _bounded_retry_count(99) == 3
    assert client.calls == 4


def test_model_gateway_blocks_completion_fallback_when_disabled(monkeypatch) -> None:
    async def fake_post_json_with_retries(_client, **_kwargs) -> FakeProviderResponse:
        raise httpx.TransportError("provider unavailable")

    monkeypatch.setattr("app.services.model_gateway._post_json_with_retries", fake_post_json_with_retries)

    with pytest.raises(RuntimeError, match="model fallback is disabled"):
        asyncio.run(
            ModelGateway()._complete_live_or_fallback(
                provider_id="openai",
                model="gpt-5.5",
                api_key="sk-test",
                base_url="https://api.openai.com",
                prompt_hash="prompt-hash",
                started=0.0,
                system_prompt="Return JSON.",
                user_prompt="Plan a patch.",
                temperature=0.0,
                max_tokens=1024,
                timeout_seconds=10,
                max_retries=0,
                retry_backoff_seconds=0,
                allow_fallback=False,
            )
        )


def test_model_gateway_blocks_embedding_fallback_when_disabled(monkeypatch) -> None:
    async def fake_post_json_with_retries(_client, **_kwargs) -> FakeProviderResponse:
        raise httpx.TransportError("provider unavailable")

    monkeypatch.setattr("app.services.model_gateway._post_json_with_retries", fake_post_json_with_retries)

    with pytest.raises(RuntimeError, match="model fallback is disabled"):
        asyncio.run(
            ModelGateway()._embed_live_or_fallback(
                provider_id="openai",
                model="text-embedding-3-small",
                api_key="sk-test",
                base_url="https://api.openai.com",
                texts=["index this"],
                dimensions=4,
                started=0.0,
                timeout_seconds=10,
                max_retries=0,
                retry_backoff_seconds=0,
                fallback_tokens=TokenUsage(prompt=2, completion=0, total=2),
                allow_fallback=False,
            )
        )


def test_model_gateway_enforces_run_budget(monkeypatch) -> None:
    configure_mock_model(monkeypatch)
    monkeypatch.setattr(settings, "max_llm_calls_per_run", 0)
    run = AgentRun(id=uuid4(), state="WAIT_FOR_APPROVAL", total_tokens=0, total_cost=0.0)
    db = FakeGatewayDb(run)

    with pytest.raises(BudgetExceeded):
        asyncio.run(
            ModelGateway().complete(
                db,
                run_id=run.id,
                agent_name="planning",
                system_prompt="Return JSON.",
                user_prompt="Plan a docs update.",
            )
        )


@pytest.mark.parametrize("text", ["", "one two two two ONE", "变量_é_name İ", "abc-123 " * 50])
@pytest.mark.parametrize("dimensions", [1, 3, 1536])
def test_sparse_local_vectors_preserve_original_index_compatibility(text, dimensions):
    from app.services.model_gateway import re_split_words
    from app.services.security_envelope import stable_json_hash

    dense = [0.0] * dimensions
    for word in re_split_words(text):
        dense[int(stable_json_hash(word)[:8], 16) % dimensions] += 1.0
    norm = sum(v * v for v in dense) ** 0.5 or 1.0
    assert ModelGateway()._mock_embedding(text, dimensions=dimensions) == [round(v / norm, 6) for v in dense]


def test_builtin_planner_uses_its_typed_result_without_a_simulated_call(monkeypatch):
    configure_mock_model(monkeypatch)
    run = AgentRun(id=uuid4(), state="TRIAGE_ISSUE", total_tokens=0)
    db = FakeGatewayDb(run)
    result = asyncio.run(ModelGateway().complete_json(
        db, run_id=run.id, agent_name="triage", system_prompt="Triage", user_prompt="issue",
        response_model=GatewayPayload, fallback=lambda: GatewayPayload(summary="Local rules", items=["one"]),
    ))
    assert result.summary == "Local rules"
    assert not db.added and db.execute_calls == 0 and run.total_tokens == 0


def configure_live_model(monkeypatch, *, allow_fallback=False):
    configure_mock_model(monkeypatch)
    for key, value in {
        "environment": "local", "model_provider": "openai", "model_name": "gpt-5.5",
        "model_base_url": "https://api.openai.com/v1", "model_api_key": "test-only",
        "model_api_key_provider": "openai", "allow_model_fallback": allow_fallback,
        "embedding_provider": "openai", "embedding_model": "text-embedding-3-small",
        "embedding_source_transfer_enabled": True, "model_request_max_retries": 0,
    }.items():
        monkeypatch.setattr(settings, key, value)
    monkeypatch.setattr("app.services.model_gateway.effective_settings", lambda config: config)


@pytest.mark.parametrize("allowed", [False, True])
@pytest.mark.parametrize("scenario", ["invalid", "unavailable", "denied", "empty"])
def test_live_failures_respect_local_fallback_setting_and_do_not_repair_network_failures(monkeypatch, allowed, scenario):
    from app.services.model_gateway import ModelProviderError

    configure_live_model(monkeypatch, allow_fallback=allowed)
    calls = []

    async def send(client, **kwargs):
        calls.append(kwargs)
        if scenario == "unavailable":
            raise httpx.TransportError("private response")
        if scenario == "denied":
            req = httpx.Request("POST", "https://example.org")
            raise httpx.HTTPStatusError("private response", request=req, response=httpx.Response(403, request=req))
        content = "private response" if scenario == "invalid" else ""
        return FakeProviderResponse({"choices": [{"message": {"content": content}}]})

    monkeypatch.setattr("app.services.model_gateway._post_json_with_retries", send)
    result = ModelGateway().complete_json(
        object(), run_id=None, agent_name="triage", system_prompt="Triage", user_prompt="issue",
        response_model=GatewayPayload, fallback=lambda: GatewayPayload(summary="Rules", items=[]),
    )
    if allowed:
        assert asyncio.run(result).summary == "Rules"
    else:
        with pytest.raises(ModelProviderError) as info:
            asyncio.run(result)
        assert "private response" not in str(info.value)
        if scenario == "denied":
            assert "access denied" in str(info.value)
    assert len(calls) == (2 if scenario == "invalid" else 1)


def test_structured_output_cannot_recover_a_nested_example_or_partial_tool_plan():
    gateway = ModelGateway()
    valid = '{"summary":"run","items":[]}'
    for text in ['{"error":' + valid + '}', '[' + valid + ']', valid + valid, '{"a":' + valid]:
        assert gateway._parse_json_response(text, response_model=GatewayPayload) is None


@pytest.mark.parametrize("allowed", [False, True])
def test_embedding_api_key_does_not_cross_provider_boundaries(monkeypatch, allowed):
    from app.services.model_gateway import ModelProviderError

    configure_live_model(monkeypatch, allow_fallback=allowed)
    monkeypatch.setattr(settings, "embedding_provider", "mistral")
    monkeypatch.setattr(settings, "model_base_url", None)

    async def fail(*args, **kwargs):
        pytest.fail("unexpected provider request")

    monkeypatch.setattr("app.services.model_gateway._post_json_with_retries", fail)
    query = ModelGateway().embed(object(), run_id=None, texts=["source"])
    if allowed:
        result = asyncio.run(query)
        assert result.provider == "mock" and result.mode == LLMCallMode.FALLBACK
    else:
        with pytest.raises(ModelProviderError, match="same provider"):
            asyncio.run(query)


def test_embedding_policy_is_enforced_inside_gateway_even_for_default_callers(monkeypatch):
    configure_live_model(monkeypatch)
    monkeypatch.setattr(settings, "embedding_source_transfer_enabled", False)

    async def fail(*args, **kwargs):
        pytest.fail("Source transfer is disabled")

    monkeypatch.setattr("app.services.model_gateway._post_json_with_retries", fail)
    response = asyncio.run(ModelGateway().embed(object(), run_id=None, texts=["source"]))
    assert response.provider == "mock" and response.mode == LLMCallMode.FALLBACK


def test_out_of_order_indexed_embeddings_align_with_their_sources(monkeypatch):
    configure_live_model(monkeypatch)

    async def fake(client, **kwargs):
        assert kwargs["json_payload"]["input"] == ["first", "second"]
        return FakeProviderResponse({"data": [
            {"index": 1, "embedding": [0, 1]}, {"index": 0, "embedding": [1, 0]},
        ]})

    monkeypatch.setattr("app.services.model_gateway._post_json_with_retries", fake)
    result = asyncio.run(ModelGateway().embed(object(), run_id=None, texts=["first", "second"]))
    assert result.mode == LLMCallMode.LIVE
    assert [v[:2] for v in result.embeddings] == [[1, 0], [0, 1]]


@pytest.mark.parametrize("second", [
    None, {}, {"embedding": [1, 0]}, {"index": 0, "embedding": [3, 2]},
    {"index": 1, "embedding": ["1", 0]}, {"index": 1, "embedding": [float("inf"), 1]},
    {"index": 1, "embedding": [1, float("nan")]}, {"index": -1, "embedding": [1, 2]},
    {"index": 1, "embedding": [0, 0]}, {"index": 1, "embedding": [1]},
])
def test_corrupt_live_batches_never_mix_with_local_embeddings(monkeypatch, second):
    from app.services.model_gateway import ModelProviderError

    configure_live_model(monkeypatch)

    async def send(client, **kwargs):
        return FakeProviderResponse({"data": [{"index": 0, "embedding": [3, 4]}] + ([second] if second is not None else [])})

    monkeypatch.setattr("app.services.model_gateway._post_json_with_retries", send)
    gateway = ModelGateway()
    texts = ["first", "second"]
    with pytest.raises(ModelProviderError, match="invalid response"):
        asyncio.run(gateway.embed(object(), run_id=None, texts=texts))
    monkeypatch.setattr(settings, "allow_model_fallback", True)
    result = asyncio.run(gateway.embed(object(), run_id=None, texts=texts))
    assert result.provider == "mock" and result.mode == LLMCallMode.FALLBACK
    assert result.embeddings == gateway._mock_batch(texts, settings.embedding_dimensions)


def test_native_provider_options_reach_the_completion_adapter():
    common = {
        "api_key": "fake", "system_prompt": "Return JSON", "user_prompt": "Check", "temperature": 0.0,
        "max_tokens": 1024, "json_mode": True, "reasoning_level": "high",
    }
    anthropic = _completion_request(
        provider_id="anthropic", model="claude-opus-4-7", base_url="https://api.anthropic.com", **common,
    )["json_payload"]
    assert anthropic["thinking"] == {"type": "adaptive"} and "temperature" not in anthropic
    assert anthropic["output_config"] == {"effort": "high"}
    google = _completion_request(
        provider_id="google", model="gemini-3-flash-preview", base_url="https://generativelanguage.googleapis.com", **common,
    )["json_payload"]
    assert google["generationConfig"]["thinkingConfig"]["thinkingLevel"] == "HIGH"
    assert _extract_provider_completion_content(provider_id="google", payload={
        "candidates": [{"content": {"parts": [{"text": "draft", "thought": True}, {"text": "final"}]}}],
    }) == "final"
    cohere = _completion_request(
        provider_id="cohere", model="command-a", base_url="https://api.cohere.com/v2", **common,
    )
    assert cohere["url"] == "https://api.cohere.com/v2/chat"
    assert _extract_provider_completion_content(provider_id="cohere", payload={
        "message": {"content": [{"type": "text", "text": "ok"}]},
    }) == "ok"


@pytest.mark.parametrize("usage,expected", [
    ({}, None), ({"cost": 0}, 0), ({"cost": "0.001"}, 0.001),
    ({"cost": "nan"}, None), ({"cost": -1}, None), ({"total_cost": "0"}, 0),
])
def test_provider_pricing_coverage_is_explicit_for_live_calls(usage, expected):
    charge = reported_completion_cost(provider_id="openai", payload={"usage": usage})
    assert charge == expected
    run = AgentRun(id=uuid4(), state="WAIT_FOR_APPROVAL", total_tokens=0, total_cost=0.0)
    db = FakeGatewayDb(run)
    response = LLMResponse(
        content="test", model="small", tokens=TokenUsage(prompt=120, completion=12, total=132),
        mode=LLMCallMode.LIVE, cost=charge or 0, cost_reported=charge is not None,
    )
    asyncio.run(ModelGateway()._record_trace(
        db, run_id=run.id, agent_name="planning", response=response, prompt_hash="test", provider_id="openai",
    ))
    trace = next(item for item in db.added if isinstance(item, LLMTrace))
    assert trace.metadata_json == {"cost_reported": expected is not None, "usage_in": 120, "usage_out": 12}
    assert run.total_tokens == 132 and run.total_cost == (expected or 0)


def test_unexpected_adapter_failure_closes_progress_without_recording_response(monkeypatch):
    from app.services.model_gateway import ModelProviderError

    configure_mock_model(monkeypatch)
    run = AgentRun(id=uuid4(), state="IMPLEMENT_PATCH", total_tokens=0, total_cost=0.0)
    progress = SimpleNamespace(status="running")
    committed = []
    db = FakeGatewayDb(run)

    async def start(*args):
        return progress

    async def fail(**kwargs):
        raise RuntimeError("private fixture body")

    async def commit():
        committed.append(progress.status)

    db.commit = commit
    gateway = ModelGateway(report_progress=True)
    monkeypatch.setattr(gateway, "_start_step", start)
    monkeypatch.setattr(gateway, "_completion", fail)
    with pytest.raises(ModelProviderError, match="unexpectedly") as failure:
        asyncio.run(gateway.complete(db, run_id=run.id, agent_name="implementation_agent",
                                    system_prompt="test", user_prompt="body"))
    assert committed == ["failed"]
    assert progress.error == str(failure.value) and "private" not in progress.error
    assert progress.latency_ms >= 0
