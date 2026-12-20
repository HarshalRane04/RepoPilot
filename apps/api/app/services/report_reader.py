"""Opt-in reads of one ticket or Slack message. No remote mutations or link unfurls."""

from __future__ import annotations

import asyncio
import html
import json
import re
from contextlib import suppress
from typing import Any
from urllib.parse import quote, urlsplit

import httpx

from app.services.report_links import ReportLink
from app.services.security_envelope import clean_remote_text

MAX_BYTES = 512_000
QUERY = """
query Report($id: String!) {
  issue(id: $id) {
    identifier url title description updatedAt
    state { name }
  }
}
"""


class ReportError(Exception):
    def __init__(self, message: str, status: int = 502):
        super().__init__(message)
        self.status = status


def _check_credential(provider: str, credential: str) -> None:
    if provider == "linear" and re.fullmatch(r"lin_api_[A-Za-z0-9_\-]{8,480}", credential):
        return
    if provider == "slack" and re.fullmatch(r"(?:xoxe\.)?xoxb-[A-Za-z0-9._\-]{8,2048}", credential):
        return
    if provider in {"github", "gitlab", "jira"} and not credential:
        return
    if provider == "gitlab" and re.fullmatch(r"glpat-[A-Za-z0-9_.\-]{12,512}", credential):
        return
    if provider == "sentry" and re.fullmatch(r"(?:sntry[a-z]_[A-Za-z0-9._+/=\-]{16,1024}|[a-f0-9]{64})", credential):
        return
    if provider == "jira" and re.fullmatch(r"ATAT[A-Za-z0-9._+/=\-]{12,1024}", credential):
        return
    help_text = {
        "gitlab": "Use a GitLab read_api token starting with glpat-.",
        "jira": "Use an Atlassian scoped API token for Jira Cloud.",
        "sentry": "Use a Sentry auth token with event:read access.",
        "linear": "Use a Linear personal API key.",
        "slack": "Use a Slack bot token for this channel.",
        "github": "Use public access or a connected GitHub App.",
    }
    raise ReportError(help_text[provider], 422)


def _excerpt(title: Any, body: Any, state: Any = "", updated: Any = "") -> dict:
    title = " ".join(clean_remote_text(title).split())
    body = clean_remote_text(body)
    if not title and not body:
        raise ReportError("There is no readable text in this report. Attach the link and describe the problem.", 422)
    return {
        "title": title[:180], "text": body[:6500], "truncated": len(title) > 180 or len(body) > 6500,
        "state": clean_remote_text(state)[:70], "updated": clean_remote_text(updated)[:45],
    }


def _unauthorized() -> ReportError:
    return ReportError("Check the credential, workspace access and read permissions, or attach the link alone.", 403)


def _missing() -> ReportError:
    return ReportError("Could not match this exact report. Check access and copy its original link.", 404)


def _throttled() -> ReportError:
    return ReportError("The provider rate limit was reached. Try again later or attach the link alone.", 429)


async def _json(client: httpx.AsyncClient, method: str, url: str, **kwargs: Any) -> dict:
    async with client.stream(method, url, **kwargs) as response:
        if response.status_code == 429 or (response.headers.get("x-ratelimit-remaining") == "0" and response.is_error):
            raise _throttled()
        if response.status_code in {401, 403}:
            raise _unauthorized()
        if response.status_code == 404 or response.is_redirect:
            raise _missing()
        if response.status_code != 200:
            raise ReportError("The provider could not read the report. Try again or attach the link alone.")
        buffer = bytearray()
        async for chunk in response.aiter_bytes(16_384):
            if len(buffer) + len(chunk) > MAX_BYTES:
                raise ReportError("This report is too large. Attach its link and paste a short excerpt.", 413)
            buffer.extend(chunk)
    try:
        data = json.loads(buffer)
    except (ValueError, RecursionError):
        raise ReportError("The provider returned unreadable data.") from None
    if not isinstance(data, dict):
        raise ReportError("The provider returned an unexpected response.")
    return data


async def _linear(client: httpx.AsyncClient, ref: ReportLink, key: str) -> dict:
    result = await _json(
        client, "POST", "https://api.linear.app/graphql", headers={"Authorization": key},
        json={"query": QUERY, "variables": {"id": ref.identifier}},
    )
    if result.get("errors"):
        if "RATELIMITED" in str(result["errors"]):
            raise _throttled()
        raise ReportError("Linear could not read this issue. Check the key's team access and issue ID.", 403)
    data = result.get("data")
    issue = data.get("issue") if isinstance(data, dict) else None
    if not isinstance(issue, dict) or issue.get("identifier") != ref.identifier:
        raise _missing()
    try:
        canonical = ReportLink.parse(str(issue.get("url", "")))
    except ValueError:
        raise _missing() from None
    if canonical != ref:
        raise _missing()
    state = issue.get("state")
    return _excerpt(
        issue.get("title"), issue.get("description"), state.get("name") if isinstance(state, dict) else "",
        issue.get("updatedAt"),
    )


