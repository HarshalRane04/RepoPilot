from __future__ import annotations

import asyncio
import json
import math
import time
from collections import Counter
from collections.abc import Awaitable, Callable
from typing import Any, TypeVar
from uuid import UUID

import httpx
from pydantic import BaseModel
from repopilot_contracts import EmbeddingResponse, LLMCallMode, LLMResponse, TokenUsage
from repopilot_llm_client import (
    build_completion_request,
    extract_completion_content,
    reported_completion_cost,
    extract_completion_usage,
)
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, settings
from app.db.models import AgentRun, AgentStep, LLMTrace, Plan
from app.services.model_catalog import provider_by_id
from app.services.runtime_secrets import effective_settings
from app.services.security_envelope import BudgetGuard, redact_data, stable_json_hash
from app.services.url_safety import provider_base_url as safe_provider_base_url

StructuredModel = TypeVar("StructuredModel", bound=BaseModel)
TRANSIENT_PROVIDER_STATUSES = {408, 409, 425, 429, 500, 502, 503, 504}
MAX_PROVIDER_RETRIES = 3


class ModelProviderError(RuntimeError):
    """A provider failure safe to show without exposing keys, prompts or vendor responses."""


class RunStopped(RuntimeError):
    """The operator stopped a run while it was awaiting an external operation."""


def execution_model(config: Settings) -> dict[str, str]:
    return {"provider": config.model_provider, "model": config.model_name}


