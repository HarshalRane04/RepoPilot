import os
from pathlib import Path
from uuid import uuid4

import pytest

from app.services.change_review import preview_change
from app.services.checkout_return import checkout_files, content_hashes
from scripts import repopilot


def build(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict:
    for name in list(os.environ):
        if name.startswith("GIT_"):
            monkeypatch.delenv(name)
    original = {"main.py": "def cap(n):\n    return n\n", "tests/old.py": "assert True\n"}
    imported = {"main.py": "def cap(n):\n    return min(4, n)\n", "tests/new cap.py": "assert cap(8) == 5\n"}
    result = {**imported, "main.py": "def cap(n):\n    return min(5, n)\n"}
    (tmp_path / "tests").mkdir()
    for name, content in original.items():
        (tmp_path / name).write_bytes(content.encode())
    repopilot.git(tmp_path, "init", "-q", "--initial-branch=main")
    repopilot.git(tmp_path, "config", "core.autocrlf", "false")
    repopilot.git(tmp_path, "config", "core.hooksPath", "/dev/null")
    repopilot.git(tmp_path, "add", ".")
    commit(tmp_path)
    patch = {**preview_change(original, result, ["tests/new cap.py"]), "origin": "captured", "verified": True}
    payload = {
        "version": 1, "base": repopilot.resolve_commit(tmp_path, "HEAD"), "tip": None, "run": str(uuid4()),
        "patch": patch["patch_hash"], "original": content_hashes(original), "imported": content_hashes(imported),
        "files": checkout_files(original, patch),
    }
    monkeypatch.setattr(repopilot, "fetch_review", lambda *_: payload)
    return payload


def commit(root):
    repopilot.git(root, "-c", "user.name=Test", "-c", "user.email=test@example.test", "-c", "commit.gpgsign=false",
                  "commit", "-qm", "version")


def receive(root, payload, apply=False, output=None):
    repopilot.receive(root, payload["run"], payload["patch"], 8000, apply=apply, output=output)


def test_return_recognizes_first_export_and_changes_only_remaining_bytes(tmp_path, monkeypatch, capsys):
    review = build(tmp_path, monkeypatch)
    main, added = tmp_path / "main.py", tmp_path / "tests/new cap.py"
    main.write_text("def cap(n):\n    return min(5, n)\n")
    repopilot.git(tmp_path, "add", "main.py")
    main.write_text("def cap(n):\n    return min(4, n)\n")
    added.write_text("assert cap(8) == 5\n")
    staged = repopilot.git(tmp_path, "ls-files", "-s")
    extra = tmp_path / "separate.py"
    extra.write_text("unrelated")
    receive(tmp_path, review)
    assert "Preview only" in capsys.readouterr().out
    correction = tmp_path / "remaining.diff"
    receive(tmp_path, review, output=correction)
    assert "tests/" not in correction.read_text()
    assert "return min(4, n)" in main.read_text()
    assert correction.stat().st_mode & 0o777 == 0o600
    with pytest.raises(FileExistsError):
        receive(tmp_path, review, output=correction)
    assert "min(4," in main.read_text()
    previous_inode = added.stat().st_ino
    receive(tmp_path, review, apply=True)
    assert main.read_text() == review["files"]["main.py"]
    receive(tmp_path, review, apply=True)
    assert "Already matches the reviewed result" in capsys.readouterr().out
    assert added.stat().st_ino == previous_inode
    assert repopilot.git(tmp_path, "ls-files", "-s") == staged
    assert extra.read_text() == "unrelated"


def test_return_applies_in_clean_checkout_and_refuses_later_head(tmp_path, monkeypatch):
    review = build(tmp_path, monkeypatch)
    receive(tmp_path, review, apply=True)
    assert all((tmp_path / name).read_bytes() == content.encode() for name, content in review["files"].items())
    repopilot.git(tmp_path, "add", ".")
    commit(tmp_path)
    with pytest.raises(ValueError, match="HEAD changed"):
        receive(tmp_path, review, apply=True)


@pytest.mark.parametrize("name", ["main.py", "tests/new cap.py", "tests/old.py"])
def test_drift_in_original_or_edited_paths_stops_every_write(tmp_path, monkeypatch, name):
    review = build(tmp_path, monkeypatch)
    (tmp_path / name).write_text("another edit")
    before = {path: path.read_bytes() for path in tmp_path.rglob("*.py")}
    with pytest.raises(ValueError, match="Other work|Unrecognized"):
        receive(tmp_path, review, apply=True)
    assert {path: path.read_bytes() for path in tmp_path.rglob("*.py")} == before


def test_return_revalidates_files_after_git_check(tmp_path, monkeypatch):
    review = build(tmp_path, monkeypatch)
    git = repopilot.git

    def race(*args, **kwargs):
        result = git(*args, **kwargs)
        if "--check" in args:
            (tmp_path / "main.py").write_text("late update")
        return result

    monkeypatch.setattr(repopilot, "git", race)
    with pytest.raises(ValueError, match="Unrecognized"):
        receive(tmp_path, review, apply=True)
    assert (tmp_path / "main.py").read_text() == "late update"
    assert not (tmp_path / "tests/new cap.py").exists()


def test_return_rejects_symlinks_and_unrelated_git_environments(tmp_path, monkeypatch):
    review = build(tmp_path, monkeypatch)
    new_path = tmp_path / "tests/new cap.py"
    new_path.symlink_to(tmp_path / "tests/old.py")
    with pytest.raises(ValueError, match="link"):
        receive(tmp_path, review, apply=True)
    new_path.unlink()
    with pytest.raises(ValueError, match="Git root"):
        receive(tmp_path / "tests", review, apply=True)
    monkeypatch.setenv("GIT_INDEX_FILE", str(tmp_path / "other.index"))
    with pytest.raises(ValueError, match="Git hook"):
        receive(tmp_path, review, apply=True)


@pytest.mark.parametrize("name", ["/x.py", "../src.py", "MAIN.py", ".git/a.py", "main.py/nested.py", "secrets.py"])
def test_return_checks_every_path_before_disk_access(tmp_path, monkeypatch, name):
    review = build(tmp_path, monkeypatch)
    review["files"][name] = "new file"
    with pytest.raises(ValueError, match="paths"):
        receive(tmp_path, review, apply=True)


def test_return_recalculates_patch_hash_and_validates_input_identity(tmp_path, monkeypatch):
    review = build(tmp_path, monkeypatch)
    review["files"]["main.py"] = "other"
    with pytest.raises(ValueError, match="hash"):
        receive(tmp_path, review, apply=True)
    with pytest.raises(ValueError, match="hash"):
        repopilot.verify_review({**review, "files": {"tests/new cap.py": "changed"}})
    review["imported"]["main.py"] = "short"
    with pytest.raises(ValueError, match="Invalid"):
        repopilot.verify_review(review)


@pytest.mark.parametrize(("before", "after"), [
    (None, b""), (None, "£12\n".encode()), (b"old\r\n", b"new\r\n"), (b"old", b"new\n"),
    (b"main\nprevious", b"main\nnew"), (b"old", b""), (b"", b"new"),
])
def test_remaining_diff_roundtrip(tmp_path, before, after):
    name = "folder name/main file.py"
    (tmp_path / "folder name").mkdir()
    if before is not None:
        (tmp_path / name).write_bytes(before)
    delta = repopilot.file_delta(name, before, after)
    repopilot.git(tmp_path, "init", "-q")
    repopilot.git(tmp_path, "apply", "--check", "-", data=delta)
    repopilot.git(tmp_path, "apply", "-", data=delta)
    assert (tmp_path / name).read_bytes() == after


def helper_review(root, monkeypatch):
    review = build(root, monkeypatch)
    link = root / "tests/helper.py"
    link.symlink_to("./old.py")
    repopilot.git(root, "add", "tests/helper.py")
    commit(root)
    review["base"] = repopilot.resolve_commit(root, "HEAD")
    review["original"]["tests/helper.py"] = review["original"]["tests/old.py"]
    review["git_links"] = {"tests/helper.py": "tests/old.py"}
    return review


def test_apply_does_not_follow_or_edit_a_reviewed_git_link(tmp_path, monkeypatch):
    review = helper_review(tmp_path, monkeypatch)
    link, target = tmp_path / "tests/helper.py", tmp_path / "tests/old.py"
    before = (os.readlink(link), link.lstat().st_ino, target.stat().st_ino, target.read_bytes())
    receive(tmp_path, review, apply=True)
    receive(tmp_path, review, apply=True)
    assert before == (os.readlink(link), link.lstat().st_ino, target.stat().st_ino, target.read_bytes())
    assert "min(5" in (tmp_path / "main.py").read_text()
    assert not repopilot.git(tmp_path, "diff", "--cached")


@pytest.mark.parametrize("change", ["link", "index-link", "target", "index-target", "missing", "both", "edited", "chain", "unmapped", "type"])
def test_git_copy_return_aborts_before_writing_on_any_drift(tmp_path, monkeypatch, change):
    review = helper_review(tmp_path, monkeypatch)
    link, target = tmp_path / "tests/helper.py", tmp_path / "tests/old.py"
    if change in {"link", "index-link"}:
        link.unlink()
        link.symlink_to("../main.py")
        if change == "index-link":
            repopilot.git(tmp_path, "add", "tests/helper.py")
            link.unlink()
            link.symlink_to("./old.py")
    elif change in {"target", "index-target"}:
        target.write_text("pass")
        if change == "index-target":
            repopilot.git(tmp_path, "add", "tests/old.py")
            target.write_text("assert True\n")
    elif change == "missing":
        repopilot.git(tmp_path, "rm", "--cached", "tests/helper.py")
    elif change == "both":
        target.write_text("pass")
        review["original"]["tests/helper.py"] = review["original"]["tests/old.py"] = repopilot.digest(b"pass")
    elif change == "edited":
        review["imported"]["tests/helper.py"] = review["original"]["tests/helper.py"]
    elif change == "chain":
        review["git_links"]["tests/old.py"] = "tests/helper.py"
    elif change == "unmapped":
        del review["git_links"]
    else:
        review["git_links"] = {"tests/helper.py": []}
    with pytest.raises(ValueError):
        receive(tmp_path, review, apply=True)
    assert "min(" not in (tmp_path / "main.py").read_text()
    assert not (tmp_path / "tests/new cap.py").exists()
