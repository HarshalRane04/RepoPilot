"""Normalize a single report. Never request the URL a user pasted."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal
from urllib.parse import parse_qs, urlsplit

Provider = Literal["linear", "slack", "github", "jira", "gitlab", "sentry"]

_KEY = r"([a-z][a-z0-9_]{0,39}-[1-9][0-9]{0,11})"
_SPACE = r"([a-z0-9][a-z0-9-]{0,62})"
_PART = r"[a-z0-9_][a-z0-9_.-]{0,99}"
_BAD_LINK = "Paste a Linear issue, Slack channel message, GitHub issue, Jira Cloud issue, GitLab.com issue or Sentry issue URL."
_FLAGS = re.IGNORECASE | re.ASCII


def _slack_timestamp(value: str) -> str:
    if not re.fullmatch(r"[1-9][0-9]{9}\.[0-9]{6}", value):
        raise ValueError("The Slack message timestamp is invalid. Copy the message link again.")
    return value


@dataclass(frozen=True)
class ReportLink:
    provider: Provider
    url: str
    label: str
    workspace: str
    identifier: str
    thread: str | None = None

    @classmethod
    def parse(cls, value: str) -> ReportLink:
        value = value.strip()
        if len(value) > 2048 or re.search(r"[\s\x00-\x1f\\\x7f]", value) or not value.startswith("https://"):
            raise ValueError(_BAD_LINK)
        try:
            parts = urlsplit(value)
        except ValueError:
            raise ValueError(_BAD_LINK) from None
        if not parts.netloc.isascii():
            raise ValueError(_BAD_LINK)
        host = parts.netloc.lower()
        path = parts.path.removesuffix("/")
        if host == "linear.app":
            match = re.fullmatch(rf"/{_SPACE}/issue/{_KEY}(?:/[^/]+)?", path, _FLAGS)
            if match:
                space, key = match[1].lower(), match[2].upper()
                return cls("linear", f"https://linear.app/{space}/issue/{key}", key, space, key)
        if host == "github.com":
            match = re.fullmatch(rf"/([a-z0-9][a-z0-9-]{{0,38}}/{_PART})/issues/([1-9][0-9]{{0,9}})", path, _FLAGS)
            if match:
                repo, number = match[1].lower(), match[2]
                return cls("github", f"https://github.com/{repo}/issues/{number}", f"{repo}#{number}", repo, number)
            if "/pull/" in path:
                raise ValueError("Open this pull request in Reviews to inspect the changes.")
        if re.fullmatch(rf"{_SPACE}\.slack\.com", host):
            match = re.fullmatch(r"/archives/([CG][A-Z0-9]{7,23})/p([0-9]{16})", path)
            if not match:
                raise ValueError("Use a Slack channel message link. Direct messages are excluded.")
            channel, digits = match.groups()
            ts = _slack_timestamp(f"{digits[:-6]}.{digits[-6:]}")
            try:
                params = parse_qs(parts.query, keep_blank_values=True, max_num_fields=24)
            except ValueError:
                raise ValueError("Copy the original Slack message link.") from None
            parents = params.get("thread_ts", [])
            if params.get("cid", [channel]) != [channel] or len(parents) > 1:
                raise ValueError("The Slack link contains conflicting message identifiers.")
            parent = _slack_timestamp(parents[0]) if parents else None
            if parent and parent > ts:
                raise ValueError("This reply is earlier than its parent message.")
            parent = None if parent == ts else parent
            query = f"?thread_ts={parent}&cid={channel}" if parent else ""
            return cls("slack", f"https://{host}{path}{query}", "Slack message", host, ts, parent)
        if re.fullmatch(rf"{_SPACE}\.atlassian\.net", host):
            if match := re.fullmatch(rf"/browse/{_KEY}", path, _FLAGS):
                key = match[1].upper()
                return cls("jira", f"https://{host}/browse/{key}", key, host, key)
        if host == "gitlab.com":
            if match := re.fullmatch(rf"/({_PART}(?:/{_PART}){{1,6}})/-/issues/([1-9][0-9]{{0,9}})", path, _FLAGS):
                repo, number = match.groups()
                return cls("gitlab", f"https://{host}{path}", f"{repo}#{number}", repo, number)
        if re.fullmatch(rf"(?:{_SPACE}\.)?sentry\.io", host):
            if match := re.fullmatch(r"/(?:organizations/[a-z0-9-]{1,64}/)?issues/([1-9][0-9]{0,19})", path, _FLAGS):
                return cls("sentry", f"https://{host}{path}/", f"Sentry {match[1]}", host, match[1])
        raise ValueError(_BAD_LINK)

    @property
    def readable(self) -> bool:
        return self.provider in {"linear", "slack", "github"}
