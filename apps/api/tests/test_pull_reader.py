import asyncio
import json
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest
from fastapi import HTTPException

from app.api.routes.saved_pulls import OpenPull, PullNote, SavedVersion, refresh_saved, update_saved
from app.db.models import SavedPull
from app.services import pull_reader
from app.services.auth import CurrentUser
from app.services.pull_reader import MAX_FILES, PullReadError, PullRef, _read

REF = PullRef.parse("https://github.com/Example/paint.tools/pull/123/files#diff-x")
HEAD, BASE = "b" * 40, "a" * 40
USER = CurrentUser(role="viewer", username="reviewer")


def metadata(**kwargs):
    return {
        "number": 123, "title": "Update parser", "user": {"login": "dev"}, "html_url": REF.url,
        "state": "open", "merged": False, "draft": True,
        "head": {"sha": HEAD, "ref": "feature"}, "base": {"sha": BASE, "ref": "main"},
        "changed_files": 1, "additions": 1, "deletions": 1, **kwargs,
    }


def file(name="lib/parser.py", **kwargs):
    return {
        "filename": name, "status": "modified", "sha": "d" * 40,
        "additions": 1, "deletions": 1, "patch": "@@ -1 +1 @@\n-old\n+new", **kwargs,
    }


def read(*responses, previous=None):
    steps = iter(responses)
    requests = []

    def stub(request):
        assert request.method == "GET" and request.url.host == "api.github.com"
        assert request.url.path.startswith("/repos/example/paint.tools/")
        requests.append(str(request.url))
        result = next(steps)
        if isinstance(result, bytes):
            assert request.headers["accept"] == "application/vnd.github.diff"
            return httpx.Response(200, content=result, headers={"content-type": "application/vnd.github.diff; charset=utf-8"})
        return result if isinstance(result, httpx.Response) else httpx.Response(200, json=result)

    async def run():
        async with httpx.AsyncClient(base_url="https://api.github.com", transport=httpx.MockTransport(stub)) as client:
            return await _read(client, REF, previous)

    snapshot = asyncio.run(run())
    assert next(steps, None) is None
    return snapshot, requests


def no_checks(head=HEAD):
    return {"check_runs": [], "total_count": 0}, {"sha": head, "statuses": [], "total_count": 0}


@pytest.mark.parametrize("bad", [
    "http://github.com/owner/repo/pull/1", "https://github.com.evil.example/org/repo/pull/1",
    "https://github.com@elsewhere.example/o/r/pull/1", "https://github.com/o/../pull/2",
    "https://github.com/o/./pull/2", "https://github.com/o/repo%2ffile/pull/1",
    "https://github.com/o/repo/pull/2/../../../admin", "https://github.com/o/name/issues/1",
    "https://github.com/o/repo/pull/0", "https://github.com/o/repo/pull/1 username",
])
def test_remote_url_is_only_an_identifier(bad):
    with pytest.raises(PullReadError):
        PullRef.parse(bad)


def test_public_is_default_and_query_and_fragment_never_reach_the_network():
    assert OpenPull(url=REF.url).access == "public"
    assert REF.url == "https://github.com/example/paint.tools/pull/123"
    assert PullRef.parse(REF.url + "?private=abc#diff-a") == REF
    result, requests = read(metadata(), [file()], metadata(), *no_checks())
    assert len(requests) == 5
    assert requests[1].endswith("/pulls/123/files?per_page=100&page=1")
    assert HEAD in requests[-1] and HEAD in requests[-2]
    assert result.summary["state"] == "draft"
    assert result.summary["warnings"] == []
    assert not result.checks and result.summary["succeeded"] == 0
    assert result.files[0]["patch"] == file()["patch"]


def test_changed_pr_halfway_through_read_cannot_mix_commits():
    for updated in [metadata(head={"sha": BASE, "ref": "changed"}), metadata(additions=2)]:
        with pytest.raises(PullReadError, match="changed during"):
            read(metadata(), [file()], updated)


