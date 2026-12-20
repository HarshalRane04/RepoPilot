"""Check actual task consumption separately from Redis availability."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from threading import Lock
from time import monotonic

from app.core.config import settings
from app.services.plan_contract import MISMATCH, PLAN_FORMAT
from app.worker.celery_app import celery_app

_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="queue-health")
_probe_lock = Lock()
_last_check = 0.0
_last_status = "unavailable"


def _probe_worker() -> str:
    global _last_check, _last_status
    # Avoid flooding the broker when several tabs check readiness at once.
    with _probe_lock:
        if monotonic() - _last_check < 3:
            return _last_status
        try:
            # The local stack has one consumer. A job header also protects a
            # different, protocol-aware worker receiving work during a rollout.
            replies = celery_app.control.broadcast("repopilot_plan_format", reply=True, timeout=1.5, limit=1)
            results = [payload for item in replies for payload in item.values()]
            if not results:
                _last_status = "unavailable"
            elif not all(isinstance(result, dict) and result.get("format") == PLAN_FORMAT for result in results):
                _last_status = "version mismatch"
            else:
                _last_status = "ok"
        except Exception:
            # Exceptions from transport libraries can contain credentials.
            _last_status = "unavailable"
        _last_check = monotonic()
        return _last_status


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
