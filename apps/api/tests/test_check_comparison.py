"""Use real snapshot and artifact files. Queue races are also exercised in workspace_smoke."""

import asyncio
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi import HTTPException
from repopilot_contracts import SandboxCommandResult, ValidationStatus

from app.api.routes import local
from app.api.routes.review import ComparisonRequest, compare_check
from app.core.config import settings
from app.db.models import (
    AgentRun, ArtifactRecord, CheckComparison, Issue, Plan, RepositoryIndex, SourceCheck, ValidationResult, utc_now,
)
from app.services import check_comparison as service
from app.services import original_check as origin
from app.services.artifacts import ArtifactStore
from app.services.auth import CurrentUser
from app.services.change_review import preview_change
from app.services.planning import plan_approval_digest
from app.services.security_envelope import stable_json_hash
from app.services.source_identity import source_identity
from app.services.tools.registry import _persist_validation_result


@pytest.fixture
def sample(tmp_path, monkeypatch):
    config = SimpleNamespace(
        environment="local", sandbox_backend="remote", github_writes_enabled=False,
        embedding_source_transfer_enabled=False,
    )
    monkeypatch.setattr(service, "effective_settings", lambda _: config)
    monkeypatch.setattr(service, "worker_status", AsyncMock(return_value="ok"))
    monkeypatch.setattr(settings, "enable_queue_dispatch", True)
    monkeypatch.setattr(settings, "repository_workspace_root", str(tmp_path))
    monkeypatch.setattr(settings, "artifact_store_root", str(tmp_path / "evidence"))
    root = tmp_path / "snapshot"
    (root / "lib").mkdir(parents=True)
    files = {"lib/test_calc.py": "def test_calc(): assert 2 + 2 == 4\n"}
    for path, content in files.items():
        (root / path).write_text(content)
    issue = Issue(id=uuid4(), repository_id=uuid4())
    index = RepositoryIndex(
        repository_id=issue.repository_id, source_path=str(root), chunks_indexed=1, commit_sha="a" * 40,
        metadata_json={"snapshot_sha256": stable_json_hash(files)}, content_fingerprint="c" * 16,
    )
    plan = Plan(id=uuid4(), issue_id=issue.id, approval_status="approved", plan_json={
        "issue_id": str(issue.id), "source": source_identity(index), "files_to_modify": ["lib/calc.py"],
        "commands_to_run": ["pytest lib/test_calc.py"], "rollback_plan": "Discard the local run",
    })
    plan.plan_json["approved_plan_hash"] = plan_approval_digest(plan)
    run = AgentRun(id=uuid4(), issue_id=issue.id, plan_id=plan.id, state="FAILED")
    rows = {Issue: issue, Plan: plan, AgentRun: run}
    db = SimpleNamespace(
        add=lambda row: rows.update({type(row): row}),
        get=AsyncMock(side_effect=lambda cls, _id, **kwargs: rows.get(cls)),
        scalar=AsyncMock(), commit=AsyncMock(), rollback=AsyncMock(),
    )
    monkeypatch.setattr(service, "current_index", AsyncMock(return_value=index))

    def log(directory="lib", command="python -m pytest test_calc.py"):
        _persist_validation_result(
            db, run_id=run.id, command=command, status=ValidationStatus.FAILED, duration_ms=14,
            working_directory=directory, summary="exit 1", stdout="1 failed", sandbox_backend="remote",
            patch_hash="b" * 64,
        )
        db.scalar.return_value = rows[ArtifactRecord]
        check = rows[ValidationResult]
        check.id = uuid4()
        return check

    return SimpleNamespace(
        db=db, check=log(), log=log, rows=rows, root=root, files=files, index=index, config=config, plan=plan,
    )


def request(sample, **overrides):
    args = {
        "validation_id": sample.check.id, "run_id": sample.check.run_id,
        "patch_hash": sample.check.patch_hash, "actor": "operator",
    }
    return asyncio.run(service.request_comparison(sample.db, **{**args, **overrides}))


