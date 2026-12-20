import asyncio
import hashlib
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from app.api.routes.installations import ConnectRepository, connect_repository
from app.services import change_review, installation_catalog
from app.services.auth import CurrentUser
from app.services.github_app import GitHubAppTokenProvider, GitHubIntegrationError
from app.services.plan_contract import ConnectedChange
from app.services.installation_catalog import InventoryPage, available_repositories
from scripts import repopilot

REPO = "octo/kit"
BASE = "f" * 40
CONFIG = SimpleNamespace(
    github_api_base_url="https://api.github.com", github_installation_id="300",
    github_app_verified_at="verified", github_app_verified_installation_id="300",
)
PAGE = {"total_count": 1, "repositories": [{"id": 101, "full_name": REPO, "private": True, "default_branch": "main"}]}


def fake_github(monkeypatch, handler):
    client = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **opts: client(transport=httpx.MockTransport(handler), **opts))
    monkeypatch.setattr(GitHubAppTokenProvider, "create_app_jwt", lambda _: "test-app")


def test_app_can_read_pr_despite_optional_permission_missing(monkeypatch):
    requests = []

    def handle(request):
        assert request.headers["Authorization"] == "Bearer test-app"
        if request.method == "GET":
            assert request.url.path == "/app/installations/300"
            return httpx.Response(200, json={"permissions": {"pull_requests": "write", "contents": "write", "checks": "read"}})
        import json
        requests.append(json.loads(request.content))
        return httpx.Response(422) if len(requests) == 1 else httpx.Response(201, json={"token": "limited"})

    fake_github(monkeypatch, handle)
    result = asyncio.run(GitHubAppTokenProvider(CONFIG).create_installation_access_token("300", review_repository="kit"))
    assert result == "limited"
    assert requests == [
        {"repositories": ["kit"], "permissions": {"pull_requests": "read", "checks": "read", "statuses": "read"}},
        {"repositories": ["kit"], "permissions": {"pull_requests": "read", "checks": "read"}},
    ]


@pytest.mark.parametrize("status, grants", [(401, {}), (422, {}), (422, {"checks": "read"}), (422, None)])
def test_missing_access_does_not_retry_with_write_token(monkeypatch, status, grants):
    requests = []

    def handle(request):
        requests.append(request.method)
        if request.method == "GET":
            return httpx.Response(200, json={"permissions": grants})
        return httpx.Response(status, text="Never include a server body in a credential error")

    fake_github(monkeypatch, handle)
    with pytest.raises(GitHubIntegrationError) as exc:
        asyncio.run(GitHubAppTokenProvider(CONFIG).create_installation_access_token("300", review_repository="kit"))
    assert "Never" not in str(exc.value)
    assert requests == (["POST", "GET"] if status == 422 else ["POST"])


@pytest.mark.parametrize("invalid", [False, True])
def test_repository_browser_only_reads_metadata_and_releases_token(monkeypatch, invalid):
    methods = []

    def handle(request):
        methods.append(request.method)
        if request.method == "POST":
            import json
            assert json.loads(request.content) == {"permissions": {"metadata": "read"}}
            return httpx.Response(201, json={"token": "limited"})
        assert request.headers["Authorization"] == "Bearer limited"
        if request.method == "DELETE":
            assert request.url.path == "/installation/token"
            return httpx.Response(204)
        assert str(request.url) == "https://api.github.com/installation/repositories?per_page=50&page=2"
        return httpx.Response(200, json={} if invalid else PAGE)

    fake_github(monkeypatch, handle)
    if invalid:
        with pytest.raises(GitHubIntegrationError):
            asyncio.run(available_repositories(CONFIG, 2))
    else:
        assert asyncio.run(available_repositories(CONFIG, 2)).repositories[0].names == ("octo", "kit")
    assert methods == ["POST", "GET", "DELETE"]


