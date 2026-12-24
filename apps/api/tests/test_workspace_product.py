from __future__ import annotations

import asyncio
import hashlib
import subprocess
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from pydantic import ValidationError
from repopilot_contracts import SandboxCommandRequest, SandboxCommandResult, ValidationStatus

from app.api.routes import prompts
from app.api.routes.prompts import PromptSubmitRequest
from app.api.routes.repos import _canonicalize_repository_responses
from app.core.config import settings
from app.db.models import Issue, Plan, RepositoryIndex
from app.services.auth import CurrentUser
from app.services.change_review import package_preview, preview_change
from app.services.model_gateway import ModelProviderError
from app.services.local_projects import (
    SAMPLE_FILES, SAMPLE_PROMPT, ImportProject, SourceFile, local_project_blocker, read_plan_snapshot, read_snapshot, validate_files,
)
from app.services.planning import PlanningService, approved_plan_hash_matches, plan_approval_digest
from app.services.repository_summary import summarize_files
from app.services.sandbox import CapacityBusy, SandboxRunner
from app.services.security_envelope import stable_json_hash
from app.services.source_identity import source_identity, source_mode
from app.services.state_machine import can_transition
from app.services.tasks import task_reference
from app.services.workspace_evidence import recover_edits, snapshot_diff, text_snapshot, workspace_snapshot


def test_prompt_rejects_whitespace_and_malformed_repository_ids():
    for fields in [
        {"repository_id": str(uuid4()), "title": "      ", "prompt": "a valid task"},
        {"repository_id": str(uuid4()), "title": "title", "prompt": "          "},
        {"repository_id": "first", "title": "title", "prompt": "a valid task"},
    ]:
        with pytest.raises(ValidationError):
            PromptSubmitRequest.model_validate(fields)


@pytest.mark.parametrize(("failure", "hint"), [(ModelProviderError, "provider settings"), (ValueError, "snapshot")])
def test_failed_auto_planning_keeps_the_saved_task_and_hides_exception_details(monkeypatch, failure, hint):
    repo = SimpleNamespace(id=uuid4())
    request = PromptSubmitRequest(repository_id=repo.id, title="Fix pagination", prompt=SAMPLE_PROMPT, auto_plan=True)
    issue = Issue(id=uuid4(), title=request.title, number=-1, status="agent_ready")
    run = SimpleNamespace(id=uuid4(), state="PLAN")
    db = AsyncMock()
    monkeypatch.setattr(prompts, "require_repository_access", AsyncMock(return_value=repo))
    monkeypatch.setattr(prompts, "current_index", AsyncMock())
    monkeypatch.setattr(prompts, "require_indexed_source", lambda _: None)
    monkeypatch.setattr(prompts, "create_task", AsyncMock(return_value=(issue, True)))
    monkeypatch.setattr(prompts, "triage_task", AsyncMock(return_value=(run, {})))

    async def fail_planning(*args, **kwargs):
        db.commit.assert_awaited_once()
        raise failure("private diagnostic")

    monkeypatch.setattr(PlanningService, "generate_plan", fail_planning)
    result = asyncio.run(prompts.submit_prompt(request, db=db, current_user=CurrentUser("operator", "owner")))
    db.rollback.assert_awaited_once()
    assert result["status"] == "accepted" and result["issue"]["id"] == str(issue.id)
    assert result["plan"] is None and hint in result["plan_error"]
    assert "private diagnostic" not in repr(result)


def test_written_task_reference_does_not_point_to_a_github_issue():
    assert task_reference(-24) == "task T-24"
    assert task_reference(24) == "issue #24"
    issue = Issue(id=uuid4(), number=-1, title="Fix the extra page", body_text=SAMPLE_PROMPT + "\nValidate with ruff check .")
    plan = PlanningService()._build_plan(issue=issue, context_citations=["pagination.py:1-5"])
    assert plan.files_to_modify == ["pagination.py"]
    assert plan.commands_to_run == ["pytest", "ruff check ."]
    assert "T-1" in plan.summary


