"""Opt-in reads of one ticket or Slack message. No remote mutations or link unfurls."""

from __future__ import annotations

import asyncio
import html
import json
import re
from typing import Any
from urllib.parse import urlsplit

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
    if provider == "github" and not credential:
        return
    raise ReportError("Use a Linear personal API key or a Slack bot token matching the source.", 422)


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


async def _github(client: httpx.AsyncClient, ref: ReportLink) -> dict:
    issue = await _json(
        client, "GET", f"https://api.github.com/repos/{ref.workspace}/issues/{ref.identifier}",
        headers={"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2026-03-10"},
    )
    if "pull_request" in issue:
        raise ReportError("This is a pull request. Open its pull link in Reviews instead.", 422)
    if str(issue.get("number")) != ref.identifier or str(issue.get("html_url", "")).lower() != ref.url:
        raise _missing()
    return _excerpt(issue.get("title"), issue.get("body"), issue.get("state"), issue.get("updated_at"))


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
    common = {"channel": channel, "latest": ref.identifier, "inclusive": "true"}
    if ref.thread:
        # Some responses include the thread parent. Return only the selected reply.
        page = await read("conversations.replies", ts=ref.thread, oldest=ref.identifier, limit="2", **common)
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


async def read_report(ref: ReportLink, credential: str = "", *, transport: httpx.AsyncBaseTransport | None = None) -> dict:
    if not ref.readable:
        raise ReportError("Attach this source as a link and add the relevant text yourself.", 422)
    _check_credential(ref.provider, credential)
    try:
        async with asyncio.timeout(12), httpx.AsyncClient(
            transport=transport, trust_env=False, follow_redirects=False, timeout=7,
            headers={"Accept-Encoding": "identity", "User-Agent": "RepoPilot/1.0"},
        ) as client:
            if ref.provider == "linear":
                return await _linear(client, ref, credential)
            if ref.provider == "slack":
                return await _slack(client, ref, credential)
            return await _github(client, ref)
    except (httpx.HTTPError, TimeoutError):
        raise ReportError("The provider is unreachable. Retry or attach the link without fetching text.", 503) from None
