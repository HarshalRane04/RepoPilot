from __future__ import annotations

from uuid import UUID

from repopilot_contracts import PlanApprovalStatus
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import AgentRun, Issue, Plan, PullRequest
from app.services.audit import record_audit
from app.services.planning import PlanningService, approved_plan_hash_matches, implementation_plan_from_db
from app.services.policy import PolicyEngine
from app.services.pull_ci import latest_ci
from app.services.source_identity import current_index, verify_plan_source
from app.services.security_envelope import free_form_text_metadata, redact_text


class RevisionPlanner:
    async def create_revision_plan(
        self,
        db: AsyncSession,
        *,
        pr_id: UUID,
        instructions: str = "",
        actor_id: str | None = None,
    ) -> Plan:
        pr = await db.get(PullRequest, pr_id)
        if pr is None:
            raise ValueError(f"Pull request not found: {pr_id}")
        if not pr.url.startswith("https://github.com/"):
            raise ValueError("Local reviews do not have a GitHub CI failure. Revise the task or import the updated change.")
        run = await db.get(AgentRun, pr.run_id)
        if not run or not run.plan_id or not run.issue_id:
            raise ValueError("Revision planning requires a linked task with an approved plan.")
        # Serialize against fresh plans and simultaneous requests from other tabs.
        issue = await db.get(Issue, run.issue_id, with_for_update=True, populate_existing=True)
        run = await db.get(AgentRun, run.id, with_for_update=True, populate_existing=True)
        pr = await db.get(PullRequest, pr_id, with_for_update=True, populate_existing=True)
        parent = await db.get(Plan, run.plan_id, populate_existing=True)
        latest = await db.scalar(
            select(Plan.id).where(Plan.issue_id == run.issue_id).order_by(Plan.version.desc(), Plan.id.desc()).limit(1)
        )
        if not issue or not parent or latest != parent.id or parent.issue_id != run.issue_id:
            raise ValueError("A newer plan already exists. Open the current task before requesting another revision.")
        if parent.approval_status != "approved" or not approved_plan_hash_matches(parent) or "source" not in parent.plan_json:
            raise ValueError("Revision planning requires an approved plan pinned to its source.")
        if parent.plan_json.get("proposal"):
            raise ValueError("Revise the original checkout and import the updated change.")
        await verify_plan_source(db, parent)
        ci_output = await latest_ci(db, run.id)
        github = ci_output.get("github") if ci_output else None
        if (
            run.state != "WAIT_FOR_CI" or pr.ci_status != "failure" or not github
            or ci_output.get("conclusion") != "failure" or not github.get("head")
            or github["head"] != github.get("published_head")
        ):
            raise ValueError("Refresh GitHub checks. A current failure on this published commit is required.")
        parent_plan = implementation_plan_from_db(parent)
        instructions = redact_text(instructions.strip())
        proposed_path = str(ci_output.get("proposed_fix_path") or "")
        inspect = list(parent_plan.files_to_inspect)
        if proposed_path and proposed_path in parent_plan.files_to_modify + parent_plan.tests_to_add:
            inspect = list(dict.fromkeys([proposed_path, *inspect]))

        # A failing test is a place to look. It must not replace the requested
        # implementation scope or give the worker permission to modify more files.
        revised = parent_plan.model_copy(update={
            "plan_id": "pending", "plan_hash": None,
            "summary": f"Rework PR #{pr.pr_number} after CI failure. {ci_output.get('root_cause') or 'Inspect GitHub checks.'}",
            "files_to_inspect": inspect,
            "intended_changes": [*parent_plan.intended_changes, *([instructions] if instructions else [])],
            "risk_notes": [
                *parent_plan.risk_notes,
                "Start from the original base. Publication creates a separate replacement draft after review.",
            ],
        })
        index = await current_index(db, issue.repository_id)
        revised, execution = PlanningService().prepare_execution(
            issue=issue, index=index, plan=revised, instructions=instructions,
        )
        revision_payload = {
            **revised.model_dump(mode="json"), **execution,
            "source": parent.plan_json["source"], "context": parent.plan_json.get("context", {}),
            "policy_decision": PolicyEngine().evaluate_plan(revised).model_dump(mode="json"),
            "revision_parent_plan_id": str(parent.id),
            "revision_instructions": instructions,
            "ci_failure_evidence": {
                key: ci_output.get(key) for key in ("workflow_name", "root_cause", "failing_command", "conclusion")
            } | {"head": github["head"], "pr_id": str(pr.id)},
        }
        revision = Plan(
            issue_id=parent.issue_id,
            approval_status=PlanApprovalStatus.WAITING.value,
            version=parent.version + 1,
            plan_json=revision_payload,
        )
        db.add(revision)
        await db.flush()
        revision_run = AgentRun(
            issue_id=parent.issue_id,
            plan_id=revision.id,
            state="WAIT_FOR_APPROVAL",
            model_used=execution.get("execution_model", {}).get("model"),
        )
        db.add(revision_run)
        await db.flush()
        revision.plan_json = {
            **revision.plan_json,
            "plan_id": str(revision.id),
            "revision_parent_run_id": str(run.id),
            "revision_run_id": str(revision_run.id),
        }
        await record_audit(
            db,
            actor_type="user" if actor_id else "system",
            actor_id=actor_id,
            action="plan.revision_created_from_ci",
            entity_type="plan",
            entity_id=str(revision.id),
            metadata={
                "parent_plan_id": str(parent.id),
                "parent_run_id": str(run.id),
                "revision_run_id": str(revision_run.id),
                "pr_id": str(pr.id),
                "instructions": free_form_text_metadata(instructions),
            },
        )
        await db.commit()
        return revision
