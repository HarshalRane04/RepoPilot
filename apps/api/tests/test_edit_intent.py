"""Regression cases for decisions made before a run is dispatched."""

from pathlib import Path
from uuid import uuid4

import pytest
from repopilot_contracts import ImplementationPlan

from app.services.evidence_state import missing_commands
from app.core.config import settings
from app.db.models import Issue, RepositoryIndex
from app.services.change_review import prepare_local_edit
from app.services.edit_intent import explicit_replacement
from app.services.local_projects import SAMPLE_FILES, SAMPLE_PROMPT
from app.services.planning import PlanningService
from app.services.security_envelope import stable_json_hash


def context(tmp_path, monkeypatch, *, snapshot=True):
    monkeypatch.setattr(settings, "repository_workspace_root", str(tmp_path))
    root = tmp_path / "snapshot"
    root.mkdir()
    for name, content in SAMPLE_FILES.items():
        (root / name).write_text(content)
    index = RepositoryIndex(
        id=uuid4(), repository_id=uuid4(), source_path=str(root), chunks_indexed=3,
        metadata_json={"snapshot_sha256": stable_json_hash(SAMPLE_FILES)} if snapshot else {},
    )
    task = Issue(id=uuid4(), repository_id=index.repository_id, number=-1, title="Check paging", body_text=SAMPLE_PROMPT)
    plan = ImplementationPlan(
        plan_id=str(uuid4()), issue_id=str(task.id), files_to_modify=["pagination.py", "README.md"], tests_to_add=["test_pagination.py"],
        commands_to_run=["pytest"], rollback_plan="Discard copy.",
    )
    return task, index, plan


@pytest.mark.parametrize("snapshot", [True, False])
def test_preview_narrows_broad_target_to_one_unique_replacement(tmp_path, monkeypatch, snapshot):
    task, index, plan = context(tmp_path, monkeypatch, snapshot=snapshot)
    narrowed, data = prepare_local_edit(issue=task, index=index, plan=plan)
    preview = data["proposal"]
    assert preview["kind"] == "exact"
    assert len(preview["patch_hash"]) == 64
    assert narrowed.files_to_modify == ["pagination.py"]
    assert not narrowed.tests_to_add
    assert preview["changed_files"] == [{"path": "pagination.py", "change_type": "modify", "additions": 1, "deletions": 1}]
    assert (Path(index.source_path) / "pagination.py").read_text() == SAMPLE_FILES["pagination.py"]


def test_ambiguous_task_needs_edits_before_dispatch(tmp_path, monkeypatch):
    task, index, plan = context(tmp_path, monkeypatch)
    task.body_text = "Fix an off-by-one error in page_count. Zero gives a page. Validate with pytest."
    _, data = prepare_local_edit(issue=task, index=index, plan=plan)
    assert "execution_blocker" in data and "proposal" not in data


def test_latest_replacement_takes_priority_and_must_match(tmp_path, monkeypatch):
    task, index, plan = context(tmp_path, monkeypatch)
    _, original = prepare_local_edit(issue=task, index=index, plan=plan)
    _, revised = prepare_local_edit(
        issue=task, index=index, plan=plan, instructions="Replace `total // size + 1` with `-(-total // size)` in `pagination.py`.",
    )
    assert revised["proposal"]["replacement"]["new"] == "-(-total // size)"
    assert original["proposal"]["patch_hash"] != revised["proposal"]["patch_hash"]
    _, invalid = prepare_local_edit(
        issue=task, index=index, plan=plan, instructions="Replace `missing` with `something` in `pagination.py`.",
    )
    assert "execution_blocker" in invalid and "proposal" not in invalid


def test_validation_only_revision_preserves_scope_and_replaces_previous_command(tmp_path, monkeypatch):
    task, _, plan = context(tmp_path, monkeypatch)
    planner = PlanningService()
    revised = planner.revise_plan(issue=task, parent_plan=plan, instructions="Validate with ruff check .")
    assert revised.files_to_modify == plan.files_to_modify
    assert revised.commands_to_run == ["ruff check ."]
    changed = planner.revise_plan(issue=task, parent_plan=revised, instructions="Modify README.md only.")
    assert changed.files_to_modify == ["README.md"]
    assert changed.commands_to_run == ["ruff check ."]


def test_preflight_rejects_ambiguity_in_another_part_of_a_large_file(tmp_path, monkeypatch):
    task, index, plan = context(tmp_path, monkeypatch, snapshot=False)
    path = Path(index.source_path) / "pagination.py"
    path.write_text(SAMPLE_FILES["pagination.py"] + "#" * 12000 + "\n# total // size + 1\n")
    _, data = prepare_local_edit(issue=task, index=index, plan=plan)
    assert "execution_blocker" in data


def test_preflight_does_not_read_linked_files(tmp_path, monkeypatch):
    task, index, plan = context(tmp_path, monkeypatch, snapshot=False)
    file = Path(index.source_path) / "pagination.py"
    original = tmp_path / "outside.py"
    file.rename(original)
    file.symlink_to(original)
    _, data = prepare_local_edit(issue=task, index=index, plan=plan)
    assert "execution_blocker" in data


def test_text_matching_preserves_whitespace_and_quoting():
    path = "my project/module.py"
    before = 'title = "One  space"'
    after = 'title = "Two  spaces"'
    replacement = f"Replace `{before}` with `{after}` in `{path}`."
    snippets = [{"path": path, "content": before}]
    assert explicit_replacement(instructions=replacement, snippets=snippets) == (path, before, after)
    assert explicit_replacement(instructions=replacement + " " + replacement, snippets=snippets) is None
    assert explicit_replacement(instructions="Replace `title` with `heading`", snippets=snippets * 2) is None
    assert explicit_replacement(instructions="Replace `title` with `title`", snippets=snippets) is None


@pytest.mark.parametrize("cmd", ["pytest", "python -m pytest", "python3 -m pytest"])
def test_planned_check_is_not_listed_as_unrun_when_the_runner_uses_module_syntax(cmd):
    assert missing_commands([cmd, "ruff check ."], [], ["python -m pytest"]) == ["ruff check ."]
    assert missing_commands([cmd], [], ["python -m pytest tests"]) == [cmd]


def test_subdirectory_command_requires_a_recorded_alias_and_still_needs_a_result():
    planned = ["pytest lib/tests"]
    events = [{"approved_command": "python -m pytest lib/tests", "command": "python -m pytest tests"}]
    assert missing_commands(planned, events, []) == planned
    assert missing_commands(planned, [], ["python -m pytest tests"]) == planned
    assert missing_commands(planned, events, ["python -m pytest tests"]) == []
