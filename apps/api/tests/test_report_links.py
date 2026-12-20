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
CHANNEL = {"id": "C12345678", "is_channel": True, "is_im": False, "is_mpim": False, "is_member": True}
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
@pytest.mark.parametrize("legacy_group", [False, True])
def test_slack_auth_and_timestamp_scope(link, legacy_group, caplog):
    channel = "G12345678" if legacy_group else "C12345678"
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
        if req.url.path == "/api/conversations.info":
            assert dict(params) == {"channel": channel}
            return httpx.Response(200, json={"ok": True, "channel": {
                **CHANNEL, "id": channel, "is_group": legacy_group, "is_channel": not legacy_group,
                "topic": {"value": "Exclude topic"}, "purpose": {"value": "Exclude purpose"},
            }})
        assert params["channel"] == channel and params["latest"] == "1584210000.520100"
        assert params["oldest"] == params["latest"]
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

    result = fetch(link.replace(CHANNEL["id"], channel), handler, TOKEN)
    assert result["text"] == "Fix & test" and "private" not in str(result) and "Exclude" not in str(result)
    method = "replies" if link == THREAD else "history"
    assert calls == ["/api/auth.test", "/api/conversations.info", f"/api/conversations.{method}"]
    assert channel not in caplog.text and "1584210000.520100" not in caplog.text


@pytest.mark.parametrize(("url", "metadata"), [
    (SLACK, {**CHANNEL, "is_mpim": True}),
    (THREAD, {**CHANNEL, "is_im": True}),
    (THREAD.replace("C12345678", "G12345678"), {**CHANNEL, "id": "G12345678", "is_mpim": True, "is_group": True}),
    (SLACK, {**CHANNEL, "id": "C87654321"}),
    (THREAD, {**CHANNEL, "is_member": False}),
    (SLACK, {**CHANNEL, "is_channel": False}),
    (THREAD, {**CHANNEL, "is_im": "false"}),
    (SLACK, {k: v for k, v in CHANNEL.items() if k != "is_mpim"}),
    (SLACK, None),
])
def test_slack_blocks_ambiguous_or_nonchannel_metadata_before_reading_text(url, metadata):
    calls = []

    def handler(req):
        calls.append(req.url.path)
        if req.url.path == "/api/auth.test":
            return httpx.Response(200, json={"ok": True, "url": "https://sky.slack.com/"})
        if req.url.path == "/api/conversations.info":
            return httpx.Response(200, json={"ok": True, "channel": metadata})
        return httpx.Response(200, json={"ok": True, "messages": [
            {"type": "message", "ts": "1584210000.520100", "thread_ts": "1584210000.000001", "text": "Excluded"},
        ]})

    with pytest.raises(ReportError) as error:
        fetch(url, handler, TOKEN)
    assert error.value.status == 403 and "Excluded" not in str(error.value)
    assert calls == ["/api/auth.test", "/api/conversations.info"]


def test_slack_explains_missing_channel_read_scope_before_requesting_history():
    def handler(req):
        if req.url.path == "/api/auth.test":
            return httpx.Response(200, json={"ok": True, "url": "https://sky.slack.com/"})
        assert req.url.path == "/api/conversations.info"
        return httpx.Response(200, json={"ok": False, "error": "missing_scope", "needed": "mpim:read"})

    with pytest.raises(ReportError) as error:
        fetch(SLACK, handler, TOKEN)
    assert error.value.status == 403 and "channels:read" in str(error.value)
    assert "groups:read" in str(error.value) and "mpim:read" not in str(error.value)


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
        if req.url.path == "/api/conversations.info":
            return httpx.Response(200, json={"ok": True, "channel": CHANNEL})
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


