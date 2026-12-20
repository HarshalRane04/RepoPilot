import asyncio
import json
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi.testclient import TestClient

from app.api.routes import integrations
from app.api.routes.prompts import PromptSubmitRequest
from app.core.config import settings
from app.db.session import get_db
from app.main import app
from app.services.report_links import ReportLink
from app.services.report_reader import MAX_BYTES, ReportError, read_report
from app.services.security_envelope import rate_limiter

LINEAR = "https://linear.app/sky/issue/DEV-14"
SLACK = "https://sky.slack.com/archives/C12345678/p1584210000520100"
THREAD = SLACK + "?thread_ts=1584210000.000001&cid=C12345678"
GITHUB = "https://github.com/org/app/issues/35"
KEY = "lin_api_" + "mock" * 10
TOKEN = "xoxb-" + "fake" * 12


def fetch(url: str, handler, key: str = "") -> dict:
    return asyncio.run(read_report(ReportLink.parse(url), key, transport=httpx.MockTransport(handler)))


@pytest.mark.parametrize(("link", "normalized"), [
    (LINEAR + "/remove-me?token=secret#comment", LINEAR),
    ("https://linear.app/Sky/issue/dev-14/", LINEAR),
    (SLACK + "?unknown=secret", SLACK),
    (THREAD + "&utm_source=private", THREAD),
    (SLACK + "?thread_ts=1584210000.520100", SLACK),
    (GITHUB.replace("org", "ORG") + "?token=secret", GITHUB),
    ("https://sky.atlassian.net/browse/PAGE-4?a=1", "https://sky.atlassian.net/browse/PAGE-4"),
    ("https://gitlab.com/a/sub/project/-/issues/5#note_58", "https://gitlab.com/a/sub/project/-/issues/5"),
    ("https://sky.sentry.io/issues/1000101/?project=3", "https://sky.sentry.io/issues/1000101/"),
])
def test_link_canonicalization_applies_to_prompt_submission(link, normalized):
    assert ReportLink.parse(link).url == normalized
    assert ReportLink.parse(normalized).url == normalized
    payload = PromptSubmitRequest(title="Good title", prompt="An actionable bug report", reference_url=link)
    assert payload.reference_url == normalized


@pytest.mark.parametrize("link", [
    "http://linear.app/sky/issue/DEV-14", "https://linear.app.evil/sky/issue/DEV-14",
    "https://linear.app@other/sky/issue/DEV-14", "https://user@linear.app/sky/issue/DEV-14",
    LINEAR.replace("sky", ".."), LINEAR.replace("DEV-14", "DX%2F-1"),
    GITHUB.replace("org/app", "org/.."), GITHUB.replace("app", "%2f"),
    GITHUB.replace("github.com", "github.com:443"), GITHUB.replace("github.com", "gıthub.com"),
    GITHUB.replace("issues", "pull"), GITHUB.replace("/app", "/app\\secret"), "https://localhost/issues/123",
    "https://gitlab.com/user/../app/-/issues/5", THREAD.replace("cid=C", "cid=G"),
    THREAD + "&thread_ts=1584210000.000000", THREAD.replace("1584210000.000001", "1584210000.900000"),
    THREAD.replace("archives/C", "archives/D"), THREAD.replace("000001", "secret"), SLACK + "01",
    SLACK.replace("sky", "team.example"), "https://example.net/browse/KEY-9", "data:text/plain,hello",
])
def test_report_urls_are_allowlisted_and_unambiguous(link):
    with pytest.raises(ValueError):
        ReportLink.parse(link)


def test_linear_reads_only_a_bounded_issue_with_variables_and_removes_sensitive_text():
    def handler(req):
        assert req.method == "POST" and str(req.url) == "https://api.linear.app/graphql"
        assert req.headers["Authorization"] == KEY
        payload = json.loads(req.content)
        assert payload["variables"] == {"id": "DEV-14"}
        assert "mutation" not in payload["query"] and "DEV-14" not in payload["query"]
        return httpx.Response(200, json={"data": {"issue": {
            "identifier": "DEV-14", "url": LINEAR + "/new-title", "title": "Cache\n keys",
            "state": {"name": "In progress"}, "description": KEY + " " + TOKEN + "\n" + ("x" * 9000),
        }}})

    report = fetch(LINEAR, handler, KEY)
    assert report["title"] == "Cache keys" and report["state"] == "In progress"
    assert report["truncated"] and len(report["text"]) == 6500
    assert KEY not in str(report) and TOKEN not in str(report)


