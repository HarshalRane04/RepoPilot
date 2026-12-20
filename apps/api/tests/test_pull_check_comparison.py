import asyncio
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from fastapi import HTTPException

from app.api.routes import saved_pulls
from app.services.auth import CurrentUser
from app.services.pull_check_comparison import _compare
from app.services.pull_reader import PullReadError, PullRef

REF = PullRef.parse("https://github.com/Example/paint.tools/pull/123")
HEAD, BASE = "b" * 40, "a" * 40
SAVED = {"name": "test", "source": "checks", "run_id": "17", "status": "failure"}


def metadata(head=HEAD, base=BASE):
    return {
        "number": 123, "title": "Parser", "html_url": REF.url, "state": "open", "merged": False,
        "head": {"sha": head, "ref": "topic"}, "base": {"sha": base, "ref": "main"},
        "changed_files": 2, "additions": 1, "deletions": 1,
    }


def run(sha=HEAD, **changes):
    return {
        "id": 17 if sha == HEAD else 8, "head_sha": sha, "app": {"id": 15368, "slug": "github-actions"},
        "name": "test", "conclusion": "failure" if sha == HEAD else "success",
        "completed_at": "2026-12-20T00:00:00Z" if sha == HEAD else "2026-07-21T00:00:00Z",
        "details_url": "https://unrelated.invalid/download", "output": {"text": "unpublished logs"}, **changes,
    }


def page(*runs):
    return {"total_count": len(runs), "check_runs": list(runs)}


def job(**changes):
    return {
        "id": 17, "run_id": 5, "workflow_name": "CI", "name": "test", "head_sha": HEAD,
        "conclusion": "failure", "check_run_url": "https://api.github.com/repos/Example/Paint.Tools/check-runs/17",
        "steps": [{"name": "Tests", "conclusion": "failure"}, {"name": "Keep out", "conclusion": "success"}],
        **changes,
    }


def compare(*replies, checks=None, public=False):
    steps = iter(replies)
    requests = []

    def respond(request):
        assert request.method == "GET"
        assert request.url.host == "api.github.com"
        assert request.url.path.startswith("/repos/example/paint.tools/")
        requests.append(request.url.path)
        item = next(steps)
        return item if isinstance(item, httpx.Response) else httpx.Response(200, json=item)

    async def fetch():
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond), base_url="https://api.github.com") as client:
            return await _compare(client, REF, checks=checks or [SAVED], head=HEAD, base=BASE, public=public)

    result = asyncio.run(fetch())
    assert next(steps, None) is None
    return result, requests


def test_failure_keeps_both_dates_and_verified_public_step_only():
    data, requests = compare(metadata(), page(run()), page(run(BASE)), job(), metadata(), public=True)
    assert requests[1].endswith(f"/{HEAD}/check-runs")
    assert requests[2].endswith(f"/{BASE}/check-runs")
    assert requests[3].endswith("/actions/jobs/17")
    assert data == [{
        **SAVED, "match": "matched", "time": "2026-12-20T00:00:00+00:00",
        "base": {"status": "success", "run_id": "8", "time": "2026-07-21T00:00:00+00:00"},
        "job": {"workflow": "CI", "run": "5", "steps": ["Tests"]},
    }]


@pytest.mark.parametrize("previous, state", [
    (page(), "missing"),
    (page(run(BASE, app={"id": 10})), "missing"),
    (page(run(BASE, name="Test")), "missing"),
    (page(run(BASE), run(BASE, id=9)), "ambiguous"),
    (page(run(HEAD)), "incomplete"),
    ({"check_runs": [run(BASE)], "total_count": 101}, "incomplete"),
    (httpx.Response(403), "incomplete"),
    ({"bad": 1}, "incomplete"),
])
def test_unknown_or_ambiguous_base_never_counts_as_a_pass(previous, state):
    data, requests = compare(metadata(), page(run()), previous, metadata())
    assert data[0]["match"] == state
    assert data[0]["base"] is data[0]["job"] is None
    assert all("/actions/" not in path for path in requests)