def test_incomplete_file_lists_and_bad_metadata_are_rejected():
    with pytest.raises(PullReadError, match="different"):
        read(metadata(html_url="https://elsewhere.example"))
    with pytest.raises(PullReadError, match="incomplete"):
        read(metadata(), [])
    with pytest.raises(PullReadError, match="incomplete"):
        read(metadata(changed_files=2, additions=2, deletions=2), [file(), file()])
    with pytest.raises(PullReadError, match="incomplete"):
        read(metadata(), [file(additions=20)])
    with pytest.raises(PullReadError, match="safe rendering"):
        read(metadata(), [file("a\nfile.py")])
    with pytest.raises(PullReadError, match="More than"):
        read(metadata(changed_files=MAX_FILES + 1))


@pytest.mark.parametrize("status, expected", [(301, 409), (401, 403), (404, 404), (429, 429), (503, 502)])
def test_github_errors_never_echo_private_data_or_follow_redirects(status, expected):
    with pytest.raises(PullReadError) as result:
        read(httpx.Response(status, text="never echo", headers={"Location": "https://elsewhere.example"}))
    assert result.value.status == expected
    assert "never echo" not in str(result.value)


def test_file_pagination_uses_the_expected_count_and_bounded_resource_limit(monkeypatch):
    info = metadata(changed_files=101, additions=101, deletions=101)
    files = [file(f"file {i}.py") for i in range(101)]
    snapshot, requests = read(info, files[:100], files[100:], info, *no_checks())
    assert len(snapshot.files) == 101
    assert requests[2].endswith("page=2")
    monkeypatch.setattr(pull_reader, "MAX_RESPONSE", 20)
    with pytest.raises(PullReadError, match="too much data"):
        read(info)


@pytest.mark.parametrize("count", [336, 500])
def test_large_review_collects_every_page_and_refreshes_checks_without_fetching_files_twice(count, monkeypatch):
    info = metadata(changed_files=count, additions=count, deletions=count)
    files = [file(f"feature/{i}.py") for i in range(count)]
    pages = [files[start:start + 100] for start in range(0, count, 100)]
    runs = {"total_count": 1, "check_runs": [{"name": "build", "head_sha": HEAD, "conclusion": "success"}]}
    snapshot, calls = read(info, *pages, info, runs, no_checks()[1])
    assert snapshot.summary["file_count"] == count and snapshot.summary["succeeded"] == 1
    assert [item["path"] for item in snapshot.files] == [row["filename"] for row in files]
    assert [url.split("page=")[-1] for url in calls if "/files?" in url] == [str(i + 1) for i in range(len(pages))]
    refreshed, calls = read(info, *no_checks(), previous=snapshot)
    assert refreshed.files == snapshot.files and len(calls) == 3 and not refreshed.checks
    # Each individual page is small enough. The combined file download must also fit.
    sizes = [len(json.dumps(page, separators=(",", ":")).encode()) for page in pages]
    monkeypatch.setattr(pull_reader, "MAX_FILE_PAGES_BYTES", sum(sizes) - 1)
    with pytest.raises(PullReadError, match="too much data"):
        read(info, *pages)


def test_masking_must_fit_both_the_per_file_and_combined_inline_byte_limits(monkeypatch):
    raw = "@@ -1 +1 @@\n-a\n+password=x"
    source = file(patch=raw)
    size = len(raw.encode())
    for key in ("MAX_FILE_DIFF", "MAX_DIFF"):
        with monkeypatch.context() as patch:
            patch.setattr(pull_reader, key, size)
            result, _ = read(metadata(), [source], metadata(), *no_checks())
            assert result.files[0]["patch"] is None and result.summary["missing_diffs"] == 1
            assert "inline review limits" in result.files[0]["warning"]


def test_head_checks_do_not_turn_partial_or_stale_data_into_success():
    runs = {
        "total_count": 4,
        "check_runs": [
            {"head_sha": BASE, "name": "not this revision", "conclusion": "success"},
            {"head_sha": HEAD, "name": "lint", "conclusion": "failure"},
            {"head_sha": HEAD, "name": "build", "status": "in_progress"},
        ],
    }
    wrong = {"sha": BASE, "statuses": [{"context": "external", "state": "success"}], "total_count": 1}
    snapshot, _ = read(metadata(), [file()], metadata(), runs, wrong)
    assert [c["name"] for c in snapshot.checks] == ["lint", "build"]
    assert snapshot.summary["failed"] == 1 and snapshot.summary["succeeded"] == 0
    assert len(snapshot.summary["warnings"]) == 2
    snapshot, _ = read(metadata(), [file()], metadata(), httpx.Response(429))
    assert "rate limit" in snapshot.summary["warnings"][0]
    assert snapshot.summary["succeeded"] == 0


