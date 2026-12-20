"""Fetch a bounded, read-only GitHub PR snapshot. Never execute a patch or trust its CI for a run."""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any, Literal

import httpx
from pydantic import BaseModel, Field, TypeAdapter, ValidationError

from app.services.pull_diff import RemoteFile, candidate, matching_patches
from app.services.security_envelope import clean_remote_text, redact_text, stable_json_hash

MAX_FILES = 500
MAX_DESCRIPTION = 6000
MAX_RESPONSE = 5_000_000
# Up to five pages of 100 files share the original three-page byte budget.
MAX_FILE_PAGES_BYTES = 15_000_000
MAX_DIFF = 2_000_000
MAX_FILE_DIFF = 180_000
PULL_URL = re.compile(
    r"https://github\.com/([a-z0-9][a-z0-9-]{0,38})/([a-z0-9_.-]{1,100})/pull/([1-9]\d{0,9})"
    r"(?:/(?:files|commits|checks|changes))?/?(?:[?#][^\s]*)?",
    re.IGNORECASE | re.ASCII,
)


class PullReadError(Exception):
    def __init__(self, message: str, status: int = 502):
        self.status = status
        super().__init__(message)


@dataclass(frozen=True)
class PullRef:
    owner: str
    name: str
    number: int

    @classmethod
    def parse(cls, url: str) -> PullRef:
        match = PULL_URL.fullmatch(url.strip())
        if not match or match[2] in {".", ".."}:
            raise PullReadError("Paste a pull request URL such as https://github.com/owner/repo/pull/123.", 422)
        return cls(match[1].lower(), match[2].lower(), int(match[3]))

    @property
    def slug(self) -> str:
        return f"{self.owner}/{self.name}"

    @property
    def url(self) -> str:
        return f"https://github.com/{self.slug}/pull/{self.number}"


class BranchInfo(BaseModel):
    sha: str = Field(pattern=r"^[0-9a-f]{40}$")
    ref: str
    label: str | None = None


class PullInfo(BaseModel):
    number: int
    title: str
    body: str | None = None
    html_url: str
    state: Literal["open", "closed"]
    merged: bool
    draft: bool = False
    user: dict | None = None
    base: BranchInfo
    head: BranchInfo
    changed_files: int = Field(ge=0)
    additions: int = Field(ge=0)
    deletions: int = Field(ge=0)

    @property
    def revision(self) -> tuple:
        return self.head.sha, self.base.sha, self.changed_files, self.additions, self.deletions


file_page = TypeAdapter(list[RemoteFile])


@dataclass
class PullSnapshot:
    summary: dict
    files: list[dict]
    checks: list[dict]


def _text(value: Any, size: int = 255) -> str:
    return " ".join(clean_remote_text(str(value or "")).split())[:size]


def _validate_rows(rows: list[RemoteFile], pull: PullInfo) -> None:
    if (
        len(rows) != pull.changed_files
        or len({row.filename for row in rows}) != pull.changed_files
        or sum(row.additions for row in rows) != pull.additions
        or sum(row.deletions for row in rows) != pull.deletions
    ):
        raise PullReadError("GitHub returned an incomplete or changing file list. Try again.", 409)
    if any(path and not path.isprintable() for row in rows for path in (row.filename, row.previous_filename)):
        raise PullReadError("An unusual file path prevents safe rendering. Review this PR on GitHub.", 422)