@pytest.mark.parametrize("status,reason", [
    ("version mismatch", "different plan formats"), ("disabled", "Enable the worker"),
    ("unavailable", "unavailable"),
])
def test_unavailable_worker_blocks_new_claim_but_preserves_existing(sample, status, reason):
    first, _ = request(sample)
    service.worker_status.return_value = status
    assert request(sample) == (first, None)
    service.worker_status.assert_awaited_once()
    row = sample.rows[CheckComparison]
    row.status = "blocked"
    with pytest.raises(ValueError, match=reason):
        request(sample)
    assert row.status == "blocked"
    assert str(row.job_id) == first["job_id"]


def test_requires_an_admin_in_a_local_installation(sample):
    with pytest.raises(HTTPException) as error:
        asyncio.run(compare_check(
            sample.check.run_id, sample.check.id, ComparisonRequest(patch_hash=sample.check.patch_hash),
            sample.db, CurrentUser(username="reader", role="viewer"),
        ))
    assert error.value.status_code == 403
    sample.config.environment = "production"
    with pytest.raises(ValueError, match="local installation"):
        request(sample)
    assert CheckComparison not in sample.rows


def test_subdirectory_validation_uses_original_source_and_project_relative_arguments(sample):
    inputs = asyncio.run(service._inputs(sample.db, sample.check))
    assert inputs.files == sample.files
    assert inputs.command == "python -m pytest test_calc.py"
    assert inputs.directory == "lib"
    for name in ("../lib", "/root", "lib/..", "lib\\other", "other"):
        with pytest.raises(ValueError, match="directory"):
            asyncio.run(service._inputs(sample.db, sample.log(name)))


def test_rejects_unapproved_command_wrong_patch_or_wrong_run(sample):
    for bad in ({"patch_hash": "c" * 64}, {"run_id": uuid4()}):
        with pytest.raises(ValueError, match="selected patch"):
            request(sample, **bad)
    with pytest.raises(ValueError, match="not approved"):
        asyncio.run(service._inputs(sample.db, sample.log(command="npm test")))
    sample.plan.plan_json["commands_to_run"] = ["npm test"]
    with pytest.raises(ValueError, match="current approved plan"):
        request(sample)


def test_snapshot_and_log_must_still_match(sample):
    record = sample.rows[ArtifactRecord]
    sample.index.commit_sha = "d" * 40
    with pytest.raises(ValueError, match="same trusted"):
        request(sample)
    sample.index.commit_sha = "a" * 40
    sample.check.evidence_hash = "d" * 64
    with pytest.raises(ValueError, match="recorded command"):
        request(sample)
    ArtifactStore().resolve_record(record).write_text("{}")
    with pytest.raises(ValueError, match="log is missing"):
        request(sample)


@pytest.mark.parametrize("change", ["approval", "snapshot", "check"])
def test_worker_revalidates_before_running_queued_command(sample, monkeypatch, change):
    _, job = request(sample)
    row = sample.rows[CheckComparison]
    sample.db.scalar.side_effect = [row, sample.rows[ArtifactRecord], row] if change == "snapshot" else [row, row]
    if change == "approval":
        sample.plan.approval_status = "rejected"
    elif change == "snapshot":
        (sample.root / "lib/test_calc.py").write_text("print('different')")
    else:
        sample.check.evidence_hash = "changed"
    runner = AsyncMock()
    monkeypatch.setattr(service, "_execute", runner)
    with pytest.raises(ValueError):
        asyncio.run(service.compare_original(sample.db, job))
    runner.assert_not_awaited()
    assert row.status == "blocked"


def test_idempotent_claim_only_replaced_after_interruption(sample):
    first, job = request(sample)
    assert request(sample) == (first, None)
    row = sample.rows[CheckComparison]
    row.status = "running"
    row.started_at = utc_now() - timedelta(minutes=9)
    assert service.comparison_payload(row, sample.check)["status"] == "interrupted"
    second, replacement = request(sample)
    assert second["status"] == "queued" and replacement != job
    assert row.started_at is None
    sample.db.scalar.return_value = None
    assert asyncio.run(service.compare_original(sample.db, job)) == "skipped"


