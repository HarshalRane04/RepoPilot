from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.services.attempt_comparison import compare_files, require_earlier
from app.services.workspace_evidence import recover_edits, snapshot_diff, text_snapshot


def patch(source, updated, *, origin="captured"):
    return {**snapshot_diff(text_snapshot(source), text_snapshot(updated)), "origin": origin, "verified": True}


def test_show_only_the_correction_without_repeating_the_whole_patch():
    source = {"a.py": "old\n", "b.py": "def f():\n    pass\n"}
    first = patch(source, {"a.py": "unchanged since v2\n", "b.py": "def f():\n    return []\n"})
    second = patch(source, {"a.py": "unchanged since v2\n", "b.py": "def f():\n    return [1]\n"}, origin="proposed")
    diff = compare_files(source, first, second)
    assert set(diff) == {"diff", "changed_files"}
    assert diff["changed_files"] == [{"path": "b.py", "change_type": "modify", "additions": 1, "deletions": 1}]
    assert "-    return []" in diff["diff"] and "+    return [1]" in diff["diff"]
    assert "a.py" not in diff["diff"] and "pass" not in diff["diff"]
    # A read-only preview must not make an unexecuted proposal eligible for checkout return.
    with pytest.raises(ValueError, match="captured"):
        recover_edits(source, second)


def test_added_files_reverts_and_different_newlines_compare_against_the_right_copy():
    base = {"main.py": "one\r\ntwo"}
    old = patch(base, {"main.py": "one\r\nthree", "tests/first.py": "first\n"})
    current = patch(base, {**base, "tests/other.py": "second\n"})
    result = compare_files(base, old, current)
    assert [c["change_type"] for c in result["changed_files"]] == ["modify", "delete", "create"]
    assert "-three\n\\ No newline at end of file" in result["diff"]
    assert "+two\n\\ No newline at end of file" in result["diff"]
    assert compare_files(base, current, current) == {"changed_files": [], "diff": ""}


@pytest.mark.parametrize("change", ["hash", "body", "source", "verified", "origin", "sensitive", "too_large"])
def test_damaged_or_partial_comparisons_never_expose_a_plausible_diff(change):
    source = {"a.py": "old\n"}
    old, new = patch(source, {"a.py": "prior\n"}), patch(source, {"a.py": "latest\n"})
    if change == "hash":
        old["patch_hash"] = "a" * 64
    if change == "body":
        new["diff"] = new["diff"].replace("latest", "different")
    if change == "source":
        source["a.py"] = "other"
    if change == "verified":
        new["verified"] = False
    if change == "origin":
        old["origin"] = "proposed"
    if change == "sensitive":
        new = patch(source, {"a.py": "lin_api_" + "fixture" * 12})
    if change == "too_large":
        old = patch(source, {"a.py": "first\n", "b.py": "a" * 80_000, "c.py": "b" * 80_000})
        new = patch(source, {"a.py": "second\n", "b.py": "c" * 80_000, "c.py": "d" * 80_000})
    with pytest.raises(ValueError):
        compare_files(source, old, new)


def test_only_choose_prior_attempts_from_the_same_task():
    now, task = datetime.now(timezone.utc), uuid4()
    current = SimpleNamespace(id=uuid4(), issue_id=task, started_at=now, plan_id=uuid4())
    old = SimpleNamespace(id=uuid4(), issue_id=task, started_at=now - timedelta(minutes=1), plan_id=uuid4())
    require_earlier(current, old)
    for a, b in ((old, current), (old, old)):
        with pytest.raises(ValueError):
            require_earlier(a, b)
    old.issue_id = uuid4()
    with pytest.raises(ValueError):
        require_earlier(current, old)