def test_approval_covers_source_and_exact_imported_patch():
    plan = Plan(id=uuid4(), issue_id=uuid4(), version=1, plan_json={
        "issue_id": str(uuid4()), "files_to_modify": ["main.py"], "rollback_plan": "Discard workspace",
        "source": {"commit_sha": "a" * 40}, "proposal": {"patch_hash": "b" * 64},
    })
    plan.plan_json["approved_plan_hash"] = plan_approval_digest(plan)
    assert approved_plan_hash_matches(plan)
    plan.plan_json["source"]["commit_sha"] = "c" * 40
    assert not approved_plan_hash_matches(plan)
    plan.plan_json["source"]["commit_sha"] = "a" * 40
    plan.plan_json["proposal"]["patch_hash"] = "d" * 64
    assert not approved_plan_hash_matches(plan)


def test_local_data_is_distinct_from_github_even_for_equal_names():
    assert source_mode("local-prompts") == source_mode("local:snapshot") == "local"
    assert source_mode("oauth:22") == "oauth_discovery"
    assert source_mode("22") == "github_app"
    grouped = _canonicalize_repository_responses([
        {"owner": "local", "name": "demo", "id": key, "source_mode": mode, "installation_id": key}
        for key, mode in [("first", "local"), ("second", "local"), ("third", "github_app")]
    ])
    assert len(grouped) == 3
    assert all(len(item["alias_ids"]) == 1 for item in grouped)


@pytest.mark.parametrize("option", [
    {"environment": "production"}, {"github_writes_enabled": True},
    {"embedding_source_transfer_enabled": True}, {"sandbox_backend": "local"},
])
def test_local_snapshots_have_clear_boundaries(option):
    config = settings.model_copy(update={
        "environment": "local", "github_writes_enabled": False,
        "embedding_source_transfer_enabled": False, "sandbox_backend": "remote",
    })
    assert local_project_blocker(config) is None
    assert local_project_blocker(config.model_copy(update=option))


@pytest.mark.parametrize("path", [
    "../app.py", "/etc/file.py", "a//b.py", ".git/config.json", ".env.json", "./index.ts", "public/../a.py",
    "src\\app.py", "a\nb.py", "node_modules/core/index.ts", "vendor/api.go", "credentials.json",
    "public/.hidden.json", "dist/app.ts", "key.pem", "a.min.js", "secrets/cache.py", "CON:repo.py",
])
def test_snapshot_paths_fail_closed(path):
    with pytest.raises(ValueError):
        validate_files([SourceFile(path=path, content="test")])


@pytest.mark.parametrize("content", ["abc\x00", "\u202e", 'password = "private"', '"token": "private"', "é" * 60_000])
def test_snapshot_rejects_binary_suspected_secrets_and_oversized_unicode(content):
    with pytest.raises(ValueError):
        validate_files([SourceFile(path="main.py", content=content)])


def test_selected_git_source_is_validated_and_part_of_approval():
    version = {"path": "test_cap.py", "content": "assert cap(8) == 5"}
    payload = {"name": "project", "files": [{"path": "main.py", "content": "cap = 4"}], "base_sha": "a" * 40}
    change = {"title": "Check cap", "command": "pytest", "files": [version], "added_paths": ["test_cap.py"],
              "checkout": "worktree", "untracked_paths": ["test_cap.py"], "omitted_untracked": 1}
    selected = ImportProject(**payload, proposal=change).proposal
    assert selected.origin() == {"checkout": "worktree", "untracked_paths": ["test_cap.py"], "omitted_untracked": 1}
    plan = Plan(id=uuid4(), issue_id=uuid4(), version=1, plan_json={
        "issue_id": str(uuid4()), "files_to_modify": ["test_cap.py"], "rollback_plan": "Discard workspace",
        "proposal": {**selected.origin(), "patch_hash": "b" * 64},
    })
    plan.plan_json["approved_plan_hash"] = plan_approval_digest(plan)
    assert approved_plan_hash_matches(plan)
    plan.plan_json["proposal"]["omitted_untracked"] = 0
    assert not approved_plan_hash_matches(plan)
    for invalid in [
        {"head_sha": "b" * 40}, {"checkout": "staged"}, {"checkout": None}, {"untracked_paths": ["other.py"]},
        {"untracked_paths": ["test_cap.py"] * 2}, {"omitted_untracked": -1}, {"omitted_untracked": True},
    ]:
        with pytest.raises(ValidationError):
            ImportProject(**payload, proposal={**change, **invalid})