@pytest.mark.parametrize(("result", "status"), [
    ({"data": {"issue": {"identifier": "DEV-14", "url": LINEAR.replace("sky", "other")}}}, 404),
    ({"data": {"issue": {"identifier": "DEV-15", "url": LINEAR}}}, 404),
    ({"errors": [{"message": KEY}], "data": {"issue": {"identifier": "DEV-14", "url": LINEAR}}}, 403),
    ({"data": {"issue": None}}, 404), ({"errors": [{"extensions": {"code": "RATELIMITED"}}]}, 429),
])
def test_reject_partial_or_mismatched_graphql(result, status):
    with pytest.raises(ReportError) as error:
        fetch(LINEAR, lambda req: httpx.Response(200, json=result), KEY)
    assert error.value.status == status and KEY not in str(error.value)


@pytest.mark.parametrize("link", [SLACK, THREAD])
def test_slack_auth_and_timestamp_scope(link):
    calls = []

    def handler(req):
        assert req.headers["authorization"] == "Bearer " + TOKEN
        assert req.url.host == "slack.com" and TOKEN not in str(req.url)
        calls.append(req.url.path)
        if req.url.path == "/api/auth.test":
            assert req.method == "POST"
            return httpx.Response(200, json={"ok": True, "url": "https://sky.slack.com/"})
        params = req.url.params
        assert req.method == "GET"
        assert params["channel"] == "C12345678" and params["latest"] == "1584210000.520100"
        assert params["inclusive"] == "true"
        if link == THREAD:
            assert req.url.path == "/api/conversations.replies"
            assert params["ts"] == "1584210000.000001" and params["oldest"] == params["latest"]
        else:
            assert req.url.path == "/api/conversations.history" and params["limit"] == "1"
        return httpx.Response(200, json={"ok": True, "messages": [
            {"type": "message", "ts": "1584210000.000001", "text": "Exclude parent"},
            {"type": "message", "ts": "1584210000.520100", "text": "Fix &amp; test", "files": [{"name": "private"}],
             **({"thread_ts": params["ts"]} if link == THREAD else {})},
        ]})

    result = fetch(link, handler, TOKEN)
    assert result["text"] == "Fix & test" and "private" not in str(result)
    assert len(calls) == 2


@pytest.mark.parametrize(("workspace", "message", "status"), [
    ("other", {"ok": True}, 403),
    ("sky", {"ok": False, "error": "missing_scope"}, 403),
    ("sky", {"ok": False, "error": "ratelimited"}, 429),
    ("sky", {"ok": True, "messages": [{"type": "message", "ts": "1584210000.520099", "text": "other"}]}, 404),
    ("sky", {"ok": True, "messages": [{"type": "message", "ts": "1584210000.520100", "thread_ts": "other"}]}, 404),
])
def test_slack_never_falls_back_to_another_message(workspace, message, status):
    def handler(req):
        if req.url.path == "/api/auth.test":
            return httpx.Response(200, json={"ok": True, "url": f"https://{workspace}.slack.com/"})
        assert workspace == "sky"
        return httpx.Response(200, json=message)

    with pytest.raises(ReportError) as error:
        fetch(THREAD, handler, TOKEN)
    assert error.value.status == status


def test_public_issue_never_receives_credentials_or_trusts_a_pull():
    def handler(req):
        assert "Authorization" not in req.headers and req.method == "GET"
        assert str(req.url) == "https://api.github.com/repos/org/app/issues/35"
        return httpx.Response(200, json={
            "number": 35, "html_url": GITHUB, "title": "A regression", "body": "bad output",
            "state": "open", "comments": ["secret text"],
        })

    assert fetch(GITHUB, handler)["text"] == "bad output"
    with pytest.raises(ReportError, match="pull request"):
        fetch(GITHUB, lambda req: httpx.Response(200, json={"pull_request": {}}))
    with pytest.raises(ReportError, match="exact report"):
        fetch(GITHUB, lambda req: httpx.Response(200, json={"number": 35, "html_url": GITHUB + "0"}))


