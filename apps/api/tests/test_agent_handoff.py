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