class ModelGateway:
    """Provider-agnostic model gateway with deterministic mock behavior for tests."""

    def __init__(self, *, report_progress: bool = False) -> None:
        self.report_progress = report_progress

    async def test_completion(self, config: Settings) -> LLMResponse:
        """One opt-in, source-free request with the same adapter used for planning."""
        provider = provider_by_id(config.model_provider)
        if provider is None or not config.model_api_key:
            raise ModelProviderError("Save a provider, model and API key before sending a test prompt.")
        system = "Return one JSON object only. Do not add markdown."
        user = 'For this connectivity check, return exactly {"ready": true}.'
        result = await self._complete_live_or_fallback(
            provider_id=provider.id, model=config.model_name, api_key=config.model_api_key,
            base_url=safe_provider_base_url(
                config.model_base_url or provider.default_base_url,
                default_base_url=provider.default_base_url, provider_id=provider.id,
            ),
            prompt_hash=stable_json_hash([system, user]), started=time.perf_counter(),
            system_prompt=system, user_prompt=user, temperature=0.0, max_tokens=1024,
            timeout_seconds=config.model_request_timeout_seconds, max_retries=0, retry_backoff_seconds=0,
            allow_fallback=False, json_mode=True, reasoning_level=config.model_reasoning_level,
        )
        try:
            answer = json.loads(result.content)
        except (ValueError, RecursionError):
            answer = None
        if not isinstance(answer, dict) or answer.get("ready") is not True:
            raise ModelProviderError("The model responded but did not pass the JSON test. Check its output format.")
        return result

    async def complete(
        self,
        db: AsyncSession,
        *,
        run_id: UUID | None,
        agent_name: str,
        system_prompt: str,
        user_prompt: str,
        temperature: float = 0.0,
        max_tokens: int = 2048,
        context_citations: list[str] | None = None,
        json_mode: bool = False,
    ) -> LLMResponse:
        config = effective_settings(settings)
        started = time.perf_counter()
        prompt_payload = {
            "system": system_prompt,
            "user": user_prompt,
            "context_citations": context_citations or [],
        }
        prompt_hash = stable_json_hash(redact_data(prompt_payload))

        if run_id is not None:
            await BudgetGuard().enforce(db, run_id=run_id)

        progress = None
        if self.report_progress and run_id is not None:
            progress = await self._start_step(db, run_id, agent_name, config)

        async def check_retry() -> None:
            if progress is not None:
                current = await db.get(AgentRun, run_id, populate_existing=True)
                await db.commit()
                if current is None or current.state == "CANCELLED":
                    raise RunStopped("Run stopped before provider retry.")

        try:
            response = await self._completion(
                config=config, started=started, prompt_hash=prompt_hash,
                system_prompt=system_prompt, user_prompt=user_prompt, temperature=temperature,
                max_tokens=max_tokens, json_mode=json_mode, check_retry=check_retry,
            )
        except Exception as exc:
            # Keep raw adapter errors and response fragments out of task history.
            expected = isinstance(exc, (ModelProviderError, RunStopped))
            error = str(exc)[:500] if expected else "The model request failed unexpectedly. Check the provider and retry."
            if progress is not None:
                progress.status = "cancelled" if isinstance(exc, RunStopped) else "failed"
                progress.error = error
                progress.latency_ms = _elapsed_ms(started)
                await db.commit()
            if expected:
                raise
            raise ModelProviderError(error) from None

        stopped = False
        if progress is not None:
            # A stop can commit while the model is responding. Keep the usage for
            # that one request without reviving the run or accepting its edits.
            # The state column doubles as the ORM version. Lock the identifier
            # first so a concurrent change can be reloaded without a version check.
            await db.scalar(select(AgentRun.id).where(AgentRun.id == run_id).with_for_update())
            current = await db.get(AgentRun, run_id, populate_existing=True)
            stopped = current is None or current.state == "CANCELLED"
            progress.status = "cancelled" if stopped else "succeeded" if response.mode == LLMCallMode.LIVE else "fallback"
            progress.latency_ms = response.latency_ms

        trace_metadata: dict[str, Any] = {"context_citations": context_citations or []}
        if json_mode:
            trace_metadata["json_mode"] = True
        await self._record_trace(
            db,
            run_id=run_id,
            agent_name=agent_name,
            prompt_hash=prompt_hash,
            response=response,
            provider_id=config.model_provider,
            metadata=trace_metadata,
        )
        if progress is not None:
            await db.commit()
            if stopped:
                raise RunStopped("Run stopped during provider request.")
        return response

    async def _start_step(self, db: AsyncSession, run_id: UUID, agent_name: str, config: Settings) -> AgentStep:
        run = await db.get(AgentRun, run_id, populate_existing=True, with_for_update=True)
        if run is None or run.state == "CANCELLED":
            raise RunStopped("The run was stopped.")
        if run.state != "IMPLEMENT_PATCH":
            raise ModelProviderError("The run is no longer in the implementation stage.")
        plan = await db.get(Plan, run.plan_id) if run.plan_id else None
        expected = plan.plan_json.get("execution_model") if plan else None
        if expected and expected != execution_model(config):
            raise ModelProviderError("The provider or model changed after planning. Revise the plan before retrying.")
        step = AgentStep(
            run_id=run_id, step_name=f"MODEL:{agent_name}", status="running",
            output_json={"provider": config.model_provider, "model": config.model_name},
        )
        db.add(step)
        # Publish the current activity and release row locks before waiting on I/O.
        await db.commit()
        return step

    async def _completion(
        self, *, config: Settings, started: float, prompt_hash: str, system_prompt: str, user_prompt: str,
        temperature: float, max_tokens: int, json_mode: bool, check_retry: Callable[[], Awaitable[None]],
    ) -> LLMResponse:
        provider = provider_by_id(config.model_provider)
        if config.model_provider == "mock":
            response = self._mock_completion(
                model=config.model_name,
                prompt_hash=prompt_hash,
                started=started,
                system_prompt=system_prompt,
                user_prompt=user_prompt,
            )
        elif not config.model_api_key or provider is None:
            if not _model_fallback_allowed(config):
                raise ModelProviderError("Check the active provider and its API key. Model fallback is disabled.")
            response = self._fallback_completion(
                model=config.model_name, prompt_hash=prompt_hash, started=started,
                reason="Provider configuration incomplete.",
            )
        else:
            response = await self._complete_live_or_fallback(
                provider_id=config.model_provider,
                model=config.model_name,
                api_key=config.model_api_key or "",
                base_url=safe_provider_base_url(
                    config.model_base_url or provider.default_base_url,
                    default_base_url=provider.default_base_url,
                    provider_id=provider.id,
                ),
                prompt_hash=prompt_hash,
                started=started,
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                temperature=temperature,
                max_tokens=max_tokens,
                timeout_seconds=config.model_request_timeout_seconds,
                max_retries=config.model_request_max_retries,
                retry_backoff_seconds=config.model_request_retry_backoff_seconds,
                allow_fallback=_model_fallback_allowed(config),
                json_mode=json_mode,
                reasoning_level=config.model_reasoning_level,
                check_retry=check_retry,
            )

        return response

    async def complete_json(
        self,
        db: AsyncSession,
        *,
        run_id: UUID | None,
        agent_name: str,
        system_prompt: str,
        user_prompt: str,
        response_model: type[StructuredModel],
        fallback: Callable[[], StructuredModel] | None = None,
        context_citations: list[str] | None = None,
    ) -> StructuredModel:
        config = effective_settings(settings)
        # Local rules produce the actual typed result. No prompt, repair, model
        # budget or token trace belongs to a computation that never called a model.
        if config.model_provider == "mock" and fallback is not None:
            return fallback()
        can_fallback = fallback is not None and _model_fallback_allowed(config)
        schema_json = json.dumps(response_model.model_json_schema(), sort_keys=True, separators=(",", ":"))
        schema_instruction = (
            "\n\nRequired output JSON Schema (return one JSON object only; do not add markdown):\n"
            f"{schema_json}"
        )
        response = await self.complete(
            db,
            run_id=run_id,
            agent_name=agent_name,
            system_prompt=f"{system_prompt.rstrip()}{schema_instruction}",
            user_prompt=user_prompt,
            context_citations=context_citations,
            json_mode=True,
        )
        if response.mode == LLMCallMode.FALLBACK:
            if can_fallback and fallback is not None:
                return fallback()
            raise ModelProviderError("No model result available. Check the provider and retry.")
        parsed = self._parse_json_response(response.content, response_model=response_model)
        if parsed is not None:
            return parsed

        repair_response = await self.complete(
            db,
            run_id=run_id,
            agent_name=f"{agent_name}.repair",
            system_prompt=(
                "Repair the candidate into one valid JSON object matching the supplied schema. "
                "Preserve supported intent, omit unsupported fields, and add no markdown."
                f"{schema_instruction}"
            ),
            user_prompt=(
                "Original request:\n"
                f"{user_prompt}\n\n"
                "Candidate response to repair:\n"
                f"{response.content}"
            ),
            context_citations=context_citations,
            json_mode=True,
        )
        if repair_response.mode != LLMCallMode.FALLBACK:
            repaired = self._parse_json_response(repair_response.content, response_model=response_model)
            if repaired is not None:
                return repaired

        if can_fallback and fallback is not None:
            return fallback()
        raise ModelProviderError(
            f"The model did not return a valid {response_model.__name__} after one repair. Check the model and retry."
        )

    async def embed(
        self,
        db: AsyncSession,
        *,
        run_id: UUID | None,
        texts: list[str],
        agent_name: str = "embedding",
        allow_live: bool = True,
    ) -> EmbeddingResponse:
        config = effective_settings(settings)
        if run_id is not None:
            await BudgetGuard().enforce(db, run_id=run_id)
        started = time.perf_counter()
        dimensions = max(1, int(config.embedding_dimensions))
        total_tokens = sum(_estimate_tokens(text) for text in texts)
        tokens = TokenUsage(prompt=total_tokens, completion=0, total=total_tokens)
        embedding_provider = provider_by_id(config.embedding_provider)
        live_blocked_by_policy = config.embedding_provider != "mock" and (
            not allow_live or not config.embedding_source_transfer_enabled
        )
        # There is one active key. Never send it to a different embedding service.
        wrong_provider = config.embedding_provider != config.model_provider
        should_mock = (
            config.embedding_provider == "mock" or not config.model_api_key or embedding_provider is None
            or live_blocked_by_policy or wrong_provider
        )
        if should_mock:
            if config.embedding_provider != "mock" and not live_blocked_by_policy and not _model_fallback_allowed(config):
                raise ModelProviderError(
                    "Live embeddings require the active model provider and its API key. "
                    "Select the same provider or disable embedding source transfer."
                )
            response = EmbeddingResponse(
                embeddings=await asyncio.to_thread(self._mock_batch, texts, dimensions),
                provider="mock",
                model="mock-embedding",
                dimensions=dimensions,
                tokens=tokens,
                cost=0.0,
                latency_ms=_elapsed_ms(started),
                mode=LLMCallMode.MOCK if config.embedding_provider == "mock" else LLMCallMode.FALLBACK,
            )
        else:
            response = await self._embed_live_or_fallback(
                provider_id=config.embedding_provider,
                model=config.embedding_model,
                api_key=config.model_api_key,
                base_url=safe_provider_base_url(
                    config.model_base_url or embedding_provider.default_base_url,
                    default_base_url=embedding_provider.default_base_url,
                    provider_id=embedding_provider.id,
                ),
                texts=texts,
                dimensions=dimensions,
                started=started,
                fallback_tokens=tokens,
                timeout_seconds=config.model_request_timeout_seconds,
                max_retries=config.model_request_max_retries,
                retry_backoff_seconds=config.model_request_retry_backoff_seconds,
                allow_fallback=_model_fallback_allowed(config),
            )
        # Repository indexing has no run to attach a trace to. Avoid walking and
        # redacting all the source a second time for an immediately discarded trace.
        if run_id is None:
            return response
        digest = stable_json_hash(redact_data({"texts": texts}))
        await self._record_trace(
            db,
            run_id=run_id,
            agent_name=agent_name,
            prompt_hash=digest,
            response=LLMResponse(
                content=f"{len(texts)} embeddings",
                model=response.model,
                tokens=response.tokens,
                cost=response.cost,
                cost_reported=response.cost_reported,
                latency_ms=response.latency_ms,
                mode=response.mode,
                prompt_hash=digest,
                response_hash=stable_json_hash({"embedding_count": len(texts), "dimensions": dimensions}),
            ),
            provider_id=config.embedding_provider,
            metadata={
                "embedding_dimensions": response.dimensions,
                "embedding_count": len(texts),
                "embedding_mode": response.mode.value,
                "live_embedding_allowed": allow_live,
                "live_embedding_blocked_by_policy": live_blocked_by_policy,
            },
        )
        return response

    async def _embed_live_or_fallback(
        self,
        *,
        provider_id: str,
        model: str,
        api_key: str,
        base_url: str,
        texts: list[str],
        dimensions: int,
        started: float,
        fallback_tokens: TokenUsage,
        timeout_seconds: int,
        max_retries: int,
        retry_backoff_seconds: float,
        allow_fallback: bool = True,
    ) -> EmbeddingResponse:
        openai_compatible = provider_id in {"openai", "mistral", "groq", "xai", "deepseek", "perplexity", "together", "cerebras"}
        try:
            if not openai_compatible:
                raise ValueError("Unsupported embedding adapter")
            async with httpx.AsyncClient(timeout=min(max(timeout_seconds, 5), 60)) as client:
                response = await _post_json_with_retries(
                    client,
                    url=f"{base_url.rstrip('/')}/embeddings",
                    headers={"Authorization": f"Bearer {api_key}", "Accept": "application/json"},
                    json_payload={"model": model, "input": texts},
                    max_retries=max_retries,
                    retry_backoff_seconds=retry_backoff_seconds,
                )
            payload = response.json()
            embeddings = _embedding_batch(payload, count=len(texts), dimensions=dimensions)
        except (httpx.HTTPError, ValueError, OverflowError, RecursionError) as exc:
            if not allow_fallback:
                raise ModelProviderError(_provider_failure("Embedding", exc)) from None
            return EmbeddingResponse(
                embeddings=await asyncio.to_thread(self._mock_batch, texts, dimensions),
                provider="mock",
                model="mock-embedding",
                dimensions=dimensions,
                tokens=fallback_tokens,
                cost=0.0,
                latency_ms=_elapsed_ms(started),
                mode=LLMCallMode.FALLBACK,
            )
        usage = TokenUsage(**extract_completion_usage(provider_id=provider_id, payload=payload))
        cost = reported_completion_cost(provider_id=provider_id, payload=payload)
        return EmbeddingResponse(
            embeddings=embeddings,
            provider=provider_id,
            model=model,
            dimensions=dimensions,
            tokens=usage if usage.total else fallback_tokens,
            cost=cost or 0.0,
            cost_reported=cost is not None,
            latency_ms=_elapsed_ms(started),
            mode=LLMCallMode.LIVE,
        )

    def _mock_completion(
        self,
        *,
        model: str,
        prompt_hash: str,
        started: float,
        system_prompt: str,
        user_prompt: str,
    ) -> LLMResponse:
        lowered = f"{system_prompt}\n{user_prompt}".lower()
        if "json" in lowered:
            content = json.dumps({"summary": "Mock model response.", "items": []})
        else:
            content = "Mock model response."
        return LLMResponse(
            content=content,
            model=model,
            tokens=TokenUsage(prompt=_estimate_tokens(system_prompt) + _estimate_tokens(user_prompt), completion=_estimate_tokens(content), total=_estimate_tokens(system_prompt) + _estimate_tokens(user_prompt) + _estimate_tokens(content)),
            cost=0.0,
            latency_ms=_elapsed_ms(started),
            mode=LLMCallMode.MOCK,
            prompt_hash=prompt_hash,
            response_hash=stable_json_hash(redact_data({"content": content})),
        )

    async def _complete_live_or_fallback(
        self,
        *,
        provider_id: str,
        model: str,
        api_key: str,
        base_url: str,
        prompt_hash: str,
        started: float,
        system_prompt: str,
        user_prompt: str,
        temperature: float,
        max_tokens: int,
        timeout_seconds: int,
        max_retries: int,
        retry_backoff_seconds: float,
        allow_fallback: bool = True,
        json_mode: bool = False,
        reasoning_level: str | None = None,
        check_retry: Callable[[], Awaitable[None]] | None = None,
    ) -> LLMResponse:
        try:
            request = _completion_request(
                provider_id=provider_id,
                model=model,
                api_key=api_key,
                base_url=base_url,
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                temperature=temperature,
                max_tokens=max_tokens,
                json_mode=json_mode,
                reasoning_level=reasoning_level,
            )
            async with httpx.AsyncClient(timeout=min(max(timeout_seconds, 5), 60)) as client:
                response = await _post_json_with_retries(
                    client,
                    url=request["url"],
                    headers=request["headers"],
                    json_payload=request["json_payload"],
                    check_retry=check_retry,
                    max_retries=max_retries,
                    retry_backoff_seconds=retry_backoff_seconds,
                )
            payload = response.json()
            content = _extract_provider_completion_content(provider_id=provider_id, payload=payload)
            if not content.strip() or len(content) > 256_000:
                raise ValueError("No usable text")
        except (httpx.HTTPError, ValueError, RecursionError) as exc:
            if not allow_fallback:
                raise ModelProviderError(_provider_failure("Model", exc)) from None
            return self._fallback_completion(
                model=model, prompt_hash=prompt_hash, started=started, reason="Provider unavailable or invalid response."
            )

        usage = extract_completion_usage(provider_id=provider_id, payload=payload)
        tokens = TokenUsage(prompt=usage["prompt"], completion=usage["completion"], total=usage["total"])
        cost = reported_completion_cost(provider_id=provider_id, payload=payload)
        return LLMResponse(
            content=content,
            model=model,
            tokens=tokens,
            cost=cost or 0.0,
            cost_reported=cost is not None,
            latency_ms=_elapsed_ms(started),
            mode=LLMCallMode.LIVE,
            prompt_hash=prompt_hash,
            response_hash=stable_json_hash(redact_data({"content": content})),
        )

    def _fallback_completion(self, *, model: str, prompt_hash: str, started: float, reason: str) -> LLMResponse:
        content = json.dumps({"summary": "Deterministic fallback response.", "items": [], "fallback_reason": reason})
        return LLMResponse(
            content=content,
            model=model,
            tokens=TokenUsage(),
            cost=0.0,
            latency_ms=_elapsed_ms(started),
            mode=LLMCallMode.FALLBACK,
            prompt_hash=prompt_hash,
            response_hash=stable_json_hash(redact_data({"content": content})),
        )

    def _parse_json_response(self, content: str, *, response_model: type[StructuredModel]) -> StructuredModel | None:
        # Parse one top-level object only. Looking for a valid object at every
        # nested brace can accept a partial tool plan or an example in a refusal.
        start = content.find("{")
        if start == -1 or "[" in content[:start]:
            return None
        try:
            payload, end = json.JSONDecoder().raw_decode(content, start)
            if any(ch in content[end:] for ch in "{}[]"):
                return None
            return response_model.model_validate(payload)
        except (ValueError, RecursionError):
            return None

    def _mock_batch(self, texts: list[str], dimensions: int) -> list[list[float]]:
        return [self._mock_embedding(text, dimensions=dimensions) for text in texts]

    def _mock_embedding(self, text: str, *, dimensions: int) -> list[float]:
        # Normalize occupied buckets only. Do not cache source vocabulary across requests.
        vector = [0.0] * dimensions
        counts: Counter[int] = Counter()
        for word, frequency in Counter(re_split_words(text)).items():
            counts[int(stable_json_hash(word)[:8], 16) % dimensions] += frequency
        norm = sum(value * value for value in counts.values()) ** 0.5 or 1.0
        for bucket, count in counts.items():
            vector[bucket] = round(count / norm, 6)
        return vector

    async def _record_trace(
        self,
        db: AsyncSession,
        *,
        run_id: UUID | None,
        agent_name: str,
        prompt_hash: str,
        response: LLMResponse,
        provider_id: str,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        if run_id is None:
            return
        details = redact_data(metadata or {})
        if response.mode == LLMCallMode.LIVE:
            details.update({
                "cost_reported": response.cost_reported if response.cost_reported is not None else response.cost > 0,
                "usage_in": response.tokens.prompt, "usage_out": response.tokens.completion,
            })
        db.add(
            LLMTrace(
                agent_run_id=run_id,
                agent_name=agent_name,
                prompt_hash=prompt_hash,
                response_hash=response.response_hash,
                provider=provider_id,
                model=response.model,
                mode=response.mode.value,
                tokens=response.tokens.total,
                cost=response.cost,
                latency_ms=response.latency_ms,
                metadata_json=details,
            )
        )
        run = await db.get(AgentRun, run_id)
        if run is not None:
            run.total_tokens = int(run.total_tokens or 0) + response.tokens.total
            run.total_cost = float(run.total_cost or 0.0) + response.cost
        await db.flush()


def re_split_words(text: str) -> list[str]:
    cleaned = "".join(char.lower() if char.isalnum() or char == "_" else " " for char in text)
    return cleaned.split()


def _model_fallback_allowed(config: Any) -> bool:
    return bool(config.allow_model_fallback)


def _provider_failure(kind: str, exc: Exception) -> str:
    if isinstance(exc, httpx.HTTPStatusError):
        status = exc.response.status_code
        if status in {401, 403}:
            problem = "access denied. Check the key and model permissions"
        elif status == 429:
            problem = "rate limit reached. Wait and retry"
        else:
            problem = f"provider returned HTTP {status}. Check the selected model"
    elif isinstance(exc, httpx.TimeoutException):
        problem = "provider timed out. Retry or check its timeout"
    elif isinstance(exc, httpx.HTTPError):
        problem = "provider unreachable. Check connectivity"
    else:
        problem = "provider returned an invalid response. Check the configured model"
    return f"{kind} call failed, {problem}. Automatic model fallback is disabled."


def _embedding_batch(payload: Any, *, count: int, dimensions: int) -> list[list[float]]:
    """Reassemble indexed responses without ever mixing simulated and live vectors."""
    rows = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(rows, list) or len(rows) != count:
        raise ValueError("Incomplete embedding batch")
    indexed = any(isinstance(row, dict) and "index" in row for row in rows)
    vectors: dict[int, list[float]] = {}
    width: int | None = None
    for position, row in enumerate(rows):
        if not isinstance(row, dict):
            raise ValueError("Invalid embedding result")
        index = row.get("index") if indexed else position
        if type(index) is not int or not 0 <= index < count or index in vectors:
            raise ValueError("Invalid embedding index")
        raw = row.get("embedding")
        if not isinstance(raw, list) or not raw or (width is not None and len(raw) != width):
            raise ValueError("Inconsistent embedding dimensions")
        width = len(raw)
        if any(type(item) not in (float, int) or not math.isfinite(item) for item in raw):
            raise ValueError("Invalid embedding value")
        vector = _normalize_embedding(raw, dimensions=dimensions)
        if not any(vector):
            raise ValueError("Empty embedding")
        vectors[index] = vector
    return [vectors[index] for index in range(count)]


async def _post_json_with_retries(
    client: Any,
    *,
    url: str,
    headers: dict[str, str],
    json_payload: dict[str, Any],
    max_retries: int,
    retry_backoff_seconds: float,
    check_retry: Callable[[], Awaitable[None]] | None = None,
) -> httpx.Response:
    attempts = _bounded_retry_count(max_retries) + 1
    last_error: httpx.HTTPError | None = None
    for attempt in range(attempts):
        if attempt and check_retry:
            await check_retry()
        try:
            response = await client.post(url, headers=headers, json=json_payload)
            if response.status_code in TRANSIENT_PROVIDER_STATUSES and attempt < attempts - 1:
                await _sleep_before_retry(retry_backoff_seconds, attempt)
                continue
            response.raise_for_status()
            return response
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            last_error = exc
            if attempt >= attempts - 1:
                raise
            await _sleep_before_retry(retry_backoff_seconds, attempt)
    if last_error is not None:
        raise last_error
    raise RuntimeError("provider request retry loop exited without a response")


def _bounded_retry_count(max_retries: int) -> int:
    return min(max(int(max_retries), 0), MAX_PROVIDER_RETRIES)


async def _sleep_before_retry(retry_backoff_seconds: float, attempt: int) -> None:
    delay = max(float(retry_backoff_seconds), 0.0) * (2**attempt)
    if delay > 0:
        await asyncio.sleep(min(delay, 5.0))


def _estimate_tokens(text: str) -> int:
    return max(1, len(text) // 4) if text else 0


def _elapsed_ms(started: float) -> int:
    return max(0, round((time.perf_counter() - started) * 1000))


def _completion_request(
    *,
    provider_id: str,
    model: str,
    api_key: str,
    base_url: str,
    system_prompt: str,
    user_prompt: str,
    temperature: float,
    max_tokens: int,
    json_mode: bool = False,
    reasoning_level: str | None = None,
) -> dict[str, Any]:
    request = build_completion_request(
        provider_id=provider_id,
        model=model,
        api_key=api_key,
        base_url=base_url,
        system_prompt=system_prompt,
        user_prompt=user_prompt,
        temperature=temperature,
        max_tokens=max_tokens,
        json_mode=json_mode,
        reasoning_level=reasoning_level,
    )
    return {"url": request.url, "headers": request.headers, "json_payload": request.json_payload}


def _normalize_embedding(value: Any, *, dimensions: int) -> list[float]:
    if not isinstance(value, list):
        return [0.0] * dimensions
    vector = [float(item) if isinstance(item, (int, float)) else 0.0 for item in value[:dimensions]]
    if len(vector) < dimensions:
        vector.extend([0.0] * (dimensions - len(vector)))
    norm = math.hypot(*vector)
    if norm == 0:
        return vector
    return [round(item / norm, 6) for item in vector]


def _extract_openai_compatible_content(payload: Any) -> str:
    return extract_completion_content(provider_id="openai", payload=payload)


def _extract_provider_completion_content(*, provider_id: str, payload: Any) -> str:
    return extract_completion_content(provider_id=provider_id, payload=payload)
