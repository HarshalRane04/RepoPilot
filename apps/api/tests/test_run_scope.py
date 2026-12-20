import pytest

from app.services.run_scope import brief_scope


def scope(**changes):
    return brief_scope(**({
        "edited": None, "proposed": None, "planned": ["a.py", "b.py"], "tests": ["b.py", "test_b.py"],
        "commands": ["pytest", "ruff check ."], "directory": "tools",
    } | changes))


def test_summary_prioritizes_recorded_files_without_inferring_their_success():
    assert scope() == {
        "kind": "planned", "count": 3, "paths": ["a.py", "b.py", "test_b.py"],
        "commands": ["pytest", "ruff check ."], "command_count": 2, "directory": "tools", "command_source": "plan",
    }
    planned = [{"path": "a.py", "additions": 1, "deletions": 2, "content": "do not return"}]
    preview = scope(proposed=planned)
    assert preview["kind"] == "proposed" and preview["paths"] == ["a.py"]
    assert "do not return" not in str(preview)
    recorded = scope(proposed=planned, edited=[
        {"path": "b.py", "additions": 3, "deletions": 1},
        {"path": "c.py", "additions": 0, "deletions": 2},
    ])
    assert recorded["kind"] == "recorded" and recorded["paths"] == ["b.py", "c.py"]
    assert recorded["additions"] == recorded["deletions"] == 3
    assert scope(proposed=planned, edited=[])["count"] == 0


@pytest.mark.parametrize("changes", [
    [None], [{"path": "../bad\nmore"}], [{"path": "a", "additions": True, "deletions": 2}],
    [{"path": "a", "additions": 7}], [{"path": "a", "deletions": -1, "additions": 2}],
    [{"path": "a", "deletions": 2, "additions": 1}] * 2, "invalid",
])
def test_incomplete_records_never_claim_line_counts(changes):
    assert "additions" not in scope(edited=changes)


def test_long_activity_projection_is_bounded_and_deduplicated():
    value = scope(planned=["a.py"] * 4 + ["a" * 300] + [f"test_{i}" for i in range(25)],
                  tests=False, commands=[None, "bad\ncommand", "pytest", "pytest", "two", "three", "four"])
    assert value["count"] == 27 and len(value["paths"]) == 5
    assert len(value["paths"][1]) == 240
    assert value["commands"] == ["pytest", "two", "three"] and value["command_count"] == 4


def test_recorded_command_uses_result_not_plan_and_does_not_imply_a_pass():
    result = scope(edited=[], results=["python -m pytest", "python -m pytest"], result_directory="backend")
    assert result["command_source"] == "result" and result["commands"] == ["python -m pytest"]
    assert result["command_count"] == 1 and result["directory"] == "backend"
    assert "status" not in result
    assert scope(edited=[], results=["python -m pytest"])["directory"] is None
    assert scope(edited=[], results=[])["command_source"] == "plan"