@pytest.mark.parametrize(("link", "wrong"), [(SLACK, KEY), (LINEAR, TOKEN), (GITHUB, KEY), ("https://sky.atlassian.net/browse/PAGE-4", TOKEN)])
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

    async def override_db():
        return AsyncMock()

    app.dependency_overrides[get_db] = override_db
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
    response = client.post(url, json=data)
    assert response.status_code == 200
    assert not client.get("/integrations").json()["linear"]
    data["remember"] = True
    response = client.post(url, json=data)
    assert response.status_code == 400
    headers = {"X-RepoPilot-Intent": "save-reader"}
    read.side_effect = ReportError("Wrong key", 403)
    response = client.post(url, json=data, headers=headers)
    assert response.status_code == 403
    assert not client.get("/integrations").json()["linear"]
    read.side_effect = None
    saved = client.post(url, json=data, headers=headers)
    assert saved.status_code == 200 and saved.headers["Cache-Control"] == "private, no-store"
    assert KEY not in saved.text and KEY not in (tmp_path / "store.json").read_text()
    assert client.get("/integrations").json()["linear"] is True
    response = client.post(url, json={"provider": "linear", "url": LINEAR})
    assert response.status_code == 200
    read.assert_awaited_with(ReportLink.parse(LINEAR), KEY)
    response = client.delete("/integrations/linear")
    assert response.status_code == 400
    response = client.delete("/integrations/linear", headers={"X-RepoPilot-Intent": "remove-reader"})
    assert response.status_code == 204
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


JIRA = "https://sky.atlassian.net/browse/PAGE-4"
GITLAB = "https://gitlab.com/team/sub/kit/-/issues/123"
SENTRY = "https://sky.sentry.io/issues/222/"
JIRA_TOKEN = "ATATT" + "demo" * 12
GITLAB_TOKEN = "glpat-" + "demo" * 8
SENTRY_TOKEN = "sntryu_" + "demo" * 10
SITE = "02c1306e-b664-4652-baa4-f115ddd68a90"


@pytest.mark.parametrize("token", ["", GITLAB_TOKEN])
def test_gitlab_subgroup_issue_matches_current_work_item_permalink(token):
    current = GITLAB.replace("issues", "work_items")
    assert ReportLink.parse(current).url == GITLAB

    def request(req):
        assert str(req.url) == "https://gitlab.com/api/v4/projects/team%2Fsub%2Fkit/issues/123"
        assert req.headers.get("private-token", "") == token
        assert "Authorization" not in req.headers
        return httpx.Response(200, json={
            "iid": 123, "web_url": current, "state": "closed", "title": "Test report",
            "description": "A\nB " + GITLAB_TOKEN, "author": {"name": "not included"},
        })

    data = fetch(GITLAB, request, token)
    assert data["state"] == "closed" and data["text"].startswith("A\nB")
    assert "not included" not in str(data) and GITLAB_TOKEN not in str(data)


@pytest.mark.parametrize("payload", [
    {"iid": 124, "web_url": GITLAB}, {"iid": 123, "web_url": GITLAB.replace("team", "other")},
    {"iid": 123, "web_url": "https://gitlab.example.com/a/b/-/issues/123"},
])
def test_wrong_work_item_is_rejected(payload):
    with pytest.raises(ReportError, match="exact report"):
        fetch(GITLAB, lambda req: httpx.Response(200, json=payload))


@pytest.mark.parametrize("token", ["", JIRA_TOKEN])
def test_jira_reads_only_approved_fields_and_omits_rich_object_attributes(token):
    import base64

    calls = []

    def jira(req):
        calls.append(req.url.host)
        if req.url.path == "/_edge/tenant_info":
            assert req.url.host == "sky.atlassian.net" and "Authorization" not in req.headers
            return httpx.Response(200, json={"cloudId": SITE})
        assert req.url.params["fields"] == "summary,description,status,updated"
        route = "/rest/api/3/issue/PAGE-4"
        if token:
            assert req.url.host == "api.atlassian.com" and req.url.path == "/ex/jira/" + SITE + route
            basic = base64.b64encode(("dev@example.com:" + JIRA_TOKEN).encode()).decode()
            assert req.headers["Authorization"] == "Basic " + basic
        else:
            assert req.url.host == "sky.atlassian.net" and req.url.path == route
            assert "Authorization" not in req.headers
        return httpx.Response(200, json={
            "key": "PAGE-4", "id": "22", "self": "https://sky.atlassian.net/rest/api/3/issue/22",
            "fields": {"summary": "Test issue", "status": {"name": "Ready"}, "description": {
                "type": "doc", "content": [
                    {"type": "paragraph", "content": [{"type": "text", "text": "First"}]},
                    {"type": "media", "attrs": {"url": "https://example.net/private"}},
                    {"type": "codeBlock", "content": [{"type": "text", "text": "Second"}]},
                ],
            }},
        })

    data = asyncio.run(read_report(
        ReportLink.parse(JIRA), token, email="dev@example.com" if token else "", transport=httpx.MockTransport(jira),
    ))
    assert data["text"] == "First\nSecond" and data["state"] == "Ready"
    assert calls == ["sky.atlassian.net"] + (["api.atlassian.com"] if token else [])