async def _github(client: httpx.AsyncClient, ref: ReportLink, token: str = "") -> dict:
    issue = await _json(
        client, "GET", f"https://api.github.com/repos/{ref.workspace}/issues/{ref.identifier}",
        headers={
            "Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2026-03-10",
            **({"Authorization": "Bearer " + token} if token else {}),
        },
    )
    if "pull_request" in issue:
        raise ReportError("This is a pull request. Open its pull link in Reviews instead.", 422)
    if str(issue.get("number")) != ref.identifier or str(issue.get("html_url", "")).lower() != ref.url:
        raise _missing()
    return _excerpt(issue.get("title"), issue.get("body"), issue.get("state"), issue.get("updated_at"))


async def _gitlab(client: httpx.AsyncClient, ref: ReportLink, token: str) -> dict:
    path = quote(ref.workspace, safe="")
    issue = await _json(
        client, "GET", f"https://gitlab.com/api/v4/projects/{path}/issues/{ref.identifier}",
        headers={"PRIVATE-TOKEN": token} if token else {},
    )
    # GitLab now returns work_items URLs even for the Issues REST resource.
    try:
        canonical = ReportLink.parse(str(issue.get("web_url")))
    except ValueError:
        raise _missing() from None
    if (
        str(issue.get("iid")) != ref.identifier or canonical.provider != "gitlab"
        or canonical.url.lower() != ref.url.lower()
    ):
        raise _missing()
    return _excerpt(issue.get("title"), issue.get("description"), issue.get("state"), issue.get("updated_at"))


def _jira_text(document: object) -> str:
    """Keep the text of an Atlassian document. Ignore attributes, URLs and attachments."""
    if isinstance(document, str):
        return document
    out: list[str] = []

    def visit(node: object, depth: int) -> None:
        if depth > 32 or not isinstance(node, dict):
            return
        kind = node.get("type")
        if kind == "text" and isinstance(node.get("text"), str):
            out.append(node["text"])
        children = node.get("content")
        if isinstance(children, list):
            for child in children:
                visit(child, depth + 1)
        if kind in ("heading", "paragraph", "hardBreak", "codeBlock", "blockquote"):
            out.append("\n")
    visit(document, 0)
    return "".join(out).strip()


async def _jira(client: httpx.AsyncClient, ref: ReportLink, token: str, email: str) -> dict:
    tenant = f"https://{ref.workspace}"
    base = tenant
    auth = None
    if token:
        # Site discovery is anonymous. The credential goes only to Atlassian's API gateway.
        info = await _json(client, "GET", f"{tenant}/_edge/tenant_info")
        cloud = str(info.get("cloudId"))
        if not re.fullmatch(r"[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}", cloud, re.IGNORECASE | re.ASCII):
            raise ReportError("Could not verify the Jira Cloud site.", 422)
        base = f"https://api.atlassian.com/ex/jira/{cloud}"
        auth = httpx.BasicAuth(email, token)
    issue = await _json(
        client, "GET", f"{base}/rest/api/3/issue/{ref.identifier}",
        params={"fields": "summary,description,status,updated"}, auth=auth,
    )
    fields = issue.get("fields")
    expected = {f"{root}/rest/api/3/issue/{issue.get('id')}" for root in (tenant, base)}
    if (
        issue.get("key") != ref.identifier or not isinstance(fields, dict)
        or not str(issue.get("id", "")).isdecimal() or str(issue.get("self")) not in expected
    ):
        raise _missing()
    status = fields.get("status")
    return _excerpt(
        fields.get("summary"), _jira_text(fields.get("description")),
        status.get("name") if isinstance(status, dict) else "", fields.get("updated"),
    )


async def _sentry(client: httpx.AsyncClient, ref: ReportLink, token: str) -> dict:
    issue = await _json(
        client, "GET", f"https://sentry.io/api/0/organizations/{ref.workspace}/issues/{ref.identifier}/",
        headers={"Authorization": "Bearer " + token},
    )
    if str(issue.get("id")) != ref.identifier:
        raise _missing()
    permalink = str(issue.get("permalink", ""))
    try:
        linked = ReportLink.parse(permalink)
    except ValueError:
        # Legacy permalinks include the project slug after the organization.
        if not re.fullmatch(
            rf"https://sentry\.io/{re.escape(ref.workspace)}/[a-zA-Z0-9_.-]+/issues/{ref.identifier}/?", permalink,
        ):
            raise _missing() from None
    else:
        if linked.provider != "sentry" or linked.workspace != ref.workspace or linked.identifier != ref.identifier:
            raise _missing()
    count = str(issue.get("count", ""))
    detail = clean_remote_text(issue.get("shortId"))[:100]
    if count.isdecimal() and len(count) <= 20:
        detail = (detail + " · " if detail else "") + f"{count} events"
    return _excerpt(issue.get("title"), detail, issue.get("status"), issue.get("lastSeen"))


