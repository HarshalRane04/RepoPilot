"""The GitHub boundary is entirely in memory. These tests never make network writes."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest
from pydantic import ValidationError
from repopilot_contracts import DraftPullRequestRequest

from app.db.models import AgentRun, Issue, PatchReview, Plan, Repository
from app.services import draft_pr, workspace_evidence
from app.services.auth import CurrentUser
from app.services.draft_pr import DraftPullRequestService
from app.services.github_app import GitHubApiClient
from app.services.review_evidence import require_complete_review
from app.services.workspace_evidence import workspace_diff_payload, write_baseline

BASE = "a" * 40
HEAD = "c" * 40
PATCH = "b" * 64


def valid_evidence():
    return {
        "patch": {
            "origin": "captured", "verified": True, "patch_hash": PATCH,
            "changed_files": [{"path": "code.py"}, {"path": "check.py"}],
        },
        "patch_hash": PATCH,
        "progress": PatchReview(patch_hash=PATCH, viewed_files=["code.py", "check.py"]),
        "proof": {
            "validation": {"status": "passed", "total": 2, "passed": 2, "patch_hash": PATCH},
            "pending_commands": [], "findings": [],
            "scan": {"status": "passed", "completed": True, "finding_count": 0, "patch_hash": PATCH},
        },
    }


def test_human_confirmation_requires_the_current_captured_reviewed_and_checked_patch():
    with pytest.raises(ValidationError):
        DraftPullRequestRequest(confirmed_patch_hash="short")
    require_complete_review(**valid_evidence())
    for change in [
        lambda data: data["patch"].update(origin="proposed"),
        lambda data: data["patch"].update(verified=False),
        lambda data: data.update(patch_hash="0" * 64),
        lambda data: data["progress"].viewed_files.pop(),
        lambda data: data["proof"]["validation"].update(passed=1),
        lambda data: data["proof"]["pending_commands"].append("pytest"),
        lambda data: data["proof"]["scan"].update(completed=False),
        lambda data: data["proof"]["scan"].update(patch_hash="other"),
        lambda data: data["proof"]["findings"].append({"severity": "high", "status": "open"}),
    ]:
        data = valid_evidence()
        change(data)
        with pytest.raises(ValueError):
            require_complete_review(**data)


def test_a_worker_tool_or_stale_tab_cannot_publish_a_live_draft(monkeypatch):
    run = AgentRun(id=uuid4(), plan_id=uuid4(), issue_id=uuid4(), state="PUBLISH_REVIEW")
    plan = Plan(id=run.plan_id, issue_id=run.issue_id, plan_json={}, approval_status="approved")
    issue = Issue(id=run.issue_id, repository_id=uuid4(), number=7, title="Fix it")
    rows = {AgentRun: run, Plan: plan, Issue: issue, Repository: None}

    async def get(cls, _id, **_kwargs):
        return rows[cls]

    db = SimpleNamespace(get=get)
    service = DraftPullRequestService()
    monkeypatch.setattr(draft_pr, "effective_settings", lambda _: SimpleNamespace(github_writes_enabled=True))
    monkeypatch.setattr(draft_pr, "approved_plan_hash_matches", lambda _: True)
    for name, value in {
        "_latest_patch_hash": PATCH, "_has_passed_validation": True, "_blocking_security_findings": [],
        "_existing_pr": None, "_ensure_security_scan": None, "_default_body": "body", "_write_real_github_pr": None,
    }.items():
        monkeypatch.setattr(service, name, AsyncMock(return_value=value))
    user = CurrentUser(role="write", username="reviewer")
    for allow, reviewer, token in [(False, user, PATCH), (True, None, PATCH), (True, user, None), (True, user, "0" * 64)]:
        with pytest.raises(ValueError, match="explicitly confirm"):
            asyncio.run(service.open_draft_pr(
                db, run_id=run.id, request=DraftPullRequestRequest(confirmed_patch_hash=token),
                allow_github_write=allow, reviewer=reviewer,
            ))
    evidence = valid_evidence()
    evidence["progress"].viewed_files = []
    for method, key in [("patch_for_review", "patch"), ("review_progress", "progress"), ("review_evidence", "proof")]:
        monkeypatch.setattr(draft_pr, method, AsyncMock(return_value=evidence[key]))
    with pytest.raises(ValueError, match="every file"):
        asyncio.run(service.open_draft_pr(
            db, run_id=run.id, request=DraftPullRequestRequest(confirmed_patch_hash=PATCH),
            allow_github_write=True, reviewer=user,
        ))
    service._write_real_github_pr.assert_not_awaited()


def test_mode_changes_and_exact_bytes_are_part_of_the_reviewed_change(monkeypatch, tmp_path):
    monkeypatch.setattr(workspace_evidence, "WORKSPACE_ROOT", tmp_path)
    run_id = uuid4()
    directory = tmp_path / str(run_id)
    directory.mkdir()
    path = directory / "run.py"
    path.write_bytes(b"hello\r\n")
    write_baseline(directory)
    path.write_bytes(b"world\r\n")
    patch = {**workspace_diff_payload(directory), "working_workspace_path": str(directory)}
    service = DraftPullRequestService()
    assert service._changed_file_contents(patch, run_id=run_id)[0]["content"] == "world\r\n"
    path.chmod(0o755)
    with pytest.raises(ValueError, match="changed after validation"):
        service._changed_file_contents(patch, run_id=run_id)
    diff = workspace_diff_payload(directory)["diff"]
    assert "old mode 100644\nnew mode 100755\n" in diff
    assert "+world\r\n" in diff


def test_interrupted_publish_reuses_same_branch_and_draft_without_updating_or_commenting_twice(monkeypatch):
    api = GitHubApiClient(
        token_provider=SimpleNamespace(
            is_configured=lambda: True, create_installation_access_token=AsyncMock(return_value="fixture-only"),
        ),
        config=SimpleNamespace(github_writes_enabled=True, github_api_base_url="https://api.github.com"),
    )
    monkeypatch.setattr(draft_pr, "GitHubApiClient", lambda: api)
    monkeypatch.setattr(draft_pr, "verify_plan_source", AsyncMock())
    service = DraftPullRequestService()
    monkeypatch.setattr(service, "_latest_patch_payload", AsyncMock(return_value={"patch_hash": PATCH}))
    monkeypatch.setattr(service, "_changed_file_contents", lambda *_args, **_kwargs: [
        {"path": "code.py", "content": "new\r\n", "mode": "100644"},
    ])
    repository = Repository(id=uuid4(), owner="dev", name="demo", last_indexed_sha=BASE, default_branch="main")
    issue = Issue(id=uuid4(), repository_id=repository.id, number=7, title="Fix it")
    plan = Plan(id=uuid4(), plan_json={"source": {"repository_id": str(repository.id), "commit_sha": BASE}})
    run = AgentRun(id=uuid4(), plan_id=plan.id, issue_id=issue.id, state="PUBLISH_REVIEW")
    db = SimpleNamespace(get=AsyncMock(return_value=SimpleNamespace(github_installation_id="123")))
    history = []
    branch = "repopilot/fix-7"
    remote = {"base": BASE, "branch": None, "draft": None, "message": None, "tree": "tree"}
    prefix = "/repos/dev/demo/"

    def github(req: httpx.Request):
        path = req.url.path.removeprefix(prefix)
        body = json.loads(req.content) if req.content else {}
        history.append((req.method, path))
        assert req.url.host == "api.github.com" and req.url.path.startswith(prefix)
        assert req.method in {"GET", "POST"}
        if path == "git/ref/heads/main":
            result = {"object": {"sha": remote["base"]}}
        elif path == f"git/commits/{BASE}":
            result = {"tree": {"sha": "baseline"}}
        elif path == "git/blobs":
            assert body["content"] == "new\r\n"
            result = {"sha": "blob"}
        elif path == "git/trees":
            assert body["base_tree"] == "baseline" and body["tree"][0]["sha"] == "blob"
            result = {"sha": "tree"}
        elif path == "git/ref/heads/" + branch:
            if not remote["branch"]:
                return httpx.Response(404)
            result = {"object": {"sha": remote["branch"]}}
        elif path == "git/commits":
            assert body["parents"] == [BASE]
            remote["message"] = body["message"]
            result = {"sha": HEAD}
        elif path == f"git/commits/{HEAD}":
            result = {"tree": {"sha": remote["tree"]}, "parents": [{"sha": BASE}], "message": remote["message"]}
        elif path == "git/refs":
            assert body == {"sha": HEAD, "ref": "refs/heads/" + branch}
            remote["branch"] = HEAD
            result = {"object": {"sha": HEAD}}
        elif path == "pulls" and req.method == "GET":
            assert req.url.params["head"] == "dev:" + branch
            result = [remote["draft"]] if remote["draft"] else []
        elif path == "pulls":
            assert body["draft"] is True and body["head"] == branch
            remote["draft"] = {
                **body, "number": 8, "html_url": "https://github.com/dev/demo/pull/8", "state": "open",
                "head": {"ref": branch, "sha": HEAD}, "base": {"ref": "main", "sha": BASE},
            }
            raise httpx.ReadTimeout("Simulated interruption after GitHub accepted the draft.")
        else:
            pytest.fail(f"Unexpected request {path}")
        return httpx.Response(200, json=result)

    client = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: client(transport=httpx.MockTransport(github), **kwargs))

    def publish():
        return asyncio.run(service._write_real_github_pr(
            db, run=run, request=DraftPullRequestRequest(confirmed_patch_hash=PATCH),
            issue=issue, plan=plan, repository=repository, branch_name=branch, patch_hash=PATCH,
            body="Body", title="Fix", body_hash="summary",
        ))

    remote["base"] = HEAD
    with pytest.raises(ValueError, match="base branch moved"):
        publish()
    assert history == [("GET", "git/ref/heads/main")]
    remote["base"] = BASE
    with pytest.raises(ValueError, match="Could not confirm"):
        publish()
    recovered = publish()
    assert recovered["pr_number"] == 8 and recovered["recovered_existing_draft"] is True
    assert not recovered["issue_comment_posted"]
    remote["tree"] = "other tree"
    with pytest.raises(ValueError, match="Could not confirm"):
        publish()
    assert history.count(("POST", "git/refs")) == 1
    assert history.count(("POST", "git/commits")) == 1
    assert history.count(("POST", "pulls")) == 1
    api.token_provider.create_installation_access_token.assert_awaited_once_with("123")
