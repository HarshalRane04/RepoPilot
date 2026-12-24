from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.api.routes.agent_handoff import DraftRequest
from app.services.implementation_agent import ImplementationAgent, ModelEdits, numbered_snippets
from app.services.line_edits import LineEdit, edited_files, replace_lines
from repopilot_contracts import ImplementationPlan


def span(start, end, content, path="lib/module.py"):
    return LineEdit(path=path, start_line=start, end_line=end, replacement=content)


def test_multiple_inclusive_edits_preserve_bytes_and_original_coordinates():
    original = {"lib/module.py": "a\r\nb\r\nc\r\nd\r\ne"}
    changes = [span(1, 1, "start\nmiddle\n"), span(4, 4, ""), span(5, 5, "other\n")]
    assert edited_files(original, changes)[0].content == "start\r\nmiddle\r\nb\r\nc\r\nother"
    assert edited_files(original, changes[::-1]) == edited_files(original, changes)
    assert original["lib/module.py"] == "a\r\nb\r\nc\r\nd\r\ne"
    assert replace_lines("a\nb\n", span(1, 2, "")) == ""
    assert replace_lines("a\na\na\n", span(2, 2, "b"), expected="a") == "a\nb\na\n"


@pytest.mark.parametrize("edits", [
    [span(1, 2, "x"), span(2, 3, "y")], [span(1, 1, "a")], [span(1, 1, "x", path="absent.py")],
    [span(1, 5, "a")], [span(1, 1, "é" * 60_000)],
])
def test_invalid_batch_is_rejected_without_mutating_other_source(edits):
    original = {"lib/module.py": "a\nb\nc\n"}
    with pytest.raises(ValueError):
        edited_files(original, edits)
    assert original["lib/module.py"] == "a\nb\nc\n"


def test_draft_cannot_mix_full_and_partial_content_for_one_path_or_override_the_plan():
    small = span(1, 1, "x")
    assert DraftRequest(plan=uuid4(), edits=[small]).files == []
    for options in ({}, {"edits": [small, small]}, {"edits": [small], "added_paths": [small.path]},
                    {"files": [{"path": small.path, "content": "unsafe"}], "edits": [small]},
                    {"edits": [small], "approved": True}):
        with pytest.raises(ValidationError):
            DraftRequest(plan=uuid4(), **options)


def test_model_cannot_choose_hidden_or_incomplete_lines_or_change_paths():
    path = "lib/module.py"
    rows, visible = numbered_snippets([{
        "path": path, "content": "abc\nab\n[REDACTED_SECRET]\ntrunc", "start_line": 34, "end_line": 37,
        "content_truncated": True, "line_count": 250,
    }])
    assert rows[0]["numbered_lines"] == "34|abc\n35|ab\n36|[REDACTED_SECRET]"
    edits = ModelEdits(summary="fix", edits=[span(34, 34, "q\nz"), span(35, 35, "y")])
    calls = edits.materialize(visible, {path}).tool_calls
    assert [(call.arguments["first_line"], call.arguments["old_text"]) for call in calls] == [(35, "ab"), (34, "abc")]
    for bad in [span(36, 36, "edit"), span(34, 37, ""), span(37, 37, "edit"), span(34, 34, "x", path="other.py")]:
        with pytest.raises(ValueError):
            ModelEdits(summary="bad", edits=[bad]).materialize(visible, {path})
    with pytest.raises(ValueError, match="changed"):
        replace_lines("this is different\n", span(1, 1, "x"), expected="expected")
    with pytest.raises(ValidationError):
        ModelEdits(summary="bad", tool_calls=[{"tool_name": "workspace.apply_patch"}])


def test_no_exploration_only_with_all_selected_files_in_actual_prompt():
    agent = ImplementationAgent()
    plan = ImplementationPlan(plan_id="p", issue_id="i", rollback_plan="Discard", files_to_modify=["a.py"],
                              files_to_inspect=["tests/test_a.py"])
    line = {"start_line": 1, "end_line": 1, "line_count": 1, "content": "x", "path": "a.py"}
    tests = {**line, "path": "tests/test_a.py"}
    assert agent._complete_context(plan, [line, tests])
    assert not agent._complete_context(plan, [line])
    for change in [{"content": "a" * 9_000}, {"line_count": 2}, {"content": "[REDACTED_SECRET]"}]:
        assert not agent._complete_context(plan, [{**line, **change}, tests])


def test_repeated_numbered_edit_does_not_replace_a_failed_check_with_a_write_error():
    path = "lib/module.py"
    visible = {(path, 1): "bad", (path, 2): "before"}
    already_applied = span(1, 1, "bad\r\n")
    retry = ModelEdits(summary="retry", edits=[already_applied])
    assert not retry.materialize(visible, {path}).tool_calls
    retry.edits.append(span(2, 2, "after"))
    calls = retry.materialize(visible, {path}).tool_calls
    assert [c.arguments["first_line"] for c in calls] == [2]