def _prepare_files(
    rows: list[RemoteFile], pull: PullInfo, recovered: dict[str, str], retained: dict[str, dict],
) -> list[dict]:
    remaining = MAX_DIFF
    result = []
    # Prefer the normal file API. Extra text must not displace another
    # file that already fits in the review budget.
    for row in sorted(rows, key=lambda item: 0 if item.filename in retained else 1 + (item.filename in recovered)):
        cached = retained.get(row.filename)
        if cached and (size := len(cached["patch"].encode())) <= min(remaining, MAX_FILE_DIFF):
            remaining -= size
            result.append(cached.copy())
            continue
        diff = recovered.get(row.filename) or row.patch or ""
        size = len(diff.encode())
        warning = None
        if not diff.startswith("@@ "):
            warning = "GitHub supplied no text diff. This can happen with a rename, large change or binary file."
        elif size > min(remaining, MAX_FILE_DIFF) or "\x00" in diff:
            warning = "This file exceeds the inline review limits."
        elif (
            sum(line.startswith("+") for line in diff.split("\n")) != row.additions
            or sum(line.startswith("-") for line in diff.split("\n")) != row.deletions
        ):
            warning = "The supplied hunk counts do not cover the reported changes."
        patch = None
        if not warning:
            masked = "\n".join(redact_text(line) for line in diff.split("\n"))
            # Replacement markers can be longer than the values they mask.
            size = max(size, len(masked.encode()))
            if size > min(remaining, MAX_FILE_DIFF):
                warning = "This file exceeds the inline review limits."
            else:
                patch = masked
                remaining -= size
                if patch != diff:
                    warning = "Potential secrets were masked. Check the original on GitHub."
        fingerprint = stable_json_hash([
            row.filename, row.previous_filename, row.status, row.sha, row.additions, row.deletions, diff,
            # Unavailable or partial text cannot establish that a viewed file is unchanged.
            pull.revision if patch is None or not row.sha else None,
        ])
        result.append({
            "path": row.filename, "previous": row.previous_filename, "status": _text(row.status, 32),
            "additions": row.additions, "deletions": row.deletions, "fingerprint": fingerprint,
            "patch": patch, "warning": warning, "change": None,
            **({"recovered": True} if patch and row.filename in recovered else {}),
        })
    order = {row.filename: i for i, row in enumerate(rows)}
    return sorted(result, key=lambda item: order[item["path"]])


async def _download(
    client: httpx.AsyncClient, path: str, *, diff: bool = False, remaining: int | None = None,
) -> bytes:
    limit = MAX_RESPONSE if remaining is None else min(remaining, MAX_RESPONSE)
    headers = {"Accept": "application/vnd.github.diff"} if diff else {}
    async with client.stream("GET", path, headers=headers) as response:
        if response.status_code == 429 or (
            response.status_code == 403 and (
                response.headers.get("x-ratelimit-remaining") == "0" or "retry-after" in response.headers
            )
        ):
            raise PullReadError("GitHub rate limit reached. Wait before refreshing this PR.", 429)
        if response.status_code == 404:
            raise PullReadError("PR not found or unavailable with the selected access. Check the URL and repository.", 404)
        if response.status_code in {401, 403}:
            raise PullReadError("GitHub denied access. Check the installation and its read permissions.", 403)
        if response.is_redirect:
            raise PullReadError("This PR has moved. Paste its current GitHub URL.", 409)
        if response.status_code != 200:
            raise PullReadError(f"GitHub returned HTTP {response.status_code}. Try again later.")
        if diff and response.headers.get("content-type", "").split(";")[0].lower() != "application/vnd.github.diff":
            raise PullReadError("GitHub did not provide a unified diff.")
        body = bytearray()
        async for block in response.aiter_bytes(65_536):
            if len(body) + len(block) > limit:
                raise PullReadError("GitHub returned too much data. Open the PR on GitHub.", 413)
            body.extend(block)
        return bytes(body)


async def _get(client: httpx.AsyncClient, path: str) -> Any:
    return json.loads(await _download(client, path))


async def _metadata(client: httpx.AsyncClient, ref: PullRef) -> PullInfo:
    pull = PullInfo.model_validate(await _get(client, f"/repos/{ref.slug}/pulls/{ref.number}"))
    if pull.number != ref.number or pull.html_url.lower() != ref.url:
        raise PullReadError("GitHub returned a different pull request. Verify the URL.", 409)
    return pull


