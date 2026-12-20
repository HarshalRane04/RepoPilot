"""Check actual task consumption separately from Redis availability."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from threading import Lock
from time import monotonic

from app.core.config import settings
from app.services.plan_contract import MISMATCH, PLAN_FORMAT
from app.worker.celery_app import celery_app


@dataclass(slots=True)
class _WorkerProbe:
    expires_at: float = 0.0
    status: str = "unavailable"


_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="queue-health")
_probe_lock = Lock()
_probe_cache = _WorkerProbe()


def _probe_worker() -> str:
    # Avoid flooding the broker when several tabs check readiness at once.
    with _probe_lock:
        if monotonic() < _probe_cache.expires_at:
            return _probe_cache.status
        try:
            # The local stack has one consumer. A job header also protects a
            # different, protocol-aware worker receiving work during a rollout.
            replies = celery_app.control.broadcast("repopilot_plan_format", reply=True, timeout=1.5, limit=1)
            results = [payload for item in replies for payload in item.values()]
            if not results:
                _probe_cache.status = "unavailable"
            elif not all(isinstance(result, dict) and result.get("format") == PLAN_FORMAT for result in results):
                _probe_cache.status = "version mismatch"
            else:
                _probe_cache.status = "ok"
        except Exception:
            # Exceptions from transport libraries can contain credentials.
            _probe_cache.status = "unavailable"
        _probe_cache.expires_at = monotonic() + 3
        return _probe_cache.status


def dispatch_blocker(status: str) -> str | None:
    if status == "ok":
        return None
    if status == "version mismatch":
        return MISMATCH
    if status == "disabled":
        return "Enable the worker queue before running checks."
    return "The worker is unavailable. Start it and try again. No run was queued."


async def worker_status() -> str:
    if not settings.enable_queue_dispatch:
        return "disabled"
    try:
        return await asyncio.wait_for(asyncio.get_running_loop().run_in_executor(_pool, _probe_worker), timeout=3)
    except TimeoutError:
        return "unavailable"
