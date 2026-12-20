from fastapi import APIRouter, Depends

from app.api.routes import activity, agent_handoff, artifacts, auth, coding_sessions, evals, health, installations, integrations, issues, local, metrics, plans, prompts, prs, repos, review, runs, saved_pulls, security, settings, tools, webhooks, workspace
from app.services.auth import get_current_user

api_router = APIRouter()
protected_router = APIRouter(dependencies=[Depends(get_current_user)])

api_router.include_router(health.router, tags=["health"])
api_router.include_router(auth.router, prefix="/auth", tags=["auth"])
api_router.include_router(webhooks.router, prefix="/webhooks", tags=["webhooks"])

protected_router.include_router(workspace.router, prefix="/workspace", tags=["workspace"])
protected_router.include_router(coding_sessions.router, prefix="/integrations", tags=["agent handoff"])
protected_router.include_router(agent_handoff.router, prefix="/integrations/tasks", tags=["agent handoff"])
protected_router.include_router(integrations.router, prefix="/integrations", tags=["integrations"])
protected_router.include_router(activity.router, prefix="/activity", tags=["activity"])
protected_router.include_router(local.router, prefix="/local", tags=["local snapshots"])
protected_router.include_router(prompts.router, prefix="/prompts", tags=["prompts"])
protected_router.include_router(installations.router, prefix="/installations", tags=["installations"])
protected_router.include_router(repos.router, prefix="/repos", tags=["repositories"])
protected_router.include_router(issues.router, prefix="/issues", tags=["issues"])
protected_router.include_router(plans.router, prefix="/plans", tags=["plans"])
protected_router.include_router(review.router, prefix="/runs", tags=["review"])
protected_router.include_router(runs.router, prefix="/runs", tags=["runs"])
protected_router.include_router(artifacts.router, prefix="/runs", tags=["artifacts"])
protected_router.include_router(tools.router, prefix="/tools", tags=["tools"])
protected_router.include_router(saved_pulls.router, prefix="/saved-pulls", tags=["saved PRs"])
protected_router.include_router(prs.router, prefix="/prs", tags=["pull requests"])
protected_router.include_router(security.router, prefix="/security", tags=["security"])
protected_router.include_router(metrics.router, prefix="/metrics", tags=["metrics"])
protected_router.include_router(evals.router, prefix="/evals", tags=["evaluations"])
protected_router.include_router(settings.router, prefix="/settings", tags=["settings"])

api_router.include_router(protected_router)
