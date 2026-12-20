from celery import Celery
from celery.signals import before_task_publish
from celery.worker.control import inspect_command

from app.core.config import settings
from app.services.plan_contract import PLAN_FORMAT


@inspect_command()
def repopilot_plan_format(state, **kwargs):
    return {"format": PLAN_FORMAT}


@before_task_publish.connect
def stamp_plan_format(sender=None, headers=None, **kwargs):
    if sender in {"repopilot.run.execute", "repopilot.validation.compare", "repopilot.validation.source"} and headers is not None:
        headers["repopilot_plan_format"] = PLAN_FORMAT


celery_app = Celery(
    "repopilot",
    broker=settings.celery_broker_url,
    backend=settings.celery_result_backend,
    include=["app.worker.tasks"],
)

celery_app.conf.update(
    task_track_started=True,
    broker_connection_timeout=3,
    broker_transport_options={"socket_connect_timeout": 3, "socket_timeout": 5, "max_retries": 2},
    task_time_limit=900,
    task_soft_time_limit=840,
    worker_prefetch_multiplier=1,
    task_acks_late=True,
    task_reject_on_worker_lost=True,
    timezone="UTC",
    beat_schedule={
        "repopilot.workspace.cleanup": {
            "task": "repopilot.workspace.cleanup",
            "schedule": settings.workspace_cleanup_interval_seconds,
        },
        "repopilot.artifacts.retention_cleanup": {
            "task": "repopilot.artifacts.retention_cleanup",
            "schedule": settings.artifact_retention_interval_seconds,
        },
        "repopilot.github.reconcile_dispatch": {
            "task": "repopilot.github.reconcile_dispatch",
            "schedule": settings.webhook_dispatch_retry_interval_seconds,
        },
        "repopilot.run.reconcile_stale": {
            "task": "repopilot.run.reconcile_stale",
            "schedule": settings.run_orchestration_reconcile_interval_seconds,
        },
    },
)