async def _file_rows(client: httpx.AsyncClient, ref: PullRef, pull: PullInfo) -> list[RemoteFile]:
    # Check-only requests need the revision metadata even when the diff is too large.
    if pull.changed_files > MAX_FILES:
        raise PullReadError(f"More than {MAX_FILES} files changed. Review this PR on GitHub.", 413)
    rows = []
    remaining = MAX_FILE_PAGES_BYTES
    for offset in range(0, pull.changed_files, 100):
        page = offset // 100 + 1
        path = f"/repos/{ref.slug}/pulls/{ref.number}/files?per_page=100&page={page}"
        body = await _download(client, path, remaining=remaining)
        remaining -= len(body)
        batch = file_page.validate_json(body)
        if len(batch) != min(100, pull.changed_files - offset):
            raise PullReadError("GitHub returned an incomplete or changing file list. Try again.", 409)
        rows.extend(batch)
    _validate_rows(rows, pull)
    return rows


def _check_rows(page: dict, head: str, source: str) -> tuple[list[dict], bool]:
    runs = source == "checks"
    if not runs and page.get("sha") != head:
        return [], False
    rows = page["check_runs" if runs else "statuses"]
    checks = []
    if not isinstance(rows, list):
        raise TypeError("Invalid check list")
    for row in rows[:100]:
        if not isinstance(row, dict) or (runs and row.get("head_sha") != head):
            continue
        status = (row.get("conclusion") or row.get("status")) if runs else row.get("state")
        checks.append({
            "name": _text(row.get("name" if runs else "context")) or "Unnamed check",
            "source": source, "status": _text(status, 40) or "unknown",
            "run_id": str(row["id"]) if runs and isinstance(row.get("id"), int) else None,
        })
    return checks, len(checks) == len(rows) == page["total_count"]


async def _checks(client: httpx.AsyncClient, ref: PullRef, head: str) -> tuple[list[dict], list[str]]:
    items, warnings = [], []
    for source, path in (("checks", "check-runs?filter=latest&"), ("statuses", "status?")):
        try:
            page = await _get(client, f"/repos/{ref.slug}/commits/{head}/{path}per_page=100")
            if not isinstance(page, dict):
                raise TypeError("Invalid response")
            rows, complete = _check_rows(page, head, source)
            items.extend(rows)
            if not complete:
                warnings.append(f"Partial {source}. Showing up to 100 results matching this commit.")
        except PullReadError as exc:
            warnings.append(f"Unavailable {source}. {exc}")
            if exc.status == 429:
                break
        except (httpx.HTTPError, KeyError, TypeError, ValueError):
            warnings.append(f"Unable to read {source} from GitHub.")
    return items, warnings


