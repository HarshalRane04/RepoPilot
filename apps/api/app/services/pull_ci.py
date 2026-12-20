"""Reconcile a published PR against the exact commit that passed the local review."""

from uuid import UUID

import httpx
from repopilot_contracts import CIAnalysisRequest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import AgentRun, AgentStep, Branch, Installation, PullRequest, Repository, utc_now
from app.services.audit import record_audit
from app.services.ci_analyzer import CIAnalyzer, FAILURES, check_conclusion
from app.services.github_app import GitHubAppTokenProvider, GitHubIntegrationError
from app.services.pull_reader import PullReadError, PullRef, read_head_checks

def trusted_ci_steps():
    """Exclude manual simulations and legacy results without a commit identity."""
    return (
        AgentStep.step_name == "WAIT_FOR_CI",
        AgentStep.output_json["trusted_evidence"].as_boolean().is_(True),
        AgentStep.output_json["github"]["published_head"].as_string().is_not(None),
    )


def ci_for_pull():
    return (
        select(AgentStep.output_json["conclusion"].as_string())
        .where(AgentStep.run_id == PullRequest.run_id, *trusted_ci_steps())
        .order_by(AgentStep.created_at.desc(), AgentStep.id.desc())
        .limit(1).correlate(PullRequest).scalar_subquery()
    )


def review_status(pr: PullRequest, conclusion: str | None) -> str:
    if pr.status == "ready_for_review" and conclusion != "success":
        return "local_review" if pr.url.startswith("local://") else "waiting"
    return pr.status


async def latest_ci(db: AsyncSession, run_id: UUID) -> dict | None:
    return await db.scalar(
        select(AgentStep.output_json)
        .where(AgentStep.run_id == run_id, *trusted_ci_steps())
        .order_by(AgentStep.created_at.desc(), AgentStep.id.desc()).limit(1)
    )


async def _current_checks(ref: PullRef, installation: str, published: str) -> dict:
    try:
        token = await GitHubAppTokenProvider().create_installation_access_token(
            installation, review_repository=ref.name,
        )
        return await read_head_checks(ref, token=token, expected=published)
    except (PullReadError, GitHubIntegrationError, httpx.HTTPError, ValueError, OSError) as exc:
        warning = str(exc) if isinstance(exc, PullReadError) else "Check the GitHub App connection and read permissions."
        return {
            "published_head": published, "head": None, "pr_state": "unknown",
            "checks": [], "warnings": [warning],
        }


async def sync_ci(
    db: AsyncSession, *, pr: PullRequest, actor_id: str | None = None, event_head: str | None = None,
    workflow_name: str = "GitHub checks", log_text: str = "", event_conclusion: str = "",
) -> dict:
    if not pr.repository_id or pr.url.startswith("local://"):
        raise ValueError("GitHub check refresh requires a published pull request.")
    repo = await db.get(Repository, pr.repository_id)
    installation = await db.get(Installation, repo.installation_id) if repo else None
    branch = await db.scalar(select(Branch).where(Branch.run_id == pr.run_id, Branch.status == "pushed")
                             .order_by(Branch.created_at.desc()).limit(1))
    if not branch or not branch.head_sha or not installation or not installation.github_installation_id.isdecimal():
        raise ValueError("Cannot verify the published branch and its GitHub installation.")
    try:
        ref = PullRef.parse(pr.url)
    except PullReadError as exc:
        raise ValueError("The recorded draft has no valid GitHub URL.") from exc
    if ref.number != pr.pr_number or ref.slug != f"{repo.owner}/{repo.name}".lower():
        raise ValueError("The published pull request does not match the recorded repository.")
    # A signed webhook is a trigger to refetch. One successful job is never a
    # substitute for the combined result. Avoid locking the run over the network.
    started = utc_now()
    evidence = await _current_checks(ref, installation.github_installation_id, branch.head_sha)
    conclusion = check_conclusion(evidence)
    run = await db.get(AgentRun, pr.run_id, populate_existing=True, with_for_update=True)
    pr = await db.get(PullRequest, pr.id, populate_existing=True, with_for_update=True)
    previous = await latest_ci(db, run.id)
    previous_github = previous.get("github", {}) if previous else {}
    if (
        run.state not in {"WAIT_FOR_CI", "READY_FOR_REVIEW"}
        or previous_github.get("checked_at", "") > started.isoformat()
    ):
        return {"status": "superseded", "ci_status": pr.ci_status}
    bound_log = (
        bool(log_text) and event_head == branch.head_sha and event_conclusion == conclusion == "failure"
    )
    if not bound_log:
        failures = [c["name"] for c in evidence["checks"] if c["status"] in FAILURES]
        workflow_name = failures[0] if failures else "GitHub checks"
        log_text = "\n".join("Failed check " + name for name in failures[:5])
    if (
        not actor_id and {k: v for k, v in previous_github.items() if k != "checked_at"} == evidence
        and not bound_log and pr.ci_status == conclusion
    ):
        return {"status": "unchanged", "ci_status": conclusion}
    evidence["checked_at"] = started.isoformat()
    await CIAnalyzer().analyze_pr(
        db, pr_id=pr.id, actor_id=actor_id, trusted_evidence=True, github=evidence, commit=False,
        analyze_log=bound_log,
        request=CIAnalysisRequest(workflow_name=workflow_name, conclusion=conclusion, log_text=log_text),
    )
    if actor_id:
        await record_audit(
            db, actor_id=actor_id, actor_type="user", action="ci.refreshed", entity_type="pull_request",
            entity_id=str(pr.id), metadata={"outcome": conclusion, "head": evidence["head"]},
        )
    return {"status": "refreshed", "ci_status": pr.ci_status}
