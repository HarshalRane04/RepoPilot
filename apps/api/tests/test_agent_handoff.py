from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.api.routes.agent_handoff import DraftRequest, check_projection
from app.api.routes.integrations import is_local_owner
from app.core.config import settings
from app.db.models import Plan
from app.main import create_app
from app.services.auth import CurrentUser
from app.services.planning import approved_plan_hash_matches, implementation_plan_from_db, plan_approval_digest


def test_agent_provenance_is_part_of_approval_without_changing_the_model_contract():
    payload = {
        "issue_id": str(uuid4()), "files_to_modify": ["main.py"], "rollback_plan": "Discard workspace",
        "source": {"commit_sha": "a" * 40}, "proposal": {"patch_hash": "b" * 64}, "submitted_via": "mcp",
    }
    plan = Plan(id=uuid4(), issue_id=uuid4(), version=2, plan_json=payload)
    assert implementation_plan_from_db(plan).files_to_modify == ["main.py"]
    payload["approved_plan_hash"] = plan_approval_digest(plan)
    assert approved_plan_hash_matches(plan)
    del payload["submitted_via"]
    assert not approved_plan_hash_matches(plan)
    payload["unrecognized"] = "reject"
    with pytest.raises(ValidationError):
        implementation_plan_from_db(plan)


def test_check_projection_never_exposes_unverified_or_superseded_results_or_notes():
    data = {
        "run_id": str(uuid4()), "state": "LOCAL_REVIEW",
        "patch": {"verified": True, "origin": "captured", "patch_hash": "c" * 64,
                  "changed_files": [{"path": "x.py", "secret": "excluded"}], "diff": "excluded"},
        "validation": {"status": "passed"}, "scan": {"status": "passed"}, "progress": {"notes": "excluded"},
        "checks": [
            {"current": False, "command": "excluded"},
            {"current": True, "command": "pytest", "duration_ms": 80, "status": "passed", "summary": "excluded",
             "comparison": {"status": "passed", "artifact_id": "excluded"},
             "regression": {"status": "failed", "test_paths": ["test_x.py"], "reason": "excluded"}},
        ],
        "pr": {"ci_status": "passed", "local": True},
    }
    result = check_projection(data)
    assert "excluded" not in str(result) and result["github_ci"] is None and result["patch_verified"]
    assert len(result["checks"]) == 1
    assert result["checks"][0]["original_with_changed_tests"] == {"status": "failed", "test_paths": ["test_x.py"]}
    data["patch"]["verified"] = False
    result = check_projection(data)
    assert not result["patch_hash"] and not result["changed_files"] and not result["checks"]
    assert result["validation"] == result["security_scan"] == "unknown"


def test_check_projection_keeps_unrun_commands_separate_and_only_reports_matching_pr_checks():
    data = {
        "run_id": str(uuid4()), "state": "FAILED",
        "patch": {"verified": True, "origin": "captured", "patch_hash": "a" * 64},
        "validation": {"status": "failed"}, "scan": {"status": "not_run"},
        "checks": [{"current": True, "command": "python -m pytest", "duration_ms": 123, "status": "failed"}],
        "pending_commands": ["npm test"],
        "pr": {"local": False, "ci_status": "success", "github": {"published_head": "1" * 40, "head": "2" * 40}},
    }
    result = check_projection(data)
    assert result["github_ci"] is None
    assert result["pending_commands"] == ["npm test"]
    assert [c["command"] for c in result["checks"]] == ["python -m pytest"]
    data["pr"]["github"]["head"] = "1" * 40
    assert check_projection(data)["github_ci"] == "success"
    data["patch"]["verified"] = False
    assert not check_projection(data)["pending_commands"]


@pytest.mark.parametrize("field", ["command", "approve", "request_id", "issue_id", "plan_id", "title"])
def test_draft_never_accepts_agent_control_of_task_identity_or_approval(field):
    with pytest.raises(ValidationError):
        DraftRequest.model_validate({"plan": uuid4(), "files": [{"path": "test.py", "content": "x"}], field: "unexpected"})