@pytest.mark.parametrize("cloud", ["../project", "bad-token", SITE + "/path", None])
def test_jira_never_sends_credentials_if_site_lookup_fails(cloud):
    def request(req):
        assert "authorization" not in req.headers and req.url.path == "/_edge/tenant_info"
        return httpx.Response(200, json={"cloudId": cloud})

    with pytest.raises(ReportError, match="verify"):
        asyncio.run(read_report(
            ReportLink.parse(JIRA), JIRA_TOKEN, email="dev@example.com", transport=httpx.MockTransport(request),
        ))


@pytest.mark.parametrize("permalink", [SENTRY, "https://sentry.io/organizations/sky/issues/222/", "https://sentry.io/sky/web/issues/222/"])
def test_sentry_summary_omits_events_and_personal_data(permalink):
    def request(req):
        assert str(req.url) == "https://sentry.io/api/0/organizations/sky/issues/222/"
        assert req.headers["authorization"] == "Bearer " + SENTRY_TOKEN
        return httpx.Response(200, json={
            "id": "222", "permalink": permalink, "shortId": "APP-77", "count": "21", "title": "IndexError",
            "status": "resolved", "lastSeen": "2026-03-01T00:00:00Z", "metadata": {"value": "not included"},
            "user": {"email": "dev@example.com"}, "latestEvent": {"extra": "not included"},
        })
    data = fetch(SENTRY, request, SENTRY_TOKEN)
    assert data == {"title": "IndexError", "text": "APP-77 · 21 events", "truncated": False,
                    "state": "resolved", "updated": "2026-03-01T00:00:00Z"}


def test_sentry_requires_an_unambiguous_organization_and_issue():
    with pytest.raises(ValueError):
        ReportLink.parse("https://sky.sentry.io/organizations/other/issues/222/")
    assert not ReportLink.parse("https://sentry.io/issues/222/").readable
    for link in [SENTRY.replace("sky", "other"), SENTRY.replace("222", "223"), "https://other.io/sky/web/issues/222/"]:
        with pytest.raises(ReportError, match="exact report"):
            fetch(SENTRY, lambda req, url=link: httpx.Response(200, json={"id": 222, "permalink": url}), SENTRY_TOKEN)


@pytest.mark.parametrize("url,key", [(GITHUB, JIRA_TOKEN), (GITLAB, SENTRY_TOKEN), (JIRA, GITLAB_TOKEN), (SENTRY, TOKEN)])
def test_credentials_never_cross_providers(url, key):
    with pytest.raises(ReportError) as exc:
        fetch(url, lambda req: pytest.fail("Unexpected network access"), key)
    assert exc.value.status == 422 and key not in str(exc.value)


