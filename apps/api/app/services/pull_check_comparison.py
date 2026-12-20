"""On-demand comparison for a personal PR snapshot. Never grants review credit."""

import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime

import httpx

from app.services.pull_reader import PullReadError, PullRef, _check_rows, _client, _get, _metadata, _text

# At most two metadata reads, four lists and three public job lookups. Job
# output, annotations, logs and user-supplied URLs are never fetched.
MAX_JOBS = 3
# The built-in GitHub Actions App on GitHub.com. Never infer the provider from a display name.
_ACTIONS = 15368
_UNSUCCESSFUL = {"failure", "error", "timed_out", "startup_failure"}
_ENDPOINTS = {"checks": "check-runs?filter=latest&", "statuses": "status?"}


def _id(value) -> str | None:
    return str(value) if type(value) is int and 0 < value <= 2**63 - 1 else None


def _stamp(value: object) -> str | None:
    if not isinstance(value, str) or len(value) > 40:
        return None
    try:
        stamp = datetime.fromisoformat(value)
    except ValueError:
        return None
    return stamp.isoformat() if stamp.tzinfo else None


@dataclass
class Observation:
    identity: tuple[str, str] | None
    time: str | None
    row: dict
    actions: bool = False


def _observe(row: dict, raw: dict) -> Observation:
    check = row["source"] == "checks"
    app = raw.get("app") if isinstance(raw.get("app"), dict) else {}
    provider = _id(app.get("id")) if check else "context"
    name = raw.get("name" if check else "context")
    # Never join different names after truncation, redaction or normalisation.
    key = None
    if provider and name and name == row["name"] and (not check or _id(raw.get("id"))):
        key = provider, name
    time = _stamp(raw.get("completed_at" if check else "updated_at"))
    return Observation(key, time, row, bool(check and app.get("id") == _ACTIONS and app.get("slug") == "github-actions"))


async def _observations(client: httpx.AsyncClient, ref: PullRef, sha: str, source: str) -> list[Observation] | None:
    try:
        page = await _get(client, f"/repos/{ref.slug}/commits/{sha}/{_ENDPOINTS[source]}per_page=100")
        if not isinstance(page, dict):
            return None
        rows, complete = _check_rows(page, sha, source)
        if not complete:
            return None
        raw = page["check_runs" if source == "checks" else "statuses"]
        return [_observe(row, item) for row, item in zip(rows, raw, strict=True)]
    except PullReadError as exc:
        if exc.status == 429:
            raise
    except (httpx.HTTPError, KeyError, TypeError, ValueError):
        pass
    return None


def _signature(row: dict) -> tuple:
    return row["name"], row["source"], row["status"], row["run_id"]


def _match(current: list[Observation], previous: list[Observation] | None) -> dict[tuple, dict]:
    counts = Counter(item.identity for item in current)
    candidates = defaultdict(list)
    for item in previous or []:
        candidates[item.identity].append(item)
    results = {}
    for item in current:
        options = candidates[item.identity]
        pair = None
        if previous is None:
            state = "incomplete"
        elif not item.identity:
            state = "unverified"
        elif counts[item.identity] != 1 or len(options) > 1:
            state = "ambiguous"
        elif not options:
            state = "missing"
        else:
            state = "matched"
            other, = options
            pair = {"status": other.row["status"], "time": other.time, "run_id": other.row["run_id"]}
        results[_signature(item.row)] = {
            "time": item.time, "match": state, "base": pair, "job": None,
        }
    return results


async def _job(client: httpx.AsyncClient, ref: PullRef, head: str, row: dict) -> dict | None:
    # A GitHub Actions check ID often matches the job ID. Require a full
    # back-reference and the exact revision before showing any step names.
    check_id = row["run_id"]
    if not re.fullmatch(r"[1-9][0-9]{0,18}", check_id or ""):
        return None
    try:
        job = await _get(client, f"/repos/{ref.slug}/actions/jobs/{check_id}")
    except PullReadError as exc:
        if exc.status == 429:
            raise
        return None
    except (httpx.HTTPError, ValueError, RecursionError):
        return None
    backref = f"https://api.github.com/repos/{ref.slug}/check-runs/{check_id}"
    if (not isinstance(job, dict) or _id(job.get("id")) != check_id or job.get("head_sha") != head
            or job.get("conclusion") != row["status"] or job.get("name") != row["name"]
            or str(job.get("check_run_url")).lower() != backref or not _id(job.get("run_id"))
            or not isinstance(job.get("steps"), list)):
        return None
    failed = [
        _text(step["name"], 180) for step in job["steps"][:100]
        if isinstance(step, dict) and step.get("conclusion") in _UNSUCCESSFUL and isinstance(step.get("name"), str)
    ]
    return {"workflow": _text(job.get("workflow_name"), 120), "run": str(job["run_id"]), "steps": failed[:5]}


async def _compare(
    client: httpx.AsyncClient, ref: PullRef, *, checks: list[dict], head: str, base: str, public: bool,
) -> list[dict]:
    async def check_revision() -> None:
        pull = await _metadata(client, ref)
        if pull.head.sha != head or pull.base.sha != base:
            raise PullReadError("The PR head or base moved. Refresh from GitHub before comparing.", 409)

    if not checks or not all(re.fullmatch("[0-9a-f]{40}", value) for value in (head, base)):
        raise PullReadError("Refresh the saved PR to load check results.", 409)
    await check_revision()
    results = {}
    jobs = 0
    for source in _ENDPOINTS:
        saved = [row for row in checks if row["source"] == source]
        if not saved:
            continue
        current = await _observations(client, ref, head, source)
        if current is None:
            for row in saved:
                results[_signature(row)] = {"time": None, "match": "incomplete", "base": None, "job": None}
            continue
        if Counter(_signature(row) for row in saved) != Counter(_signature(item.row) for item in current):
            raise PullReadError("Checks changed on this commit. Refresh from GitHub before comparing.", 409)
        previous = await _observations(client, ref, base, source)
        results.update(_match(current, previous))
        for item in current:
            if (public and jobs < MAX_JOBS and item.actions and item.identity
                    and item.row["status"] in _UNSUCCESSFUL):
                jobs += 1
                key = _signature(item.row)
                results[key]["job"] = await _job(client, ref, head, item.row)
    await check_revision()
    return [{**row, **results[_signature(row)]} for row in checks]


async def compare_pull_checks(ref: PullRef, *, checks: list[dict], head: str, base: str, token: str | None) -> list[dict]:
    async with _client(token) as client:
        return await _compare(client, ref, checks=checks, head=head, base=base, public=token is None)
