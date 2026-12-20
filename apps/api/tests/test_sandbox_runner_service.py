from __future__ import annotations

import sys
import time
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import httpx
from repopilot_contracts import SandboxCommandRequest

from app.core.config import settings
from app.services import sandbox as sandbox_service
from services.sandbox_runner import server as runner_server


def test_runner_rejects_workspace_escape_before_execution(monkeypatch, tmp_path: Path) -> None:
    run_id = uuid4()
    workspace_root = tmp_path / "workspaces"
    workspace_root.mkdir()
    (workspace_root / str(run_id)).mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    monkeypatch.setattr(runner_server, "WORKSPACE_ROOT", workspace_root)

    status_code, result = runner_server.execute_request(
        {
            "run_id": str(run_id),
            "workspace_path": str(outside),
            "command": "python -m pytest",
            "timeout_seconds": 10,
        }
    )

    assert status_code == 403
    assert result["status"] == "blocked"
    assert "exactly match" in result["blocked_reason"]


def test_runner_rejects_noncanonical_workspace_spelling(monkeypatch, tmp_path: Path) -> None:
    run_id = uuid4()
    workspace_root = tmp_path / "workspaces"
    workspace = workspace_root / str(run_id)
    workspace.mkdir(parents=True)
    monkeypatch.setattr(runner_server, "WORKSPACE_ROOT", workspace_root)

    status_code, result = runner_server.execute_request(
        {
            "run_id": str(run_id),
            "workspace_path": str(workspace / ".." / str(run_id)),
            "command": "python -m pytest",
            "timeout_seconds": 10,
        }
    )

    assert status_code == 403
    assert "exactly match" in result["blocked_reason"]


def test_runner_rejects_symlinked_workspace(monkeypatch, tmp_path: Path) -> None:
    run_id = uuid4()
    workspace_root = tmp_path / "workspaces"
    workspace_root.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    workspace = workspace_root / str(run_id)
    workspace.symlink_to(outside, target_is_directory=True)
    monkeypatch.setattr(runner_server, "WORKSPACE_ROOT", workspace_root)

    status_code, result = runner_server.execute_request(
        {
            "run_id": str(run_id),
            "workspace_path": str(workspace),
            "command": "python -m pytest",
            "timeout_seconds": 10,
        }
    )

    assert status_code == 403
    assert "non-symlink" in result["blocked_reason"]


def test_runner_rechecks_command_policy(monkeypatch, tmp_path: Path) -> None:
    run_id = uuid4()
    workspace_root = tmp_path / "workspaces"
    workspace_root.mkdir()
    workspace = workspace_root / str(run_id)
    workspace.mkdir()
    monkeypatch.setattr(runner_server, "WORKSPACE_ROOT", workspace_root)

    status_code, result = runner_server.execute_request(
        {
            "run_id": str(run_id),
            "workspace_path": str(workspace),
            "command": "curl https://example.com",
            "timeout_seconds": 10,
        }
    )

    assert status_code == 403
    assert result["status"] == "blocked"
    assert result["blocked_reason"] == "Command is not allowlisted."


def test_runner_kills_timed_out_process_group(tmp_path: Path) -> None:
    started = time.monotonic()

    result = runner_server.run_process(
        command="python -m pytest",
        args=[sys.executable, "-c", "import time; time.sleep(5)"],
        working_directory=tmp_path,
        timeout_seconds=0.1,  # type: ignore[arg-type]
        started=started,
    )

    assert result["status"] == "failed"
    assert result["exit_code"] is None
    assert result["stderr"] == "Command timed out."
    assert time.monotonic() - started < 2


def test_runner_redacts_secret_shaped_output() -> None:
    assert "sk-live-secret-value" not in runner_server.redact("token=sk-live-secret-value-1234567890")
    assert "[REDACTED" in runner_server.redact("token=sk-live-secret-value-1234567890")


def test_runner_executes_inside_bounded_nested_working_directory(monkeypatch, tmp_path: Path) -> None:
    run_id = uuid4()
    workspace_root = tmp_path / "workspaces"
    workspace = workspace_root / str(run_id)
    project = workspace / "apps" / "api"
    project.mkdir(parents=True)
    monkeypatch.setattr(runner_server, "WORKSPACE_ROOT", workspace_root)
    monkeypatch.setattr(
        runner_server,
        "safe_environment",
        lambda: {"PATH": str(Path(sys.executable).parent), "HOME": "/tmp", "TMPDIR": "/tmp"},
    )

    status_code, result = runner_server.execute_request(
        {
            "run_id": str(run_id),
            "workspace_path": str(workspace),
            "working_directory": "apps/api",
            "command": "python -m pytest --version",
            "timeout_seconds": 10,
        }
    )

    assert status_code == 200
    assert result["status"] == "passed"
    assert "pytest" in result["stdout"]


def test_runner_rejects_working_directory_escape(monkeypatch, tmp_path: Path) -> None:
    run_id = uuid4()
    workspace_root = tmp_path / "workspaces"
    workspace = workspace_root / str(run_id)
    workspace.mkdir(parents=True)
    monkeypatch.setattr(runner_server, "WORKSPACE_ROOT", workspace_root)

    status_code, result = runner_server.execute_request(
        {
            "run_id": str(run_id),
            "workspace_path": str(workspace),
            "working_directory": "../outside",
            "command": "python -m pytest",
            "timeout_seconds": 10,
        }
    )

    assert status_code == 403
    assert result["status"] == "blocked"
    assert "relative" in result["blocked_reason"]


