from __future__ import annotations

from dataclasses import dataclass
from math import isfinite
from typing import Any


@dataclass(frozen=True)
class ProviderCompletionRequest:
    url: str
    headers: dict[str, str]
    json_payload: dict[str, Any]


def build_completion_request(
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
) -> ProviderCompletionRequest:
    provider = provider_id.strip().lower()
    clean_base_url = base_url.rstrip("/")
    if provider == "anthropic":
        url = f"{clean_base_url}/messages" if clean_base_url.endswith("/v1") else f"{clean_base_url}/v1/messages"
        params: dict[str, Any] = {}
        if reasoning_level:
            params["thinking"] = {"type": "adaptive"}
            if reasoning_level != "adaptive":
                params["output_config"] = {"effort": reasoning_level}
        return ProviderCompletionRequest(
            url=url,
            headers={
                "Accept": "application/json",
                "Content-Type": "application/json",
                "anthropic-version": "2023-06-01",
                "x-api-key": api_key,
            },
            json_payload={
                "model": model,
                "max_tokens": max_tokens,
                "system": system_prompt,
                "messages": [{"role": "user", "content": [{"type": "text", "text": user_prompt}]}],
                **params,
            },
        )
    if provider == "google":
        api_root = clean_base_url if clean_base_url.endswith(("/v1", "/v1beta")) else f"{clean_base_url}/v1beta"
        model_path = model if model.startswith("models/") else f"models/{model}"
        generation_config: dict[str, Any] = {"temperature": temperature, "maxOutputTokens": max_tokens}
        if model.removeprefix("models/").startswith("gemini-3"):
            generation_config.pop("temperature")
            if reasoning_level:
                generation_config["thinkingConfig"] = {"thinkingLevel": reasoning_level.upper()}
        if json_mode:
            generation_config["responseMimeType"] = "application/json"
        payload: dict[str, Any] = {
            "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
            "generationConfig": generation_config,
        }
        if system_prompt:
            payload["systemInstruction"] = {"parts": [{"text": system_prompt}]}
        return ProviderCompletionRequest(
            url=f"{api_root}/{model_path}:generateContent",
            headers={
                "Accept": "application/json",
                "Content-Type": "application/json",
                "x-goog-api-key": api_key,
            },
            json_payload=payload,
        )

    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        "temperature": temperature,
        "max_tokens": max_tokens,
    }
    if json_mode:
        payload["response_format"] = {"type": "json_object"}
    if provider == "openai":
        payload["max_completion_tokens"] = payload.pop("max_tokens")
        if model.startswith(("gpt-5", "gpt-6", "o1", "o3", "o4")):
            payload.pop("temperature")
    if reasoning_level and provider in {"openai", "xai", "perplexity"}:
        payload["reasoning_effort"] = reasoning_level
    return ProviderCompletionRequest(
        url=f"{clean_base_url}/chat" if provider == "cohere" else f"{clean_base_url}/chat/completions",
        headers={"Authorization": f"Bearer {api_key}", "Accept": "application/json", "Content-Type": "application/json"},
        json_payload=payload,
    )


def extract_completion_content(*, provider_id: str, payload: Any) -> str:
    provider = provider_id.strip().lower()
    if provider == "anthropic":
        return _extract_anthropic_content(payload)
    if provider == "google":
        return _extract_google_content(payload)
    if provider == "cohere" and isinstance(payload, dict):
        return _extract_anthropic_content(payload.get("message"))
    return _extract_openai_compatible_content(payload)


def extract_completion_usage(*, provider_id: str, payload: Any) -> dict[str, int]:
    if not isinstance(payload, dict):
        return {"prompt": 0, "completion": 0, "total": 0}
    usage = payload.get("usageMetadata") if provider_id.strip().lower() == "google" else payload.get("usage")
    if not isinstance(usage, dict):
        return {"prompt": 0, "completion": 0, "total": 0}
    if provider_id.strip().lower() == "cohere" and isinstance(usage.get("tokens"), dict):
        usage = usage["tokens"]
    prompt = _non_negative_int(usage.get("prompt_tokens") or usage.get("input_tokens") or usage.get("promptTokenCount"))
    completion = _non_negative_int(
        usage.get("completion_tokens") or usage.get("output_tokens") or usage.get("candidatesTokenCount")
    )
    total = max(_non_negative_int(usage.get("total_tokens") or usage.get("totalTokenCount")), prompt + completion)
    return {"prompt": prompt, "completion": completion, "total": total}


def extract_completion_cost(*, provider_id: str, payload: Any) -> float:
    """Return only an explicit, finite provider-reported request cost.

    RepoPilot deliberately does not estimate price from token counts here because
    pricing and cached-token rules vary by provider and model. OpenAI-compatible
    gateways such as OpenRouter commonly return the charged amount in
    ``usage.cost`` or ``usage.total_cost``. Providers that do not report a cost
    safely fall back to zero.
    """

    return reported_completion_cost(provider_id=provider_id, payload=payload) or 0.0


def reported_completion_cost(*, provider_id: str, payload: Any) -> float | None:
    """Distinguish an explicitly free request from a provider omitting cost."""
    if not isinstance(payload, dict):
        return None
    usage_key = "usageMetadata" if provider_id.strip().lower() == "google" else "usage"
    usage = payload.get(usage_key)
    if not isinstance(usage, dict):
        return None
    for key in ("cost", "total_cost"):
        cost = _non_negative_float(usage.get(key))
        if cost is not None:
            return cost
    return None


def _non_negative_int(value: Any) -> int:
    if isinstance(value, bool) or value is None:
        return 0
    try:
        parsed = int(value)
    except (TypeError, ValueError, OverflowError):
        return 0
    return max(parsed, 0)


def _non_negative_float(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if not isfinite(parsed) or parsed < 0:
        return None
    return parsed


def _extract_openai_compatible_content(payload: Any) -> str:
    if not isinstance(payload, dict):
        return ""
    choices = payload.get("choices")
    if not isinstance(choices, list) or not choices:
        return ""
    first = choices[0]
    if not isinstance(first, dict):
        return ""
    message = first.get("message")
    if isinstance(message, dict):
        content = message.get("content")
        if isinstance(content, str):
            return content
    text = first.get("text")
    return text if isinstance(text, str) else ""


def _extract_anthropic_content(payload: Any) -> str:
    if not isinstance(payload, dict):
        return ""
    content = payload.get("content")
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    parts: list[str] = []
    for block in content:
        if isinstance(block, dict):
            text = block.get("text")
            if isinstance(text, str):
                parts.append(text)
        elif isinstance(block, str):
            parts.append(block)
    return "".join(parts)


def _extract_google_content(payload: Any) -> str:
    if not isinstance(payload, dict):
        return ""
    candidates = payload.get("candidates")
    if not isinstance(candidates, list) or not candidates:
        return ""
    first = candidates[0]
    if not isinstance(first, dict):
        return ""
    content = first.get("content")
    if not isinstance(content, dict):
        return ""
    parts = content.get("parts")
    if not isinstance(parts, list):
        return ""
    output: list[str] = []
    for part in parts:
        if isinstance(part, dict) and not part.get("thought") and isinstance(part.get("text"), str):
            output.append(part["text"])
    return "".join(output)