def test_snapshot_file_limits_collisions_and_constraints():
    valid = [SourceFile(path=key, content=value) for key, value in SAMPLE_FILES.items()]
    assert validate_files(valid) == SAMPLE_FILES
    for addition in ["Pagination.py", "pagination.py/child.py"]:
        with pytest.raises(ValueError):
            validate_files([*valid, SourceFile(path=addition, content="extra")])
    with pytest.raises(ValueError):
        validate_files([SourceFile(path=f"{i}.py", content="x" * 99_999) for i in range(7)])
    with pytest.raises(ValidationError):
        ImportProject(name="project", files=valid, proposal={"files": valid, "title": "Title", "command": "run arbitrary"})


def test_snapshot_manifest_rejects_drift_and_new_links(monkeypatch, tmp_path):
    root = tmp_path / "snapshot"
    root.mkdir()
    monkeypatch.setattr(settings, "repository_workspace_root", str(tmp_path))
    for name, content in SAMPLE_FILES.items():
        (root / name).write_text(content)
    index = RepositoryIndex(source_path=str(root), chunks_indexed=3, metadata_json={"snapshot_sha256": stable_json_hash(SAMPLE_FILES)})
    assert read_snapshot(index) == SAMPLE_FILES
    index.repository_id, index.content_fingerprint, index.commit_sha = uuid4(), "v1", "d" * 40
    plan = Plan(plan_json={"source": source_identity(index)})
    assert read_plan_snapshot(index, plan) == SAMPLE_FILES
    for field in ("repository_id", "commit_sha", "content_fingerprint"):
        changed = Plan(plan_json={"source": {**source_identity(index), field: "v2"}})
        with pytest.raises(ValueError, match="changed after planning"):
            read_plan_snapshot(index, changed)
    (root / "pagination.py").write_text("changed")
    with pytest.raises(ValueError, match="changed on disk"):
        read_snapshot(index)
    (root / "link.py").symlink_to(root / "test_pagination.py")
    with pytest.raises(ValueError, match="link"):
        read_snapshot(index)
    assert "link.py" not in workspace_snapshot(root)


def test_binary_files_keep_their_digest_without_becoming_editable_text(tmp_path):
    data = b"\xff\xfe\xcc"
    (tmp_path / "binary.py").write_bytes(data)
    (tmp_path / "nul.py").write_bytes(b"data\x00")
    (tmp_path / "empty.py").write_bytes(b"")
    files = workspace_snapshot(tmp_path)
    assert files["binary.py"]["sha256"] == hashlib.sha256(data).hexdigest()
    assert "content" not in files["binary.py"] and "content" not in files["nul.py"]
    assert files["empty.py"]["content"] == ""


def test_proposal_preview_matches_later_workspace_capture():
    changed = {"pagination.py": SAMPLE_FILES["pagination.py"].replace("total // size + 1", "(total + size - 1) // size")}
    expected = snapshot_diff(text_snapshot(SAMPLE_FILES), text_snapshot({**SAMPLE_FILES, **changed}))
    assert preview_change(SAMPLE_FILES, changed) == expected
    for edits in [{}, {"other.py": "not present"}, {"pagination.py": SAMPLE_FILES["pagination.py"]}]:
        with pytest.raises(ValueError):
            preview_change(SAMPLE_FILES, edits)
    with pytest.raises(ValueError):
        preview_change({"auth/signin.py": "original"}, {"auth/signin.py": "edit"})


def test_export_is_git_applicable_including_missing_newlines_and_crlf(tmp_path: Path):
    before = {"a.py": "--old", "a b.txt": "before\r\n", "drop.py": "x\n", "nothing.txt": ""}
    after = {"a.py": "++new", "a b.txt": "after\r\n", "new.txt": "added", "empty.py": ""}
    for path, content in before.items():
        (tmp_path / path).write_bytes(content.encode())
    diff = snapshot_diff(text_snapshot(before), text_snapshot(after))
    assert not diff["truncated"]
    assert next(c for c in diff["changed_files"] if c["path"] == "a.py") == {
        "path": "a.py", "change_type": "modify", "additions": 1, "deletions": 1,
    }
    for args in [("apply", "--check"), ("apply",)]:
        subprocess.run(["git", *args], cwd=tmp_path, input=diff["diff"].encode(), check=True)
    assert {f.name: f.read_bytes().decode() for f in tmp_path.iterdir()} == after


