from datetime import timedelta
from uuid import uuid4

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from app.api.routes.coding_sessions import Start, Update, advance, receipt
from app.db.models import CodingSession, utc_now


def connected(proposing=False):
    now = utc_now()
    return CodingSession(
        id=uuid4(), issue_id=uuid4(), plan_id=uuid4(), version=3, client="codex", proposing=proposing,
        status="running", created_at=now, updated_at=now, calls={},
    )


@pytest.mark.parametrize("client", ["claude", "codex"])
def test_client_progress_has_no_prompt_path_or_output_fields(client):
    plan = uuid4()
    assert Start(client=client, plan=plan, proposing=True).plan == plan
    with pytest.raises(ValidationError):
        Start(client=client, plan=plan, proposing=False, model="user-input")
    with pytest.raises(ValidationError):
        Update(event="read_lines", path="module.py")
    for invalid in ("propose_lines", "proposed", "approve", "publish", "raw cli output"):
        with pytest.raises(ValidationError):
            Update(event=invalid)


def test_timeout_only_changes_display_and_terminal_updates_are_idempotent():
    row = connected()
    now = row.updated_at
    future = now + timedelta(seconds=76)
    assert receipt(row, future)["status"] == "quiet"
    assert row.status == "running"
    for event in ("task_status", "read_lines", "heartbeat", "read_lines"):
        advance(row, Update(event=event), future)
    assert receipt(row, future)["status"] == "running" and row.last_tool == "read_lines"
    assert row.calls == {"task_status": 1, "read_lines": 2}
    advance(row, Update(event="finished"), future)
    assert receipt(row, future)["status"] == "incomplete"
    advance(row, Update(event="finished"), future + timedelta(seconds=1))
    assert row.updated_at == future
    for event in ("heartbeat", "failed", "check_results"):
        with pytest.raises(HTTPException) as exc:
            advance(row, Update(event=event), future)
        assert exc.value.status_code == 409


def test_cli_exit_cannot_substitute_for_a_proposal_or_proof_of_reading_checks():
    for proposing, final in [(True, "no_proposal"), (False, "finished")]:
        row = connected(proposing)
        for event in ("task_status", "check_results", "finished"):
            advance(row, Update(event=event), utc_now())
        assert receipt(row, utc_now())["status"] == final
    row = connected(True)
    row.proposal_id = uuid4()
    row.proposal_version = 4
    advance(row, Update(event="failed"), utc_now())
    outcome = receipt(row, utc_now())
    assert outcome["status"] == "failed" and outcome["proposal"] == row.proposal_id
    assert outcome["proposal_version"] == 4