def test_late_result_cannot_complete_replacement_or_overwrite_patch(sample, monkeypatch):
    _, job = request(sample)
    row = sample.rows[CheckComparison]
    sample.db.scalar.side_effect = [row, sample.rows[ArtifactRecord], None]
    monkeypatch.setattr(service, "_execute", AsyncMock(return_value=SandboxCommandResult(
        command=sample.check.command, status=ValidationStatus.PASSED, exit_code=0, duration_ms=14,
    )))
    assert asyncio.run(service.compare_original(sample.db, job)) == "superseded"
    assert sample.check.status == "failed"
    assert row.artifact_id is None


def test_comparison_workspace_cleaned_after_runner_failure(sample, tmp_path, monkeypatch):
    monkeypatch.setattr(service, "WORKSPACE_ROOT", tmp_path)
    runner = AsyncMock(side_effect=TimeoutError)
    monkeypatch.setattr(service.SandboxRunner, "run_command_async", runner)
    inputs = asyncio.run(service._inputs(sample.db, sample.check))
    job = uuid4()
    with pytest.raises(TimeoutError):
        asyncio.run(service._execute(job, inputs))
    assert not (tmp_path / str(job)).exists()
    assert (sample.root / "lib/test_calc.py").is_file()


@pytest.mark.parametrize("test_path", ["tests/test_sum.py", "sum_test.py", "sum.test.js", "lib/sum.spec.ts"])
def test_regression_comparison_uses_the_captured_tests_and_keeps_application_code_original(test_path):
    original = {"sum.py": "a", "other.py": "unchanged"}
    edits = {"sum.py": "new", test_path: "new tests"}
    patch = {**preview_change(original, edits, [test_path]), "origin": "captured", "verified": True}
    command = "python -m pytest" if test_path.endswith(".py") else "npm test"
    assert service.changed_test_paths(patch, command) == [test_path]
    assert service.original_with_tests(original, patch, [test_path], patch["patch_hash"], command) == {
        **original, test_path: "new tests",
    }
    assert original == {"sum.py": "a", "other.py": "unchanged"}
    for invalid in [[], ["sum.py"], [test_path, "sum.py"], ["other.py"], [test_path, test_path]]:
        with pytest.raises(ValueError, match="test files"):
            service.original_with_tests(original, patch, invalid, patch["patch_hash"], command)
    for invalid_patch in [{"origin": "proposed"}, {"verified": False}, {"patch_hash": "0" * 64}, {"diff": ""}]:
        with pytest.raises(ValueError):
            service.original_with_tests(original, {**patch, **invalid_patch}, [test_path], patch["patch_hash"], command)


def test_each_regression_job_can_only_bring_back_its_own_test_modules():
    original = {"sum.py": "original"}
    edits = {"sum.py": "fixed", "sum.test.cjs": "node", "test_sum.py": "python"}
    patch = {**preview_change(original, edits, list(edits)[1:]), "origin": "captured", "verified": True}
    assert service.changed_test_paths(patch) == ["sum.test.cjs", "test_sum.py"]
    for command, test, wrong in [("python -m pytest", "test_sum.py", "sum.test.cjs"),
                                 ("npm test", "sum.test.cjs", "test_sum.py")]:
        assert service.changed_test_paths(patch, command) == [test]
        assert service.original_with_tests(original, patch, [test], patch["patch_hash"], command) == {
            **original, test: edits[test],
        }
        for paths in [[wrong], sorted([wrong, test])]:
            with pytest.raises(ValueError, match="test files"):
                service.original_with_tests(original, patch, paths, patch["patch_hash"], command)
    for unrelated in ["npm run lint", "mypy .", "python -m pytest tests/unrelated.py"]:
        assert service.changed_test_paths(patch, unrelated) == []


def test_no_regression_option_for_a_tests_only_change_or_unrecognized_files():
    for path in ["test.py", "data.json", "tests/utility.py", "src/testing.ts", "main.py", "test_utils.py"]:
        both = [{"path": name, "change_type": "modify"} for name in [path, "test_window.py"]]
        patch = {"verified": True, "origin": "captured", "changed_files": both}
        if path == "test_utils.py":
            assert not service.changed_test_paths(patch)
        else:
            assert service.changed_test_paths(patch) == ["test_window.py"]
        assert not service.changed_test_paths({**patch, "changed_files": both[:1]})
        assert not service.changed_test_paths({**patch, "changed_files": [both[0], {**both[1], "change_type": "delete"}]})