def test_missing_bytes_and_diff_caps_never_emit_an_incomplete_patch():
    for after in [{"binary.bin": {"sha256": "bad"}}, text_snapshot({"large.txt": "x" * 250_000})]:
        result = snapshot_diff({}, {**text_snapshot({"a.py": "small"}), **after})
        assert result["truncated"] and result["diff"] == ""
        assert len(result["changed_files"]) == 2


def test_validation_capacity_retries_only_explicit_refusal(monkeypatch):
    request = SandboxCommandRequest(workspace_path="/tmp", command="pytest")
    runner = SandboxRunner()
    busy = CapacityBusy(command="pytest", status=ValidationStatus.BLOCKED, duration_ms=0)
    failure = SandboxCommandResult(command="pytest", status=ValidationStatus.BLOCKED, duration_ms=50, blocked_reason="Unknown result")
    results = [busy, failure, busy]
    attempts = []

    async def wait(attempt):
        attempts.append(attempt)
        return True

    async def no_delay(_seconds):
        return None

    monkeypatch.setattr(asyncio, "sleep", no_delay)
    monkeypatch.setattr(runner, "run_command", lambda *_a, **_kw: results.pop(0))
    assert asyncio.run(runner.run_command_async(request, run_id=uuid4(), on_wait=wait)) == failure
    assert results == [busy]
    assert attempts == [1]


def test_review_is_separate_from_ci_and_remote_publication():
    assert can_transition("RUN_SECURITY_CHECKS", "PUBLISH_REVIEW")
    assert can_transition("PUBLISH_REVIEW", "OPEN_DRAFT_PR")
    assert can_transition("OPEN_DRAFT_PR", "LOCAL_REVIEW")
    assert can_transition("LOCAL_REVIEW", "LOCAL_REVIEWED")
    assert not can_transition("LOCAL_REVIEW", "READY_FOR_REVIEW")
    assert not can_transition("LOCAL_REVIEWED", "OPEN_DRAFT_PR")
    assert not can_transition("CANCELLED", "LOCAL_REVIEW")


def test_summary_counts_distinct_paths_and_preserves_framework_priority():
    assert summarize_files(["main.py", "tests/test_page.py", "tests/test_page.py", "ui.ts"], ["astro", "import fastapi"]) == {
        "test_file_count": 1, "language": "Python", "framework": "FastAPI",
    }


@pytest.mark.parametrize(("before", "after"), [
    ("a\nb\n", "a\nc\n"),
    ("a\nb", "a\nc"),
    ("a", "a\n"),
    ("", "new line"),
    ("one line\n", ""),
    ("two\nlines\n", "two\nlines\nthree"),
    ("初\n☁️\n", "初\nnew ☁️\n"),
    ("a\r\nb\r\n", "a\r\nc\r\n"),
    ("a\r\nb\r\n", "a\nb\n"),
    ("0\n" * 20, "1\n" + "0\n" * 18 + "2\n"),
    ("old\n", "diff --git a/fake b/fake\n@@ +1 @@\n\\ No newline at end of file\n"),
])
def test_recover_edits_preserves_exact_text_and_never_modifies_the_pinned_source(before, after):
    original = {"src/a file.txt": before, "file2.py": "print('previous')\n", "untouched.txt": "kept"}
    edits = {"src/a file.txt": after, "file2.py": "print('next')\n"}
    patch = {**preview_change(original, edits), "origin": "captured", "verified": True}
    assert recover_edits(original, patch) == edits
    assert original["src/a file.txt"] == before
    assert original["file2.py"] == "print('previous')\n"


def test_recover_edits_rejects_drift_and_incomplete_evidence():
    original = {"f.py": "a\nb\n"}
    patch = {**preview_change(original, {"f.py": "a\nc\n"}), "origin": "captured", "verified": True}
    for invalid in (
        {"origin": "proposed"}, {"verified": False}, {"patch_hash": "f" * 64}, {"diff": ""},
        {"diff": patch["diff"].replace("+c", "+changed")}, {"diff": patch["diff"].replace("1,2", "1,3")},
        {"diff": patch["diff"].replace("b/f.py", "b/other.py")}, {"diff": patch["diff"] + "!\n"},
        {"changed_files": [{**patch["changed_files"][0], "additions": 3}]},
        {"changed_files": [{"path": "f.py", "change_type": "create"}]},
    ):
        with pytest.raises(ValueError):
            recover_edits(original, {**patch, **invalid})
    with pytest.raises(ValueError):
        recover_edits({"f.py": "a\nb\ndrift\n"}, patch)