async def _slack(client: httpx.AsyncClient, ref: ReportLink, token: str) -> dict:
    async def read(method: str, **params: str) -> dict:
        response = await _json(
            client, "POST" if method == "auth.test" else "GET", "https://slack.com/api/" + method, params=params, headers={"Authorization": "Bearer " + token},
        )
        if response.get("ok") is True:
            return response
        error = str(response.get("error", ""))
        if error in {"ratelimited", "rate_limited"}:
            raise _throttled()
        if error == "missing_scope" and method == "conversations.info":
            raise ReportError(
                "Slack could not verify the channel. Use channels:read for a public channel or "
                "groups:read for a private one. Direct messages are excluded.", 403,
            )
        if error in {"missing_scope", "not_in_channel", "channel_not_found", "not_allowed_token_type"}:
            raise ReportError("Slack cannot read this channel. Check bot membership and history scopes.", 403)
        if error in {"thread_not_found", "message_not_found"}:
            raise _missing()
        raise _unauthorized()

    # Channel identifiers alone do not establish workspace ownership.
    identity = await read("auth.test")
    if str(identity.get("url", "")).rstrip("/").lower() != "https://" + ref.workspace:
        raise ReportError("This Slack link belongs to a different workspace from the bot.", 403)
    channel = urlsplit(ref.url).path.split("/")[2]
    # A group DM can have a channel-shaped ID. Check its type before asking for text.
    info = (await read("conversations.info", channel=channel)).get("channel")
    if (
        not isinstance(info, dict) or info.get("id") != channel
        or info.get("is_im") is not False or info.get("is_mpim") is not False
        or (info.get("is_channel") is not True and info.get("is_group") is not True)
    ):
        raise ReportError("Use a verified Slack channel. Direct and group messages cannot be previewed.", 403)
    if info.get("is_member", True) is not True:
        raise ReportError("Choose a channel the Slack bot belongs to, or attach the link alone.", 403)
    common = {"channel": channel, "oldest": ref.identifier, "latest": ref.identifier, "inclusive": "true"}
    if ref.thread:
        # Some responses include the thread parent. Return only the selected reply.
        page = await read("conversations.replies", ts=ref.thread, limit="2", **common)
    else:
        page = await read("conversations.history", limit="1", **common)
    messages = page.get("messages")
    if not isinstance(messages, list):
        raise _missing()
    for message in messages:
        if not isinstance(message, dict) or message.get("ts") != ref.identifier or message.get("channel", channel) != channel:
            continue
        if ref.thread and message.get("thread_ts") != ref.thread:
            continue
        body = message.get("text")
        if message.get("type") != "message" or message.get("subtype") in {"message_deleted", "tombstone"}:
            raise _missing()
        text = html.unescape(body) if isinstance(body, str) else ""
        return _excerpt("", text)
    raise _missing()


async def read_report(
    ref: ReportLink, credential: str = "", *, email: str = "", installation_token: str = "",
    transport: httpx.AsyncBaseTransport | None = None,
) -> dict:
    if not ref.readable:
        raise ReportError("Attach this source as a link and add the relevant text yourself.", 422)
    _check_credential(ref.provider, credential)
    if ref.provider == "jira" and credential:
        if not re.fullmatch(r"[^@\s:\x00-\x1f]+@[^@\s:\x00-\x1f]+\.[^@\s:\x00-\x1f]+", email):
            raise ReportError("Enter the Atlassian account email for this token.", 422)
    elif email:
        raise ReportError("An email is only used with a Jira Cloud token.", 422)
    if installation_token and ref.provider != "github":
        raise ReportError("GitHub App access only applies to GitHub issues.", 422)
    try:
        async with asyncio.timeout(12), httpx.AsyncClient(
            transport=transport, trust_env=False, follow_redirects=False, timeout=7,
            headers={"Accept-Encoding": "identity", "User-Agent": "RepoPilot/1.0"},
        ) as client:
            if ref.provider == "linear":
                result = await _linear(client, ref, credential)
            elif ref.provider == "slack":
                result = await _slack(client, ref, credential)
            elif ref.provider == "gitlab":
                result = await _gitlab(client, ref, credential)
            elif ref.provider == "jira":
                result = await _jira(client, ref, credential, email)
            elif ref.provider == "sentry":
                result = await _sentry(client, ref, credential)
            else:
                try:
                    result = await _github(client, ref, installation_token)
                finally:
                    if installation_token:
                        with suppress(httpx.HTTPError):
                            await client.delete(
                                "https://api.github.com/installation/token",
                                headers={"Authorization": "Bearer " + installation_token}, timeout=2,
                            )
            for name, value in result.items():
                if isinstance(value, str):
                    for secret in (credential, installation_token):
                        if secret:
                            value = value.replace(secret, "[REDACTED_SECRET]")
                    result[name] = value
            return result
    except (httpx.HTTPError, TimeoutError):
        raise ReportError("The provider is unreachable. Retry or attach the link without fetching text.", 503) from None