def test_handoff_requires_a_local_owner(monkeypatch):
    monkeypatch.setattr(settings, "dev_header_auth_enabled", True)
    monkeypatch.setattr(settings, "environment", "local")
    owner = CurrentUser(username=settings.dev_auth_username, role="owner")
    assert is_local_owner(owner)
    assert not is_local_owner(CurrentUser(username=owner.username, role="admin"))
    assert not is_local_owner(CurrentUser(username=owner.username, role="owner", github_user_id="1"))
    monkeypatch.setattr(settings, "environment", "staging")
    assert not is_local_owner(owner)


def test_internal_api_error_has_cors_and_a_reference_without_private_inputs(monkeypatch, tmp_path):
    origin = "http://localhost:3001"
    monkeypatch.setattr(settings, "web_app_url", origin)
    monkeypatch.setattr(settings, "runtime_secrets_store_path", str(tmp_path / "store.json"))
    app = create_app()

    @app.get("/failed")
    async def failed():
        raise ValueError("a private input")

    client = TestClient(app, base_url="http://localhost:8000")
    response = client.get("/failed", headers={"Origin": origin})
    assert response.status_code == 500 and response.headers["access-control-allow-origin"] == origin
    assert "Reference " in response.json()["detail"] and "a private input" not in response.text


def test_selected_failure_excerpt_omits_irrelevant_or_sensitive_output():
    from app.services.handoff_failure import failure_lines

    text = "\n".join([
        "This text does not describe a test.", "\033[1mE       assert 5 == 0\033[0m", "E       assert 5 == 0",
        "FAIL token = hidden", "FAILED test_sample.py::test_auth - Authorization: bearer hidden",
        "Error: https://user@host", "Error: \u202eunsafe", "test_rates.py:8: AssertionError",
        "FAILED test_rates.py::test_fee[50-0] - assert 5 == 0",
    ])
    assert failure_lines(text) == [
        "E       assert 5 == 0", "test_rates.py:8: AssertionError", "FAILED test_rates.py::test_fee[50-0] - assert 5 == 0",
    ]
    bounded = failure_lines("\n".join(f"Error: item {n}" + "q" * 400 for n in range(50)))
    assert len(bounded) == 5 and all(len(line) == 220 for line in bounded)


def test_coding_connector_preserves_the_reviewed_order_and_cannot_replace_commands():
    from app.api.routes.agent_handoff import _proposable

    payload = {"files_to_modify": ["quote.py"], "policy_decision": {"decision": "allow"}}
    assert _proposable({**payload, "commands_to_run": ["pytest", "npm test"]})
    assert not _proposable({**payload, "commands_to_run": ["pytest", "python -m pytest"]})
    assert not _proposable({**payload, "commands_to_run": ["pytest", "arbitrary"]})
    with pytest.raises(ValidationError):
        DraftRequest(plan=uuid4(), files=[{"path": "quote.py", "content": "pass"}], additional_commands=["npm test"])


def test_repair_lines_keep_setup_context_and_exclude_variable_assignments():
    from app.services.handoff_failure import failure_lines

    lines = ["length_error = (", "E   fixture 'version' not found", *[
        f"FAILED tests/test_sizes.py::test_number[{n}] - AssertionError" for n in range(21)
    ], "ERROR tests/test_sizes.py::test_extra", "FAILED tests/test_signs.py::test_sign", "Error: password=hidden"]
    assert failure_lines(lines[0]) == []
    selected = failure_lines("\n".join(lines))
    assert len(selected) == 5
    assert lines[1] in selected and lines[2] in selected and lines[-3] in selected and lines[-2] in selected
    assert "hidden" not in str(selected) and "length_error" not in str(selected)