@pytest.mark.parametrize("role, status", [("viewer", 403), ("admin", 403), ("owner", 409)])
def test_link_rechecks_both_repository_id_and_name(monkeypatch, role, status):
    from app.api.routes import installations

    async def installed(config, page):
        return InventoryPage.model_validate(PAGE)

    monkeypatch.setattr(installations, "available_repositories", installed)
    monkeypatch.setattr(installations, "effective_settings", lambda: CONFIG)
    for name, github_id in [(REPO, 102), ("octo/another", 101)]:
        request = ConnectRepository(page=1, full_name=name, github_id=github_id)
        with pytest.raises(HTTPException) as exc:
            asyncio.run(connect_repository(request, db=None, current_user=CurrentUser(role=role, username="alice")))
        assert exc.value.status_code == status


def proposed(**extra):
    return ConnectedChange.model_validate({
        "title": "Protect planned tests", "command": "python -m pytest", "checkout": "worktree", "changed_tests": True,
        "files": [{"path": "lib/main.py", "content": "after\n"}, {"path": "api/tests/test_lib.py", "content": "def test_ok(): pass\n"}],
        "added_paths": ["api/tests/test_lib.py"], "base_sha": BASE,
        "before": {"lib/main.py": hashlib.sha256(b"before\n").hexdigest()},
        **extra,
    })


def test_server_rebuilds_the_patch_from_github_and_runs_exact_tests_at_root(tmp_path, monkeypatch):
    for name in ["lib", "api"]:
        (tmp_path / name).mkdir()
        (tmp_path / name / "pyproject.toml").write_text("")
    file = tmp_path / "lib/main.py"
    file.write_text("before\n")
    monkeypatch.setattr(change_review, "require_indexed_source", lambda i: tmp_path)
    index = SimpleNamespace(metadata_json={}, commit_sha=BASE)
    change = proposed()
    files, preview = change_review.preview_connected(index, change)
    assert files == {"lib/main.py": "before\n"}
    assert "-before\n+after" in preview["diff"]
    assert preview["working_directory"] == "."
    assert change.commands() == ["python -m pytest api/tests/test_lib.py"]
    with pytest.raises(ValueError, match="multiple projects"):
        change_review.preview_connected(index, proposed(changed_tests=False))
    with pytest.raises(ValueError, match="base commit"):
        change_review.preview_connected(index, proposed(base_sha="b" * 40))
    with pytest.raises(ValueError, match="indexed base"):
        change_review.preview_connected(index, proposed(before={}))
    file.write_text("different\n")
    with pytest.raises(ValueError, match="indexed base"):
        change_review.preview_connected(index, change)
    file.write_text("before\n")
    (tmp_path / "api/tests").symlink_to(tmp_path / "lib")
    with pytest.raises(ValueError, match="unsafe"):
        change_review.preview_connected(index, change)


@pytest.mark.parametrize("path", ["--capture/test_all.py", "test bad.py", "../test_x.py", "api/module.py", "x/test_ok.py --pdb"])
def test_focused_pytest_does_not_accept_options_or_arbitrary_paths(path):
    with pytest.raises(ValidationError):
        proposed(files=[{"path": path, "content": "pass"}])
    assert repopilot.selected_tests([path]) == []


def test_approval_contract_keeps_connected_and_snapshot_payloads_separate():
    with pytest.raises(ValidationError):
        proposed(command="npm test")
    with pytest.raises(ValidationError):
        proposed(additional_commands=["ruff check ."])
    with pytest.raises(ValidationError):
        proposed(before={"file": "truncated"})
    with pytest.raises(ValueError):
        installation_catalog.verified_installation(SimpleNamespace(github_installation_id=None))
    with pytest.raises(ValidationError):
        ConnectRepository(full_name=REPO, page=1, github_id=101, installation_id=str(uuid4()))


def test_github_issue_tokens_never_request_write_or_other_repo_access(monkeypatch):
    def request(req):
        import json
        assert json.loads(req.content) == {"repositories": ["kit"], "permissions": {"issues": "read"}}
        return httpx.Response(201, json={"token": "limited"})

    fake_github(monkeypatch, request)
    provider = GitHubAppTokenProvider(CONFIG)
    assert asyncio.run(provider.create_installation_access_token("300", issue_repository="kit")) == "limited"
    for params in [{"issue_repository": ""}, {"issue_repository": "kit", "metadata_only": True},
                   {"issue_repository": "kit", "review_repository": "kit"}]:
        with pytest.raises(GitHubIntegrationError):
            asyncio.run(provider.create_installation_access_token("300", **params))