@pytest.mark.parametrize("content", ["assert True", "assert True\n", "a\r\nb\r\n", ""])
def test_explicit_new_file_can_be_previewed_restored_and_applied(tmp_path, content):
    source = {"calc.py": "before\n"}
    edits = {"tests/new test.py": content, "calc.py": "after\n"}
    preview = preview_change(source, edits, ["tests/new test.py"])
    assert preview == snapshot_diff(text_snapshot(source), text_snapshot(edits))
    assert [f["change_type"] for f in preview["changed_files"]] == ["modify", "create"]
    assert recover_edits(source, {**preview, "verified": True, "origin": "captured"}) == edits
    (tmp_path / "calc.py").write_bytes(b"before\n")
    subprocess.run(["git", "apply", "-"], cwd=tmp_path, input=preview["diff"].encode(), capture_output=True, check=True)
    assert {p: (tmp_path / p).read_bytes().decode() for p in edits} == edits


@pytest.mark.parametrize(("path", "added"), [
    ("typo.py", []), ("calc.py", ["calc.py"]), ("test.py", ["test.py", "test.py"]),
    ("caLc.py", ["caLc.py"]), ("calc.py/file.py", ["calc.py/file.py"]), ("docs.py", ["docs.py"]),
    ("../invalid.py", ["../invalid.py"]), ("secrets.py", ["secrets.py"]),
])
def test_new_file_must_be_exactly_declared_and_safe(path, added):
    with pytest.raises(ValueError):
        preview_change({"calc.py": "old", "docs.py/example.py": "x"}, {path: "changed"}, added)


def test_repaired_checkout_keeps_initial_omissions_separate_from_the_current_revision():
    from app.services.change_review import original_selection

    scope = {"checkout": "worktree", "untracked_paths": ["test_cap.py"], "omitted_untracked": 2,
             "omitted_manifests": 1, "excluded_changes": 3}
    first = Plan(id=uuid4(), issue_id=uuid4(), version=1, plan_json={
        "proposal": {**scope, "patch_hash": "a" * 64, "run_id": str(uuid4()), "artifact_id": "private"},
    })
    assert not original_selection(None)
    assert original_selection(first) == scope
    second = Plan(id=uuid4(), issue_id=first.issue_id, version=2, plan_json={
        "issue_id": str(first.issue_id), "files_to_modify": ["cap.py"], "rollback_plan": "Discard workspace",
        "proposal": {"revised_from": original_selection(first), "patch_hash": "b" * 64},
    })
    assert original_selection(second) == scope
    second.plan_json["approved_plan_hash"] = plan_approval_digest(second)
    assert approved_plan_hash_matches(second)
    second.plan_json["proposal"]["revised_from"]["omitted_manifests"] = 0
    assert not approved_plan_hash_matches(second)

    # Origin on a revision is never accepted from the browser or connector.
    with pytest.raises(ValidationError):
        ImportProject(name="test", files=[{"path": "cap.py", "content": "old"}], proposal={
            "title": "Change cap", "files": [{"path": "cap.py", "content": "new"}],
            "command": "pytest", "revised_from": scope,
        })


def test_package_preview_only_discloses_selected_hooks_at_the_pinned_root():
    path = "services/web/package.json"
    original = {path: '{"scripts":{"test":"old"}}', "package.json": '{"scripts":{"test":"unrelated"}}'}
    edits = {path: '{"scripts":{"test":"node --test","pretest":"setup","posttest":"teardown","deploy":"unrelated"}}'}
    assert package_preview(original, edits, "services/web", ["pytest"]) is None
    assert package_preview(original, edits, "services/web", ["npm test", "npm run lint"]) == {
        "path": path, "state": "ready", "changed": True,
        "scripts": {"pretest": "setup", "test": "node --test", "posttest": "teardown"},
    }
    assert package_preview(original, {}, "other", ["npm test"])["state"] == "missing"
    for malformed in ["{", "null", "[]", '{"scripts":null}', '{"scripts":[]}', '{"scripts":{"test":"\\ud800"}}']:
        assert package_preview({}, {path: malformed}, "services/web", ["npm test"])["state"] == "invalid"
    oversized = '{"scripts":{"test":"' + "x" * 501 + '"}}'
    assert package_preview({path: oversized}, {}, "services/web", ["npm test"])["scripts"] == {"test": None}