def test_description_is_bounded_cleaned_and_kept_out_of_the_personal_list():
    from app.api.routes.saved_pulls import _detail, _summary

    info = metadata(body="Context\r\npassword=unsafe\n\u202eReason " + "A" * 8000)
    snapshot, _ = read(info, [file(patch=None)], httpx.Response(403), info, *no_checks())
    assert snapshot.summary["missing_diffs"] == 1 and not snapshot.summary["masked_diffs"]
    saved = SavedPull(summary=snapshot.summary, viewed_files=[], notes={}, files=snapshot.files, checks=[])
    assert "description" not in _summary(saved) and "description_truncated" not in _summary(saved)
    detail = _detail(saved)
    assert "unsafe" not in detail["description"] and "\u202e" not in detail["description"]
    assert detail["description"].startswith("Context\npassword=") and detail["description_truncated"]
    assert len(detail["description"]) == pull_reader.MAX_DESCRIPTION
    saved.summary = {}
    assert _detail(saved)["description"] is None


def test_metadata_refresh_updates_the_authors_description_without_requesting_files_again():
    snapshot, _ = read(metadata(), [file()], metadata(), *no_checks())
    assert snapshot.summary["description"] == ""
    updated, calls = read(metadata(body="Adds tests."), *no_checks(), previous=snapshot)
    assert updated.summary["description"] == "Adds tests."
    assert not any("/files" in str(url) for url in calls)


def test_missing_truncated_and_sensitive_patches_flag_the_need_for_manual_review():
    for raw in [None, "@@ -1 +1 @@\n-a", "@@ -1 +1 @@\n-old\n+" + ("x" * 190_000)]:
        fallback = [httpx.Response(503)] if raw is None or len(raw) < 180_000 else []
        snapshot, _ = read(metadata(), [file(patch=raw)], *fallback, metadata(), *no_checks())
        assert snapshot.files[0]["patch"] is None
        assert snapshot.files[0]["warning"]
    scrubbed, _ = read(metadata(), [file(patch="@@ -1 +1 @@\n-a\n+password=unsafe")], metadata(), *no_checks())
    assert "unsafe" not in scrubbed.files[0]["patch"]
    assert "masked" in scrubbed.files[0]["warning"]
    assert scrubbed.summary["masked_diffs"] == 1 and not scrubbed.summary["missing_diffs"]


def test_refresh_uses_cached_files_for_same_refs_and_does_not_drop_previous_delta():
    first, _ = read(metadata(), [file()], metadata(), *no_checks())
    new = metadata(changed_files=2, additions=2, deletions=2, head={"sha": "c" * 40, "ref": "feature"})
    updated, _ = read(
        new, [file(patch="@@ -1 +1 @@\n-old\n+revised"), file("new")], new, *no_checks("c" * 40), previous=first,
    )
    assert [f["change"] for f in updated.files] == ["updated", "new"]
    assert updated.summary["previous_head"] == HEAD
    again, requests = read(new, *no_checks("c" * 40), previous=updated)
    assert again.files == updated.files and again.summary == updated.summary
    assert len(requests) == 3 and not any("/files" in path for path in requests)


