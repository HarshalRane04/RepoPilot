import asyncio
from unittest.mock import Mock

from app.services import queue_health


def test_broker_transport_can_load_the_installed_redis_client() -> None:
    from kombu.transport.redis import Channel
    from redis import Redis

    # Constructing the client class checks redis-py compatibility without contacting a broker.
    assert Channel._get_client(object.__new__(Channel)) is Redis


def test_worker_probe_requires_compatible_plan_and_does_not_expose_exceptions(monkeypatch) -> None:
    monkeypatch.setattr(queue_health.settings, "enable_queue_dispatch", True)
    monkeypatch.setattr(queue_health, "_probe_cache", queue_health._WorkerProbe())
    for result, expected in [
        ([], "unavailable"),
        ([{"worker": {"error": "unknown command"}}], "version mismatch"),
        ([{"worker": {"ok": "pong"}}], "version mismatch"),
        ([{"worker": {"format": "old"}}], "version mismatch"),
        ([{"worker": {"format": queue_health.PLAN_FORMAT}}], "ok"),
    ]:
        queue_health._probe_cache.expires_at = 0.0
        monkeypatch.setattr(queue_health.celery_app.control, "broadcast", lambda *args, result=result, **_: result)
        assert asyncio.run(queue_health.worker_status()) == expected

    def fail(*args, **_):
        raise OSError("broker credential")

    queue_health._probe_cache.expires_at = 0.0
    monkeypatch.setattr(queue_health.celery_app.control, "broadcast", fail)
    assert asyncio.run(queue_health.worker_status()) == "unavailable"
    monkeypatch.setattr(queue_health.settings, "enable_queue_dispatch", False)
    assert asyncio.run(queue_health.worker_status()) == "disabled"


def test_worker_probe_reuses_fresh_results_then_detects_a_stopped_worker(monkeypatch):
    now = 0.0
    monkeypatch.setattr(queue_health, "monotonic", lambda: now)
    monkeypatch.setattr(queue_health, "_probe_cache", queue_health._WorkerProbe())
    broadcast = Mock(side_effect=[[{"worker": {"format": queue_health.PLAN_FORMAT}}], []])
    monkeypatch.setattr(queue_health.celery_app.control, "broadcast", broadcast)
    assert queue_health._probe_worker() == "ok"
    now = 2.99
    assert queue_health._probe_worker() == "ok"
    broadcast.assert_called_once()
    now = 3.0
    assert queue_health._probe_worker() == "unavailable"
    assert broadcast.call_count == 2


def test_plan_format_attached_only_to_plan_jobs():
    from app.worker.celery_app import repopilot_plan_format, stamp_plan_format
    from app.worker.tasks import _format_mismatch

    assert repopilot_plan_format(None) == {"format": queue_health.PLAN_FORMAT}
    for sender in ("repopilot.run.execute", "repopilot.validation.compare"):
        headers = {}
        stamp_plan_format(sender=sender, headers=headers)
        assert headers == {"repopilot_plan_format": queue_health.PLAN_FORMAT}
        assert not _format_mismatch(headers)
        assert _format_mismatch({"repopilot_plan_format": "outdated"})
    headers = {}
    stamp_plan_format(sender="repopilot.healthcheck", headers=headers)
    assert not headers and not _format_mismatch(None)


def test_wrong_format_cannot_start_a_run_or_comparison(monkeypatch):
    from unittest.mock import AsyncMock
    from uuid import uuid4

    import pytest

    from app.worker import tasks

    execute, compare, failed, blocked = (AsyncMock() for _ in range(4))
    monkeypatch.setattr(tasks, "_execute_agent_run", execute)
    monkeypatch.setattr(tasks, "compare_original", compare)
    monkeypatch.setattr(tasks, "_record_agent_run_execution_failure", failed)
    monkeypatch.setattr(tasks, "block_comparison", blocked)
    uid = str(uuid4())
    headers = {"repopilot_plan_format": "outdated"}
    with pytest.raises(RuntimeError, match="different plan formats"):
        tasks.execute_agent_run_task.apply(args=(uid,), headers=headers, throw=True)
    failed.assert_awaited_once()
    assert tasks.compare_check_task.apply(args=(uid,), headers=headers, throw=True).get() == "blocked"
    blocked.assert_awaited_once()
    execute.assert_not_awaited()
    compare.assert_not_awaited()