async def _read(client: httpx.AsyncClient, ref: PullRef, previous: PullSnapshot | None) -> PullSnapshot:
    pull = await _metadata(client, ref)
    prior = previous.summary if previous else {}
    previous_revision = tuple(prior.get(k) for k in ("head", "base", "file_count", "additions", "deletions"))
    delta = {key: prior.get(key) for key in ("previous_head", "previous_base", "removed")}
    same_revision = bool(previous and pull.revision == previous_revision)
    retry_diff = False
    # A manual refresh can fill gaps in snapshots from older installations,
    # or retry one interrupted full-diff request. Reuse complete file lists.
    upgrade = prior.get("missing_diffs") and "recovered_diffs" not in prior
    if previous and same_revision and not upgrade and not prior.get("retry_diff"):
        files = previous.files
    else:
        rows = await _file_rows(client, ref, pull)
        retained = {item["path"]: item for item in previous.files if item.get("patch")} if previous and same_revision else {}
        missing = [row for row in rows if row.filename not in retained and candidate(row, MAX_FILE_DIFF)]
        recovered = {}
        if missing:
            try:
                async with asyncio.timeout(5):
                    raw = await _download(client, f"/repos/{ref.slug}/pulls/{ref.number}", diff=True)
                    recovered = matching_patches(raw, missing, limit=MAX_FILE_DIFF, file_count=len(rows))
            except PullReadError as exc:
                retry_diff = exc.status == 429 or exc.status >= 500
            except (httpx.HTTPError, TimeoutError):
                retry_diff = True
        files = _prepare_files(rows, pull, recovered, retained)
        if pull.changed_files:
            verified = await _metadata(client, ref)
            if pull.revision != verified.revision:
                raise PullReadError("The pull request changed during import. Refresh to load a consistent revision.", 409)
            pull = verified
        if previous and same_revision:
            # Filling a gap at the same head should reopen just that file
            # for inspection, without inventing a new commit or PR delta.
            stored = {item["path"]: item for item in previous.files}
            for item in files:
                prior_file = stored.get(item["path"])
                if prior_file:
                    item["change"] = prior_file["change"]
        elif previous:
            old = {item["path"]: item["fingerprint"] for item in previous.files}
            for item in files:
                saved = old.pop(item["path"], None)
                if saved != item["fingerprint"]:
                    item["change"] = "updated" if saved else "new"
            delta = {"previous_head": prior["head"], "previous_base": prior["base"], "removed": sorted(old)}
    checks, warnings = await _checks(client, ref, pull.head.sha)
    description = clean_remote_text(pull.body).replace("\r\n", "\n").replace("\r", "\n")
    summary = {
        "description": description[:MAX_DESCRIPTION], "description_truncated": len(description) > MAX_DESCRIPTION,
        "missing_diffs": sum(not f["patch"] for f in files),
        "recovered_diffs": sum(bool(f.get("recovered")) for f in files),
        **({"retry_diff": True} if retry_diff else {}),
        "masked_diffs": sum(bool(f["patch"] and f["warning"]) for f in files),
        "repository": ref.slug, "number": ref.number, "title": _text(pull.title, 512),
        "author": _text((pull.user or {}).get("login")) or "Deleted user",
        "state": "merged" if pull.merged else "closed" if pull.state == "closed" else "draft" if pull.draft else "open",
        "head": pull.head.sha, "head_ref": _text(pull.head.label or pull.head.ref),
        "base": pull.base.sha, "base_ref": _text(pull.base.ref),
        "file_count": len(files), "additions": pull.additions, "deletions": pull.deletions,
        "check_count": len(checks), "warnings": warnings, "removed": delta["removed"] or [],
        "previous_head": delta["previous_head"], "previous_base": delta["previous_base"],
        "changed": sum(bool(f["change"]) for f in files),
        "failed": sum(row["status"] in {
            "error", "failure", "cancelled", "timed_out", "action_required", "startup_failure", "stale",
        } for row in checks),
        "succeeded": sum(row["status"] == "success" for row in checks),
    }
    return PullSnapshot(summary=summary, files=files, checks=checks)


@asynccontextmanager
async def _client(token: str | None) -> AsyncIterator[httpx.AsyncClient]:
    headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2026-03-10"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    try:
        async with asyncio.timeout(28), httpx.AsyncClient(
            base_url="https://api.github.com", headers=headers, follow_redirects=False, timeout=9, trust_env=False,
        ) as client:
            yield client
    except (httpx.HTTPError, TimeoutError) as exc:
        raise PullReadError("GitHub could not be reached. Check connectivity and try again.", 504) from exc
    except (ValidationError, ValueError, KeyError, TypeError, RecursionError) as exc:
        raise PullReadError("GitHub returned unexpected data. Review the original PR.") from exc


async def read_pull(ref: PullRef, *, token: str | None = None, previous: PullSnapshot | None = None) -> PullSnapshot:
    async with _client(token) as client:
        return await _read(client, ref, previous)


async def read_head_checks(ref: PullRef, *, token: str, expected: str) -> dict:
    """Check the actual PR head before and after reading its suites. No saved snapshot is used."""
    async with _client(token) as client:
        pull = await _metadata(client, ref)
        checks, warnings = [], []
        if pull.head.sha == expected and pull.state == "open":
            checks, warnings = await _checks(client, ref, expected)
            if not any("rate limit" in warning for warning in warnings):
                pull = await _metadata(client, ref)
        if pull.head.sha != expected:
            checks, warnings = [], ["The GitHub head changed. Inspect the new revision on GitHub."]
        return {
            "published_head": expected, "head": pull.head.sha,
            "pr_state": "merged" if pull.merged else pull.state,
            "checks": checks, "warnings": warnings,
        }