@pytest.mark.parametrize(("link", "wrong"), [(SLACK, KEY), (LINEAR, TOKEN), (GITHUB, KEY), ("https://sky.atlassian.net/browse/PAGE-4", "")])
def test_no_misrouted_credentials(link, wrong):
    with pytest.raises(ReportError) as error:
        fetch(link, lambda req: pytest.fail("Unexpected network access"), wrong)
    assert error.value.status == 422


@pytest.mark.parametrize(("response", "code"), [
    (httpx.Response(200, content=b" " * (MAX_BYTES + 1)), 413),
    (httpx.Response(200, content=b"bad"), 502),
    (httpx.Response(429, text=KEY), 429),
    (httpx.Response(403, text=KEY), 403),
    (httpx.Response(301, headers={"Location": "https://example.net"}), 404),
])
def test_reader_bounds_and_generic_errors(response, code):
    with pytest.raises(ReportError) as error:
        fetch(LINEAR, lambda req: response, KEY)
    assert error.value.status == code and KEY not in str(error.value)


@pytest.fixture
def local_user(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "dev_header_auth_enabled", True)
    monkeypatch.setattr(settings, "environment", "local")
    monkeypatch.setattr(settings, "dev_auth_role", "owner")
    monkeypatch.setattr(settings, "runtime_secrets_key", None)
    monkeypatch.setattr(settings, "runtime_secrets_key_path", str(tmp_path / "key"))
    monkeypatch.setattr(settings, "runtime_secrets_store_path", str(tmp_path / "store.json"))
    monkeypatch.setattr(settings, "linear_api_key", None)
    monkeypatch.setattr(settings, "slack_bot_token", None)
    monkeypatch.setattr(integrations, "record_audit", AsyncMock())
    rate_limiter.clear()
    app.dependency_overrides[get_db] = lambda: AsyncMock()
    try:
        yield TestClient(app)
    finally:
        app.dependency_overrides.pop(get_db)
        rate_limiter.clear()


def test_reader_connection_one_off_optional_save_and_disconnect(local_user, monkeypatch, tmp_path):
    read = AsyncMock(return_value={"text": "The selected report"})
    monkeypatch.setattr(integrations, "read_report", read)
    client = local_user
    url = "/integrations/read"
    data = {"provider": "linear", "url": LINEAR, "credential": KEY}
    assert client.post(url, json=data).status_code == 200
    assert not client.get("/integrations").json()["linear"]
    data["remember"] = True
    assert client.post(url, json=data).status_code == 400
    headers = {"X-RepoPilot-Intent": "save-reader"}
    read.side_effect = ReportError("Wrong key", 403)
    assert client.post(url, json=data, headers=headers).status_code == 403
    assert not client.get("/integrations").json()["linear"]
    read.side_effect = None
    saved = client.post(url, json=data, headers=headers)
    assert saved.status_code == 200 and saved.headers["Cache-Control"] == "private, no-store"
    assert KEY not in saved.text and KEY not in (tmp_path / "store.json").read_text()
    assert client.get("/integrations").json()["linear"] is True
    assert client.post(url, json={"provider": "linear", "url": LINEAR}).status_code == 200
    read.assert_awaited_with(ReportLink.parse(LINEAR), KEY)
    assert client.delete("/integrations/linear").status_code == 400
    assert client.delete("/integrations/linear", headers={"X-RepoPilot-Intent": "remove-reader"}).status_code == 204
    assert not client.get("/integrations").json()["linear"]


def test_private_reads_not_available_outside_the_local_owner(local_user, monkeypatch):
    data = {"provider": "slack", "url": SLACK, "credential": TOKEN}
    for headers in [{"X-RepoPilot-Role": "write"}, {"X-RepoPilot-User": "other"}]:
        result = local_user.post("/integrations/read", headers=headers, json=data)
        assert result.status_code == 403 and TOKEN not in result.text
    result = local_user.post("/integrations/read", json={**data, "provider": "github"})
    assert result.status_code == 422 and TOKEN not in result.text
    monkeypatch.setattr(settings, "dev_header_auth_enabled", False)
    assert local_user.get("/integrations").status_code == 401
