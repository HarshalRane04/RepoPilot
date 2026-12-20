"""Exercise the same Unix socket and stop signal as the sandbox container."""

import json
import os
import secrets
import socket
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from uuid import uuid4

import pytest

from services.sandbox_runner import server


def connect(path):
    client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        client.settimeout(10)
        client.connect(str(path))
        return client
    except BaseException:
        client.close()
        raise


def wait_until(condition):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        if condition():
            return
        time.sleep(0.025)
    pytest.fail("The runner never reached the expected socket state.")


@pytest.fixture
def runner(monkeypatch):
    # The full pytest directory can exceed the Unix socket path limit.
    with tempfile.TemporaryDirectory(prefix="rp-", dir="/tmp") as folder:
        root = Path(folder).resolve()
        path = root / "runner.sock"
        token = secrets.token_urlsafe(32)
        monkeypatch.setattr(server, "SOCKET_PATH", path)
        monkeypatch.setattr(server, "TOKEN", token)
        env = dict(
            os.environ, PYTHONPATH=os.pathsep.join(sys.path), SANDBOX_RUNNER_SOCKET=str(path),
            SANDBOX_RUNNER_TOKEN=token, REPOPILOT_SANDBOX_WORKSPACE_ROOT=str(root),
        )
        # Outside the image, CI installs Python under its own tool directory.
        start = """
import sys
from pathlib import Path
from services.sandbox_runner import server
original = server.safe_environment
server.safe_environment = lambda: {**original(), "PATH": str(Path(sys.executable).parent)}
server.serve()
"""
        with subprocess.Popen([sys.executable, "-c", start], env=env) as process:
            try:
                wait_until(lambda: server.healthcheck() == 0)
                yield process, path, token
            finally:
                if process.poll() is None:
                    process.kill()
                    process.wait()


def test_runner_stop_releases_socket_and_exits_cleanly(runner):
    process, path, _ = runner
    process.terminate()
    assert process.wait(timeout=5) == 0
    assert not path.exists()


def test_runner_stop_finishes_an_accepted_check(runner):
    process, path, token = runner
    run_id = str(uuid4())
    workspace = path.parent / run_id
    workspace.mkdir()
    (workspace / "test_smoke.py").write_text("def test_complete():\n    assert 1 + 2 == 3\n")
    body = json.dumps({
        "command": "python -m pytest", "workspace_path": str(workspace), "run_id": run_id, "timeout_seconds": 8,
    }).encode()

    with connect(path) as client:
        # Hold the last byte until the server stops accepting connections. This
        # exercises an in-flight request without racing a sleep against pytest.
        client.sendall((
            "POST /v1/execute HTTP/1.0\r\n"
            f"Authorization: Bearer {token}\r\nContent-Length: {len(body)}\r\n\r\n"
        ).encode() + body[:-1])
        assert server.healthcheck() == 0
        process.terminate()
        wait_until(lambda: server.healthcheck() != 0)
        client.sendall(body[-1:])
        with client.makefile("rb") as response:
            headers, data = response.read().split(b"\r\n\r\n", 1)
        assert b" 200 " in headers.splitlines()[0]
        result = json.loads(data)
        assert result["status"] == "passed" and "1 passed" in result["stdout"]

    assert process.wait(timeout=5) == 0
    assert not path.exists()


@pytest.mark.parametrize(("payload", "status"), [(b'{"status":"ok"}', 0), (b'{"status":"down"}', 1),
                                                  (b'[]', 1), (b'incomplete', 1), (b'', 1)])
def test_healthcheck_reads_the_status_body_even_on_http_200(monkeypatch, payload, status):
    with tempfile.TemporaryDirectory(prefix="rp-", dir="/tmp") as folder:
        path = Path(folder) / "test.sock"
        monkeypatch.setattr(server, "SOCKET_PATH", path)
        monkeypatch.setattr(server, "TOKEN", secrets.token_urlsafe(32))
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener, ThreadPoolExecutor(1) as pool:
            listener.settimeout(3)
            listener.bind(str(path))
            listener.listen()
            result = pool.submit(server.healthcheck)
            client, _ = listener.accept()
            with client:
                client.settimeout(3)
                assert client.recv(1024).startswith(b"GET /health ")
                client.sendall(f"HTTP/1.0 200 OK\r\nContent-Length: {len(payload)}\r\n\r\n".encode() + payload)
            assert result.result(timeout=3) == status
