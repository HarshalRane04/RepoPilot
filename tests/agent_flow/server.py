"""Isolated provider contract for disposable Compose tests. Never installed by the runtime."""

import asyncio
import json
import os

import httpx

from app.main import app
from app.services import model_gateway
from app.services.runtime_secrets import effective_settings
from app.worker.celery_app import celery_app as celery_app

config = effective_settings()
if (
    os.getenv("REPOPILOT_SCRIPTED_TRANSPORT") != "test-only"
    or config.environment != "local"
    or config.model_provider != "openai"
    or config.model_api_key != "scripted-model-fixture"
    or config.github_writes_enabled
    or config.embedding_source_transfer_enabled
    or config.allow_model_fallback
):
    raise RuntimeError("This fixture requires a disposable local project with no live credentials or source transfer.")


@app.get("/_test/transport")
def identity():
    return {"transport": "scripted-agent-flow"}


class ScriptedHTTP:
    """Substitute only the model HTTP transport. The broker and sandbox remain real."""

    def __getattr__(self, name):
        return getattr(httpx, name)

    def AsyncClient(self, **kwargs):
        return httpx.AsyncClient(transport=httpx.MockTransport(self.respond), **kwargs)

    async def respond(self, request):
        assert request.url == "https://api.openai.com/v1/chat/completions"
        assert request.headers["Authorization"] == "Bearer scripted-model-fixture"
        data = json.loads(request.content)
        assert data["response_format"] == {"type": "json_object"}
        assert "max_completion_tokens" in data and "temperature" not in data
        raw = data["messages"][-1]["content"]
        system = data["messages"][0]["content"]
        if "simulated outage" in raw:
            return httpx.Response(403, json={"error": "private fixture response"})
        if "connectivity check" in raw:
            result = {"ready": True}
        else:
            result = await self.generate(system, raw)
        return httpx.Response(200, json={
            "model": "gpt-5.5", "choices": [{"message": {"content": json.dumps(result)}}],
            "usage": {"prompt_tokens": 160, "completion_tokens": 20, "total_tokens": 180, "cost": 0.002},
        })

    async def generate(self, system, raw):
        body = json.loads(raw)
        if "triage agent" in system:
            return {
                **body["deterministic_hint"], "recommended_action": "plan", "complexity": "low",
                "issue_type": "bug", "confidence": 0.94,
                "acceptance_criteria": ["Full pages add no trailing page.", "Empty input gives zero."],
            }
        if "planning agent" in system:
            assert any("page_count" in str(c) for c in body["repository_context"]["chunks"])
            return {
                **body["deterministic_plan"], "summary": "Round up only if a page is partially full.",
                "files_to_inspect": ["pagination.py", "test_pagination.py"], "files_to_modify": ["pagination.py"],
                "commands_to_run": ["pytest"], "tests_to_add": [], "risk_notes": ["Check exact multiples."],
                "intended_changes": ["Use ceiling division for the number of pages."],
                "validation_strategy": ["Run pytest against existing edge cases."],
            }
        if "bounded code explorer" in system:
            if "delayed" in raw:
                await asyncio.sleep(4)
            assert "pagination.py" in raw
            if body["round"] == 1:
                return {"summary": "Inspect edge cases.", "tool_calls": [
                    {"tool_name": "repo.read_file", "arguments": {"path": "test_pagination.py"}},
                ]}
            return {"summary": "Checked page boundaries.", "ready_to_write": True}
        if "implementation agent" in system:
            if "delayed" in raw:
                await asyncio.sleep(4)
            assert "workspace.apply_patch" not in raw
            if body["attempt"] == 1:
                assert "5|    return total // size + 1" in raw
            else:
                assert "bad change" in raw and body["attempt"] == 2
                assert "5|    return total - size" in raw
                assert body["previous_validation"]["status"] == "failed"
            return {"summary": "Use integer ceiling division.", "edits": [{
                "path": "test_pagination.py" if "outside scope" in raw else "pagination.py",
                "start_line": 5, "end_line": 5,
                "replacement": "    return total - size" if "bad change" in raw else "    return (total + size - 1) // size",
            }]}
        raise AssertionError("Unexpected model request")


model_gateway.httpx = ScriptedHTTP()