def test_runner_rejects_symlinked_working_directory(monkeypatch, tmp_path: Path) -> None:
    run_id = uuid4()
    workspace_root = tmp_path / "workspaces"
    workspace = workspace_root / str(run_id)
    target = workspace / "target"
    target.mkdir(parents=True)
    (workspace / "linked").symlink_to(target, target_is_directory=True)
    monkeypatch.setattr(runner_server, "WORKSPACE_ROOT", workspace_root)

    status_code, result = runner_server.execute_request(
        {
            "run_id": str(run_id),
            "workspace_path": str(workspace),
            "working_directory": "linked",
            "command": "python -m pytest",
            "timeout_seconds": 10,
        }
    )

    assert status_code == 403
    assert "non-symlink" in result["blocked_reason"]


class FakeRunnerClient:
    def __init__(self, response_payload: dict[str, object]) -> None:
        self.response_payload = response_payload
        self.request: dict[str, object] | None = None

    def __enter__(self):
        return self

    def __exit__(self, *_args) -> None:
        return None

    def post(self, path: str, *, headers: dict[str, str], json: dict[str, object]):
        self.request = {"path": path, "headers": headers, "json": json}
        return SimpleNamespace(status_code=200, json=lambda: self.response_payload)


def test_api_runner_health_requires_a_healthy_result_without_echoing_response_data(monkeypatch) -> None:
    monkeypatch.setattr(settings, "sandbox_runner_token", uuid4().hex)
    responses = iter([[], {"status": "restricted information"}, {"status": "ok"}])
    transport = httpx.MockTransport(lambda request: httpx.Response(200, json=next(responses)))
    runner = sandbox_service.SandboxRunner(backend="remote")
    monkeypatch.setattr(runner, "_remote_client", lambda **kwargs: httpx.Client(
        transport=transport, base_url="http://sandbox-runner",
    ))
    for _ in range(2):
        healthy, detail = runner.healthcheck()
        assert not healthy and "restricted information" not in detail
    assert runner.healthcheck()[0]


def test_api_remote_backend_sends_bounded_run_request(monkeypatch, tmp_path: Path) -> None:
    run_id = uuid4()
    workspace_root = tmp_path / "workspaces"
    workspace = workspace_root / str(run_id)
    workspace.mkdir(parents=True)
    monkeypatch.setattr(sandbox_service, "WORKSPACE_ROOT", workspace_root)
    monkeypatch.setattr(settings, "sandbox_runner_token", "test-token-012345678901234567890123456789")
    client = FakeRunnerClient(
        {
            "command": "python -m pytest",
            "status": "passed",
            "exit_code": 0,
            "duration_ms": 12,
            "stdout": "1 passed",
            "stderr": "",
            "blocked_reason": None,
        }
    )
    runner = sandbox_service.SandboxRunner(backend="remote")
    monkeypatch.setattr(runner, "_remote_client", lambda **_kwargs: client)

    result = runner.run_command(
        SandboxCommandRequest(
            workspace_path=str(workspace),
            command="python -m pytest",
            timeout_seconds=30,
        ),
        run_id=run_id,
    )

    assert result.status == "passed"
    assert client.request is not None
    assert client.request["path"] == "/v1/execute"
    assert client.request["json"] == {
        "run_id": str(run_id),
        "workspace_path": str(workspace),
        "working_directory": ".",
        "command": "python -m pytest",
        "timeout_seconds": 30,
    }


def test_each_check_uses_a_clean_source_and_independent_writable_cache(monkeypatch, tmp_path: Path) -> None:
    run_id = uuid4()
    root = tmp_path / str(run_id)
    project = root / "app"
    project.mkdir(parents=True)
    (root / ".repopilot").mkdir()
    (project / "test_generated.py").write_text(
        "from pathlib import Path\n"
        "def test_generation():\n"
        "    assert not Path('../.repopilot').exists()\n"
        "    assert not Path('build-info.json').exists()\n"
        "    assert not (Path.home() / 'probe.txt').exists()\n"
        "    Path('build-info.json').write_text('{}')\n"
        "    (Path.home() / 'probe.txt').write_text('ok')\n"
    )
    monkeypatch.setattr(runner_server, "WORKSPACE_ROOT", tmp_path)
    monkeypatch.setattr(sandbox_service, "WORKSPACE_ROOT", tmp_path)
    monkeypatch.setattr(settings, "environment", "local")
    monkeypatch.setattr(runner_server, "safe_environment", lambda: {"PATH": str(Path(sys.executable).parent)})
    request = SandboxCommandRequest(
        workspace_path=str(root), working_directory="app", command="python -m pytest", timeout_seconds=10
    )
    for _ in range(2):
        status_code, result = runner_server.execute_request({"run_id": str(run_id), **request.model_dump()})
        assert status_code == 200 and result["status"] == "passed", result
        assert not (project / "build-info.json").exists()
    local = sandbox_service.SandboxRunner(backend="local").run_command(request, run_id=run_id)
    assert local.status.value == "passed", local
    assert not (project / "build-info.json").exists()


def test_runner_refuses_nested_links_when_copying_source(monkeypatch, tmp_path: Path) -> None:
    run_id = uuid4()
    root = tmp_path / str(run_id)
    root.mkdir()
    (root / "linked.txt").symlink_to(tmp_path / "outside.txt")
    monkeypatch.setattr(runner_server, "WORKSPACE_ROOT", tmp_path)
    code, result = runner_server.execute_request({
        "run_id": str(run_id), "workspace_path": str(root), "command": "python -m pytest --version",
    })
    assert code == 409 and result["status"] == "blocked"
    assert "regular source files" in result["blocked_reason"]