def test_repair_line_edits_preserve_existing_changes_and_track_added_paths():
    from app.services.agent_repair import Repair
    from app.services.line_edits import LineEdit

    repair = Repair({}, {"a.py": "old\n", "b.py": "1\n"}, {"a.py": "preserve\nbad\n", "new.py": "other\n"})
    changes, added = repair.revised([LineEdit(path="a.py", start_line=2, end_line=2, replacement="fixed")])
    assert {item.path: item.content for item in changes} == {"a.py": "preserve\nfixed\n", "new.py": "other\n"}
    assert added == ["new.py"]
    changes, added = repair.revised([LineEdit(path="a.py", start_line=1, end_line=2, replacement="old")])
    assert [item.path for item in changes] == added == ["new.py"]
    with pytest.raises(ValueError):
        repair.revised([LineEdit(path="a.py", start_line=3, end_line=3, replacement="new")])
    no_change = Repair({}, {"a.py": "old\n"}, {"a.py": "preserve\nbad\n"})
    with pytest.raises(ValueError):
        no_change.revised([LineEdit(path="a.py", start_line=1, end_line=2, replacement="old")])


def test_repair_cannot_take_agent_selected_file_contents_or_an_unpinned_attempt():
    selection = {"run": uuid4(), "digest": "a" * 64}
    line = {"path": "a.py", "start_line": 1, "end_line": 1, "replacement": "pass"}
    assert DraftRequest(plan=uuid4(), repair=selection, edits=[line]).repair.run == selection["run"]
    for bad in ({}, {"digest": "5" * 64}, {"run": uuid4()}, {**selection, "approval": "approved"}):
        with pytest.raises(ValidationError):
            DraftRequest(plan=uuid4(), repair=bad, edits=[line])
    with pytest.raises(ValidationError):
        DraftRequest(plan=uuid4(), repair=selection, files=[{"path": "a.py", "content": "pass"}])


@pytest.mark.parametrize("modify", ["command", "directory", "hash", "status", "artifact", "payload", "deleted", "id", "arguments", "none", "expanded"])
def test_repair_preview_checks_the_log_identity_and_content(monkeypatch, tmp_path, modify):
    import json
    from types import SimpleNamespace

    from app.services.agent_repair import check_excerpt
    from app.services.artifacts import ArtifactStore
    from app.services.security_envelope import stable_json_hash

    path = tmp_path / "test-log.json"
    run = uuid4()
    plan = Plan(id=uuid4(), issue_id=uuid4(), version=2, plan_json={"commands_to_run": ["pytest"], "working_directory": "."})
    # The worker stores the precise invocation, even for an approved shorthand.
    if modify == "expanded":
        plan.plan_json["commands_to_run"] = ["python -m pytest"]
    command = "python -m pytest" + (" --collect-only" if modify == "arguments" else "")
    data = {"command": command, "status": "failed", "patch_hash": "a" * 64, "sandbox_backend": "remote",
            "stdout": "FAILED tests/test_basic.py::test_zero\nError: private password=abc\n", "stderr": "",
            "summary": "exit_code=1", "working_directory": "."}
    record = SimpleNamespace(id=uuid4(), run_id=run, log_uri="file", evidence_hash=stable_json_hash(data), **data)
    artifact = SimpleNamespace(artifact_type="validation.log", run_id=run, deleted_at=None, uri="file", byte_size=100)
    data["evidence_hash"] = record.evidence_hash
    monkeypatch.setattr(ArtifactStore, "resolve_record", lambda self, obj: path)
    if modify == "command":
        plan.plan_json["commands_to_run"] = ["ruff check ."]
    elif modify == "directory":
        plan.plan_json["working_directory"] = "app"
    elif modify == "hash":
        record.patch_hash = "b" * 64
    elif modify == "status":
        record.status = "passed"
    elif modify == "artifact":
        artifact.artifact_type = "baseline.log"
    elif modify == "deleted":
        artifact.deleted_at = "removed"
    elif modify == "id":
        artifact.run_id = uuid4()
    elif modify == "payload":
        data["stdout"] = "FAILED altered test"
    path.write_text(json.dumps(data))
    if modify not in {"none", "expanded"}:
        with pytest.raises(ValueError, match="verified"):
            check_excerpt(plan, record, artifact)
        return
    payload = check_excerpt(plan, record, artifact)
    assert "password" not in str(payload)
    assert payload["command"] == "python -m pytest"
    assert payload["lines"] == ["FAILED tests/test_basic.py::test_zero"]
    assert payload["run"] == str(run) and payload["patch_hash"] == record.patch_hash
    assert len(payload["digest"]) == 64