def test_duplicate_names_in_head_are_ambiguous_and_different_sources_stay_separate():
    external = {"name": "test", "source": "statuses", "run_id": None, "status": "error"}
    status = {"total_count": 1, "statuses": [{"context": "test", "state": "error", "updated_at": "bad timestamp"}]}
    results, _ = compare(
        metadata(), page(run(), run(id=18)), page(run(BASE)),
        {**status, "sha": HEAD}, {**status, "sha": BASE}, metadata(),
        checks=[external, {**SAVED, "run_id": "18"}, SAVED],
    )
    assert [row["match"] for row in results] == ["matched", "ambiguous", "ambiguous"]
    assert results[0]["base"] == {"status": "error", "time": None, "run_id": None}


@pytest.mark.parametrize("head", [run(app=None), run(name=" test "), run(name="test\u202e")])
def test_missing_app_or_modified_name_cannot_be_paired(head):
    data, _ = compare(metadata(), page(head), page(run(BASE)), metadata(), public=True)
    assert data[0]["match"] == "unverified"


@pytest.mark.parametrize("bad", [
    job(id=18), job(run_id=-1), job(head_sha=BASE), job(check_run_url="https://other.invalid/check-runs/17"),
    job(conclusion="success"), job(name="other"), httpx.Response(404), httpx.Response(302),
])
def test_missing_or_unrelated_job_is_not_used(bad):
    results, _ = compare(metadata(), page(run()), page(run(BASE)), bad, metadata(), public=True)
    assert results[0]["job"] is None
    assert results[0]["match"] == "matched"


def test_rate_limits_stop_io_and_reruns_or_a_moving_revision_require_refresh():
    for replies, code in [
        ([metadata(base=HEAD)], 409),
        ([metadata(), page(run()), page(run(BASE)), metadata(head=BASE)], 409),
        ([metadata(), page(run(id=99))], 409),
        ([metadata(), page(run(conclusion="success"))], 409),
        ([metadata(), httpx.Response(429)], 429),
    ]:
        with pytest.raises(PullReadError) as exc:
            compare(*replies)
        assert exc.value.status == code


def test_never_requests_more_than_three_public_jobs():
    runs = [run(id=17 + i, name=f"test-{i}") for i in range(7)]
    saved = [{**SAVED, "name": r["name"], "run_id": str(r["id"])} for r in runs]
    results, requests = compare(
        metadata(), page(*runs), page(), *[httpx.Response(404) for _ in range(3)], metadata(), checks=saved, public=True,
    )
    assert len(results) == 7
    assert len([path for path in requests if "/actions/jobs/" in path]) == 3


def test_route_rechecks_saved_version_and_visibility_after_fetch(monkeypatch):
    uid = uuid4()
    user = CurrentUser(username="reader", role="viewer")
    row = SimpleNamespace(url=REF.url, summary={"head": HEAD, "base": BASE}, access="public", checks=[SAVED], version=3)
    events = []

    async def load(session, reviewer, requested, *, lock=False):
        assert session is db and reviewer == user and requested == uid
        events.append("recheck" if lock else "load")
        return row

    async def commit():
        events.append("release")

    async def inspect(ref, **params):
        assert ref == REF and params == {"base": BASE, "head": HEAD, "checks": [SAVED], "token": None}
        events.append("read")
        row.version += 1
        return []

    db = SimpleNamespace(commit=commit)
    monkeypatch.setattr(saved_pulls, "_load", load)
    monkeypatch.setattr(saved_pulls, "compare_pull_checks", inspect)
    with pytest.raises(HTTPException) as exc:
        asyncio.run(saved_pulls.compare_saved_checks(uid, saved_pulls.SavedVersion(version=3), user, db))
    assert exc.value.status_code == 409
    assert events == ["load", "release", "read", "recheck"]