def test_refresh_only_discards_marks_for_actual_file_changes_and_keeps_earlier_notes(monkeypatch):
    info = metadata(changed_files=3, additions=3, deletions=3)
    first, _ = read(info, [file(n) for n in ("same", "edit", "gone")], info, *no_checks())
    new = metadata(changed_files=2, additions=2, deletions=2, head={"sha": "c" * 40, "ref": "feature"})
    snapshot, _ = read(
        new, [file("same"), file("edit", sha="e" * 40)], new, *no_checks("c" * 40), previous=first,
    )
    assert snapshot.summary["removed"] == ["gone"]
    row = SavedPull(
        id=uuid4(), reviewer="reviewer", url=REF.url, access="public", version=1, files=first.files,
        summary=first.summary, checks=[], viewed_files=["same", "edit", "gone"], notes={},
    )

    async def load(*_args, **_kwargs):
        return row

    async def fetch(*_args, **_kwargs):
        return snapshot

    async def noop(*_args, **_kwargs):
        pass

    from app.api.routes import saved_pulls

    monkeypatch.setattr(saved_pulls, "_load", load)
    monkeypatch.setattr(saved_pulls, "_fetch", fetch)
    monkeypatch.setattr(saved_pulls, "_audit", noop)
    db = SimpleNamespace(commit=noop)
    for file_path in ["edit", "gone"]:
        asyncio.run(update_saved(row.id, PullNote(path=file_path, version=row.version, note="check again"), USER, db))
    result = asyncio.run(refresh_saved(row.id, SavedVersion(version=row.version), USER, db))
    assert result["viewed"] == ["same"]
    assert result["version"] == 4
    assert len(result["notes"]) == 2
    assert result["notes"][0]["head"] == HEAD
    assert result["notes"][0]["fingerprint"] != snapshot.files[1]["fingerprint"]
    with pytest.raises(HTTPException) as exc:
        asyncio.run(update_saved(row.id, PullNote(path="same", version=3, viewed=False), USER, db))
    assert exc.value.status_code == 409
    asyncio.run(update_saved(row.id, PullNote(path="gone", version=4, note=""), USER, db))
    assert list(row.notes) == ["edit"]


@pytest.mark.parametrize("movement", ["same", "large", "before", "during", "closed", "merged", "limited", "partial"])
def test_published_check_snapshot_requires_a_stable_open_head(monkeypatch, movement):
    from contextlib import asynccontextmanager

    from app.services.ci_analyzer import check_conclusion

    def respond(request):
        assert request.method == "GET"
        if request.url.path.endswith("/pulls/123"):
            calls.append("pr")
            if movement == "before" or (movement == "during" and len(calls) > 1):
                data = metadata(head={"sha": BASE, "ref": "newer"})
            elif movement == "large":
                data = metadata(changed_files=MAX_FILES + 1)
            elif movement in {"closed", "merged"}:
                data = metadata(state="closed", merged=movement == "merged")
            else:
                data = metadata()
        elif request.url.path.endswith(f"/commits/{HEAD}/check-runs"):
            calls.append("checks")
            if movement == "limited":
                return httpx.Response(429)
            data = {
                "total_count": 2 if movement == "partial" else 1,
                "check_runs": [{"head_sha": HEAD, "name": "test", "conclusion": "success"}],
            }
        else:
            assert request.url.path.endswith(f"/commits/{HEAD}/status")
            calls.append("statuses")
            data = {"sha": HEAD, "statuses": [], "total_count": 0}
        return httpx.Response(200, json=data)

    @asynccontextmanager
    async def fixture(token):
        assert token == "test-read"
        async with httpx.AsyncClient(base_url="https://api.github.com", transport=httpx.MockTransport(respond)) as client:
            yield client

    calls = []
    monkeypatch.setattr(pull_reader, "_client", fixture)
    evidence = asyncio.run(pull_reader.read_head_checks(REF, token="test-read", expected=HEAD))
    assert evidence["published_head"] == HEAD
    assert check_conclusion(evidence) == ("success" if movement in {"same", "large"} else "unknown")
    if movement in {"before", "during"}:
        assert evidence["head"] == BASE and not evidence["checks"] and evidence["warnings"]
    if movement in {"before", "closed", "merged"}:
        assert calls == ["pr"]
    elif movement == "limited":
        assert calls == ["pr", "checks"]
    else:
        assert calls == ["pr", "checks", "statuses", "pr"]


def unified(name="lib/parser.py", *, blob="dddddddddd", body="@@ -1 +1 @@\n-old\n+new\n"):
    return (f"diff --git a/{name} b/{name}\nindex cccccccccc..{blob} 100644\n"
            f"--- a/{name}\n+++ b/{name}\n{body}").encode()