def test_check_directory_is_bound_to_the_approval_and_compared_to_the_log(sample):
    plan = sample.plan.plan_json
    legacy = plan["approved_plan_hash"]
    plan["working_directory"] = "lib"
    current = plan_approval_digest(sample.plan)
    assert current != legacy
    plan["approved_plan_hash"] = current
    assert asyncio.run(service._inputs(sample.db, sample.check)).directory == "lib"
    plan["working_directory"] = "lib/sub"
    with pytest.raises(ValueError, match="current approved"):
        asyncio.run(service._inputs(sample.db, sample.check))
    plan["approved_plan_hash"] = plan_approval_digest(sample.plan)
    with pytest.raises(ValueError, match="recorded directory"):
        asyncio.run(service._inputs(sample.db, sample.check))


@pytest.fixture
def pending(sample, monkeypatch):
    sample.plan.approval_status = "waiting"
    sample.plan.plan_json.update(
        execution_blocker="Supply edits.", policy_decision={"decision": "allow"}, commands_to_run=["pytest"],
    )
    sample.plan.plan_json.pop("approved_plan_hash")
    sample.rows[AgentRun].state = "WAIT_FOR_APPROVAL"
    sample.db.scalar.return_value = sample.rows[AgentRun]
    sample.db.refresh = AsyncMock()
    monkeypatch.setattr(origin, "current_index", AsyncMock(return_value=sample.index))
    monkeypatch.setattr(origin, "effective_settings", lambda _: sample.config)
    monkeypatch.setattr(origin, "worker_status", AsyncMock(return_value="ok"))
    monkeypatch.setattr(settings, "dev_auth_username", "local-owner")
    monkeypatch.setattr(settings, "dev_auth_role", "owner")
    monkeypatch.setattr(settings, "dev_header_auth_enabled", False)
    return sample


def original(sample, confirm=None):
    return asyncio.run(origin.original_check(sample.db, sample.plan, actor="local-owner", confirm=confirm))


def test_original_check_explains_known_blockers_and_hides_unexpected_diagnostics(pending, monkeypatch):
    owner = CurrentUser("local-owner", "owner")
    monkeypatch.setattr(local, "is_local_owner", lambda _: True)
    monkeypatch.setattr(local, "_require_local", lambda _: None)
    monkeypatch.setattr(local, "require_plan_access", AsyncMock(return_value=pending.plan))
    pending.plan.plan_json["commands_to_run"] = []
    result = asyncio.run(local.original_status(pending.plan.id, owner, pending.db))
    assert not result["available"] and "Choose one supported" in result["reason"]

    for name in ("original_check", "recorded_original"):
        monkeypatch.setattr(local, name, AsyncMock(side_effect=ValueError("private diagnostic")))
    for recorded in (None, uuid4()):
        result = asyncio.run(local.original_status(pending.plan.id, owner, pending.db, recorded_run=recorded))
        assert not result["available"] and "Refresh" in result["reason"]
        assert "private diagnostic" not in result["reason"]
    with pytest.raises(HTTPException) as caught:
        asyncio.run(local.check_original(pending.plan.id, local.SourceApproval(scope_hash="a" * 64), owner, pending.db))
    assert caught.value.status_code == 409 and caught.value.detail == result["reason"]
    assert SourceCheck not in pending.rows


def test_check_original_only_after_explicit_confirmation_and_never_approve(pending):
    preview, job = original(pending)
    assert preview["command"] == "python -m pytest" and preview["working_directory"] == "."
    assert not job and SourceCheck not in pending.rows
    with pytest.raises(ValueError, match="command or original files changed"):
        original(pending, "e" * 64)
    queued, job = original(pending, preview["scope_hash"])
    assert job and queued["result"]["status"] == "queued"
    assert original(pending, preview["scope_hash"]) == (queued, None)
    inputs = asyncio.run(origin.verified_source(pending.db, pending.rows[SourceCheck]))
    assert inputs.files == pending.files and not inputs.patch_hash
    assert pending.plan.approval_status == "waiting" and pending.rows[AgentRun].state == "WAIT_FOR_APPROVAL"