@pytest.mark.parametrize("provider,link,key,other", [
    ("gitlab", GITLAB, GITLAB_TOKEN, GITLAB.replace("sub", "other")),
    ("jira", JIRA, JIRA_TOKEN, JIRA.replace("sky", "other")),
    ("sentry", SENTRY, SENTRY_TOKEN, SENTRY.replace("sky", "other")),
    ("linear", LINEAR, KEY, LINEAR.replace("sky", "other")),
    ("slack", SLACK, TOKEN, SLACK.replace("sky", "other")),
])
def test_scope_secret_to_successful_read_and_prefer_anonymous_public_access(local_user, monkeypatch, tmp_path, provider, link, key, other):
    read = AsyncMock(return_value={"text": "Receipt"})
    monkeypatch.setattr(integrations, "read_report", read)
    endpoint = "/integrations/read"
    data = {"provider": provider, "url": link}
    credentials = {"credential": key, "remember": True}
    if provider == "jira":
        credentials["email"] = "dev@example.com"
    response = local_user.post(endpoint, json={**data, **credentials}, headers={"X-RepoPilot-Intent": "save-reader"})
    assert response.is_success
    encrypted = (tmp_path / "store.json").read_text()
    assert key not in encrypted and "dev@example.com" not in encrypted
    assert local_user.get("/integrations").json()[provider]
    saved = {**data, "use_saved": True}
    response = local_user.post(endpoint, json=saved, headers={"X-RepoPilot-User": "guest"})
    assert response.status_code == 403
    response = local_user.post(endpoint, json={**saved, "url": other})
    assert response.status_code == 422
    assert read.await_count == 1
    if provider in {"gitlab", "jira"}:
        response = local_user.post(endpoint, json=data)
        assert response.is_success
        read.assert_awaited_with(ReportLink.parse(link), "")
    response = local_user.post(endpoint, json=saved)
    assert response.is_success
    assert read.await_args.args[1] == key
    assert read.await_args.kwargs == ({"email": "dev@example.com"} if provider == "jira" else {})
    response = local_user.delete("/integrations/" + provider, headers={"X-RepoPilot-Intent": "remove-reader"})
    assert response.status_code == 204
    response = local_user.post(endpoint, json=saved)
    assert response.status_code == 422


def test_github_app_issue_requires_a_connected_repo_and_explicit_local_owner(local_user, monkeypatch):
    data = {"url": GITHUB, "provider": "github", "use_installation": True}
    url = "/integrations/read"
    get_token = AsyncMock(return_value="limited")
    monkeypatch.setattr(integrations.GitHubAppTokenProvider, "create_installation_access_token", get_token)
    monkeypatch.setattr(integrations, "_connected_repo", AsyncMock(return_value=None))
    response = local_user.post(url, json=data)
    assert response.status_code == 403
    monkeypatch.setattr(integrations, "_connected_repo", AsyncMock(return_value="App"))
    response = local_user.post(url, json=data, headers={"X-RepoPilot-User": "member"})
    assert response.status_code == 403
    response = local_user.post(url, json={**data, "provider": "gitlab", "url": GITLAB})
    assert response.status_code == 422
    get_token.assert_not_awaited()
    monkeypatch.setattr(integrations, "verified_installation", lambda _: "300")
    read = AsyncMock(return_value={"text": "Report"})
    monkeypatch.setattr(integrations, "read_report", read)
    response = local_user.post(url, json=data)
    assert response.is_success
    get_token.assert_awaited_once_with("300", issue_repository="App")
    read.assert_awaited_once_with(ReportLink.parse(GITHUB), "", installation_token="limited")


@pytest.mark.parametrize("status", [200, 404])
def test_github_release_short_lived_issue_token_even_on_bad_response(status):
    calls = []

    def request(req):
        calls.append(req.method)
        assert req.headers["authorization"] == "Bearer limited"
        if req.method == "DELETE":
            assert str(req.url) == "https://api.github.com/installation/token"
            return httpx.Response(204)
        return httpx.Response(status, json={"number": 35, "html_url": GITHUB, "title": "Report"})

    try:
        asyncio.run(read_report(ReportLink.parse(GITHUB), installation_token="limited", transport=httpx.MockTransport(request)))
    except ReportError as exc:
        assert exc.status == status == 404
    assert calls == ["GET", "DELETE"]


def test_single_pr_check_is_a_task_reference_without_issue_reader_or_url_tracking():
    root = "https://github.com/ORG/Code/pull/45/checks"
    for link in (root, root + "?check_run_id=789"):
        item = PromptSubmitRequest(title="Check result", prompt="Inspect the failed check.", reference_url=link)
        assert item.reference_url == link.lower()
        with pytest.raises(ValueError, match="Reviews"):
            ReportLink.parse(link)
    for link in (root + "?private=value", root + "?check_run_id=0", root + "?check_run_id=5&x=1",
                 root.replace("Code", ".."), root.replace("github.com", "github.com.bad.invalid")):
        with pytest.raises(ValueError):
            PromptSubmitRequest(title="Check result", prompt="Inspect the failed check.", reference_url=link)