def test_one_extra_read_recovers_two_files_at_the_same_revision_and_keeps_the_original_order():
    data = metadata(changed_files=3, additions=3, deletions=3)
    files = [file(patch=None), file("tests/a.py"), file("uv.lock", patch="@@ -1 +1 @@\n-old")]
    body = unified("uv.lock") + unified("tests/a.py") + unified()
    saved, requests = read(data, files, body, data, *no_checks())
    assert len(requests) == 6 and requests[2] == requests[0] == requests[3]
    assert saved.summary["recovered_diffs"] == 2 and saved.summary["missing_diffs"] == 0
    assert [item["path"] for item in saved.files] == [item["filename"] for item in files]
    assert [item.get("recovered", False) for item in saved.files] == [True, False, True]
    assert all(item["patch"] == file()["patch"] for item in saved.files)
    actual, calls = read(data, *no_checks(), previous=saved)
    assert actual.files == saved.files and len(calls) == 3


@pytest.mark.parametrize("raw", [
    unified("different.py"), unified(blob="bbbbbbbbbb"), unified(blob="dd"),
    unified(body="@@ -1,2 +1,2 @@\n-old\n+new\n"), unified(body="@@ -1 +1 @@\n-old\n+new"),
    unified(body="@@ -1 +1 @@\n-old\n+\x00\n"), unified(body="@@ -3,2 +3,2 @@\n-old\n-b\n+new\n+c\n"),
    unified().replace(b"+++ b/lib", b"+++ b/src"), unified().replace(b"+new", b"+\xff"),
    unified() * 2, b"Binary files differ\n", httpx.Response(200, text="wrong media type"),
    httpx.Response(403), httpx.Response(301, headers={"Location": "https://other.example"}),
])
def test_unverified_diff_keeps_the_gap_and_does_not_break_the_review(raw):
    snap, _ = read(metadata(), [file(patch=None)], raw, metadata(), *no_checks())
    assert snap.summary["missing_diffs"] == 1 and snap.summary["recovered_diffs"] == 0
    assert not snap.files[0]["patch"] and snap.files[0]["warning"]


def test_never_merge_a_fallback_from_a_moving_pr_or_an_indeterminate_blob():
    with pytest.raises(PullReadError, match="changed during"):
        read(metadata(), [file(patch=None)], unified(), metadata(head={"sha": BASE, "ref": "moved"}))
    for row in [file(patch=None, sha=None), file(patch=None, status="renamed", previous_filename="old.py")]:
        snap, requests = read(metadata(), [row], metadata(), *no_checks())
        assert len(requests) == 5 and snap.summary["missing_diffs"] == 1


def test_recovery_cannot_displace_existing_files_or_expose_masked_values(monkeypatch):
    data = metadata(changed_files=2, additions=2, deletions=2)
    rows = [file(patch=None), file("b")]
    body = unified(body="@@ -1 +1 @@\n-old\n+password=unsafe\n") + unified("b")
    saved, _ = read(data, rows, body, data, *no_checks())
    assert saved.summary["masked_diffs"] == 1 and "unsafe" not in str(saved)
    monkeypatch.setattr(pull_reader, "MAX_DIFF", len(file()["patch"].encode()))
    limited, _ = read(data, rows, body, data, *no_checks())
    assert limited.files[0]["patch"] is None and limited.files[1]["patch"] == file()["patch"]
    assert limited.summary["missing_diffs"] == 1 and not limited.summary["recovered_diffs"]
    monkeypatch.setattr(pull_reader, "MAX_RESPONSE", 1000)
    large, _ = read(data, rows, body + b"x" * 1000, data, *no_checks())
    assert large.files[0]["patch"] is None


def test_manual_refresh_fills_an_older_gap_and_preserves_unrelated_file_fingerprints():
    data = metadata(changed_files=2, additions=2, deletions=2)
    rows = [file(patch=None), file("b")]
    saved, _ = read(data, rows, httpx.Response(503), data, *no_checks())
    assert saved.summary["retry_diff"]
    for legacy in (False, True):
        if legacy:
            del saved.summary["recovered_diffs"]
            del saved.summary["retry_diff"]
        newer, _ = read(data, rows, unified() + unified("b"), data, *no_checks(), previous=saved)
        assert newer.files[0]["fingerprint"] != saved.files[0]["fingerprint"] and newer.files[0]["recovered"]
        assert newer.files[1] == saved.files[1]
        assert newer.summary["changed"] == 0 and newer.summary["previous_head"] is None
        assert not newer.summary.get("retry_diff")