@pytest.mark.parametrize("override", [
    {"commands_to_run": []}, {"commands_to_run": ["python -m pytest", "npm test"]},
    {"commands_to_run": ["pytest lib/test_calc.py"]}, {"policy_decision": {"decision": "escalate"}},
    {"files_to_modify": [".github/workflows/build.yml"]}, {"proposal": {"kind": "exact"}}, {"execution_blocker": ""},
])
def test_early_check_is_restricted_to_one_low_risk_command(pending, override):
    pending.plan.plan_json.update(override)
    with pytest.raises(ValueError):
        original(pending, "e" * 64)
    assert SourceCheck not in pending.rows


@pytest.mark.parametrize("change", ["sandbox", "snapshot", "plan", "owner", "directory", "command", "revision"])
def test_worker_rechecks_original_request_after_queueing(pending, change):
    original(pending, original(pending)[0]["scope_hash"])
    if change == "sandbox":
        pending.config.sandbox_backend = "subprocess"
    elif change == "snapshot":
        (pending.root / "lib/test_calc.py").write_text("changed")
    elif change == "plan":
        pending.plan.approval_status = "approved"
    elif change == "owner":
        pending.rows[SourceCheck].actor = "different"
    elif change == "directory":
        pending.plan.plan_json["working_directory"] = "lib"
    elif change == "command":
        pending.plan.plan_json["commands_to_run"] = ["npm test"]
    elif change == "revision":
        pending.rows[AgentRun].state = "CANCELLED"
    with pytest.raises(ValueError):
        asyncio.run(origin.verified_source(pending.db, pending.rows[SourceCheck]))


def test_annotate_only_same_source_directory_normalized_command_and_issue(pending):
    original(pending, original(pending)[0]["scope_hash"])
    row = pending.rows[SourceCheck]
    row.status = "failed"
    row.artifact_id = uuid4()
    pending.plan.plan_json.update(working_directory=".", commands_to_run=["python -m pytest"])
    pending.db.get.side_effect = lambda cls, key: None if cls is SourceCheck and key != row.scope_hash else pending.rows.get(cls)
    check = {"current": True, "comparison": None, "command": "python -m pytest", "backend": "remote", "status": "passed"}

    def compare(**changes):
        candidate = {**check, **changes}
        asyncio.run(origin.attach_prior_result(pending.db, pending.plan, [candidate]))
        return candidate["comparison"]

    assert compare()["source_run_id"] == str(row.run_id)
    assert compare(current=False) is None and compare(command="npm test") is None
    pending.plan.plan_json["working_directory"] = "lib"
    assert compare() is None
    pending.plan.plan_json["working_directory"] = "."
    pending.plan.issue_id = uuid4()
    assert compare() is None


@pytest.mark.parametrize("status", ["failed", "blocked", "passed"])
def test_historical_original_is_read_only_and_belongs_to_the_selected_run(pending, status):
    preview = original(pending)[0]
    command = preview["command"]
    original(pending, preview["scope_hash"])
    job = pending.rows[SourceCheck]
    job.status = status
    job.artifact_id = uuid4()
    old = pending.rows[AgentRun]
    old.state = "CANCELLED"
    pending.plan.approval_status = "revised"
    pending.plan.plan_json.update(working_directory=preview["working_directory"])

    def view(actor="local-owner", run_id=old.id):
        return asyncio.run(origin.recorded_original(pending.db, pending.plan, run_id=run_id, actor=actor))

    saved = view()
    assert saved["available"] and saved["command"] == command
    assert saved["result"]["status"] == status and saved["result"]["artifact_id"] == str(job.artifact_id)
    assert saved["result"]["source_run_id"] == str(old.id)
    with pytest.raises(ValueError):
        original(pending, preview["scope_hash"])
    assert not view(actor="new-owner")["available"]
    assert not view(run_id=uuid4())["available"]
    for key, value in [("commands_to_run", ["npm test"]), ("working_directory", "elsewhere"), ("source", None)]:
        prior = pending.plan.plan_json[key]
        pending.plan.plan_json[key] = value
        assert not view()["available"]
        pending.plan.plan_json[key] = prior
    job.run_id = uuid4()
    assert not view()["available"]
    job.run_id = old.id
    job.status = "running"
    assert not view()["available"]
