from __future__ import annotations

import re
from pathlib import PurePosixPath
from uuid import UUID

import httpx
from repopilot_contracts import (
    AgentRunState,
    DraftPullRequestRequest,
    DraftPullRequestResult,
    SecurityScanRequest,
    SecuritySeverity,
)
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.db.models import (
    AgentRun,
    AgentStep,
    Branch,
    Issue,
    Installation,
    LLMTrace,
    Plan,
    PullRequest,
    Repository,
    SecurityFinding,
    ValidationResult,
)
from app.services.evidence_state import validation_evidence_summary
from app.services.audit import record_audit
from app.services.auth import CurrentUser
from app.services.review_evidence import (
    require_complete_review, review_evidence, review_progress,
)
from app.services.review_patch import patch_for_review
from app.services.github_app import GitHubApiClient, GitHubIntegrationError
from app.services.planning import approved_plan_hash_matches, implementation_plan_from_db
from app.services.runtime_secrets import effective_settings
from app.services.source_identity import source_mode, verify_plan_source
from app.services.security_envelope import redact_text, stable_json_hash
from app.services.security_scanner import SecurityScanner
from app.services.state_machine import transition_run
from app.services.workspace_evidence import (
    is_sensitive_workspace_path, isolated_workspace, load_baseline, snapshot_diff, workspace_snapshot,
)


class DraftPullRequestService:
    async def open_draft_pr(
        self,
        db: AsyncSession,
        *,
        run_id: UUID,
        request: DraftPullRequestRequest | None = None,
        allow_github_write: bool = False,
        reviewer: CurrentUser | None = None,
    ) -> DraftPullRequestResult:
        run = await db.get(AgentRun, run_id, with_for_update=True, populate_existing=True)
        if run is None:
            raise ValueError(f"Agent run not found: {run_id}")
        if run.state in {"CANCELLED", "REJECTED", "FAILED"}:
            raise ValueError("This run has already stopped.")
        if run.plan_id is None:
            raise ValueError("Run has no approved plan.")
        plan = await db.get(Plan, run.plan_id)
        if plan is None or plan.approval_status != "approved":
            raise ValueError("Run cannot open a draft PR until its plan is approved.")
        if not approved_plan_hash_matches(plan):
            raise ValueError("Run cannot open a draft PR because the approved plan hash no longer matches the current plan.")
        patch_hash = await self._latest_patch_hash(db, run_id=run.id)
        if not patch_hash:
            raise ValueError("Run cannot open a draft PR without current generated patch evidence.")
        if not await self._has_passed_validation(db, run_id=run.id, patch_hash=patch_hash):
            raise ValueError("Run cannot open a draft PR without passing validation evidence for the current patch.")

        if "source" in plan.plan_json:
            suite = await db.scalar(
                select(AgentStep.id).where(
                    AgentStep.run_id == run.id, AgentStep.step_name == "VALIDATION_COMPLETE",
                    AgentStep.status == "succeeded", AgentStep.output_json["patch_hash"].as_string() == patch_hash,
                ).limit(1)
            )
            if not suite:
                raise ValueError("Run every approved validation command before opening a draft.")
            await verify_plan_source(db, plan)
        await self._ensure_security_scan(db, run_id=run.id, patch_hash=patch_hash)
        blocking_findings = await self._blocking_security_findings(db, run_id=run.id, patch_hash=patch_hash)
        if blocking_findings:
            raise ValueError("Run has blocking high or critical security findings.")

        existing = await self._existing_pr(db, run_id=run.id)
        if existing:
            branch = await self._branch_for_run(db, run_id=run.id)
            return self._result(pr=existing, branch=branch, summary="Existing draft PR record reused.")

        request = request or DraftPullRequestRequest()
        issue = await db.get(Issue, run.issue_id) if run.issue_id else None
        repository = await db.get(Repository, issue.repository_id) if issue else None
        branch_name = self._branch_name(request=request, issue=issue, run=run)
        body = request.body or await self._default_body(db, run=run, plan=plan)
        body_hash = self._body_hash(body)
        title = request.title or self._default_title(issue=issue)
        real_write_evidence: dict[str, object] = {}
        runtime_settings = effective_settings(settings)
        if request.confirmed_patch_hash and not runtime_settings.github_writes_enabled:
            raise ValueError("GitHub writes are disabled. No PR was published.")
        if runtime_settings.github_writes_enabled:
            if (
                not allow_github_write or not reviewer or run.state != "PUBLISH_REVIEW"
                or request.confirmed_patch_hash != patch_hash
            ):
                raise ValueError("Review and explicitly confirm the current checked patch before publishing a draft.")
            patch = await patch_for_review(db, run, plan)
            progress = await review_progress(db, run, reviewer, patch_hash)
            proof = await review_evidence(db, run, patch_hash, plan)
            require_complete_review(patch, patch_hash, progress, proof)
            await record_audit(
                db, actor_type="user", actor_id=reviewer.username, action="draft_pr.confirmed",
                entity_type="agent_run", entity_id=str(run.id), metadata={"patch_hash": patch_hash},
            )
            real_write_evidence = await self._write_real_github_pr(
                db,
                run=run,
                request=request,
                issue=issue,
                repository=repository,
                plan=plan,
                branch_name=branch_name,
                patch_hash=patch_hash,
                body=body,
                title=title,
                body_hash=body_hash,
            )

        branch = Branch(
            run_id=run.id,
            branch_name=branch_name,
            base_sha=str(real_write_evidence.get("base_sha") or (repository.last_indexed_sha if repository and repository.last_indexed_sha else "local-base")),
            head_sha=str(real_write_evidence.get("head_sha") or patch_hash or ""),
            status="pushed" if real_write_evidence else "created",
        )
        db.add(branch)
        await db.flush()

        if real_write_evidence:
            stored_number = int(real_write_evidence["pr_number"])
        else:
            # Local records have their own number space. Lock the repository so
            # two workers finishing together cannot choose the same number.
            repo_id = repository.id if repository else None
            if repo_id:
                await db.execute(select(Repository.id).where(Repository.id == repo_id).with_for_update())
            # Older versions used positive numbers for local records.
            largest = await db.scalar(
                select(func.max(func.abs(PullRequest.pr_number))).where(
                    PullRequest.repository_id == repo_id, PullRequest.url.startswith("local://")
                )
            )
            stored_number = -(largest or 0) - 1
        pr_number = abs(stored_number)
        # A connected repository in read-only mode still produces a local record.
        local = not real_write_evidence
        pr = PullRequest(
            run_id=run.id,
            repository_id=repository.id if repository else None,
            pr_number=stored_number,
            url=str(real_write_evidence.get("url") or self._pr_url(repository=repository, pr_number=pr_number)),
            status="draft",
            ci_status=None if local else "pending",
            risk_score=issue.risk_score if issue else 0,
        )
        db.add(pr)
        await transition_run(
            db,
            run=run,
            next_state=AgentRunState.OPEN_DRAFT_PR,
            actor_type="agent",
            reason="Saving a local review after checks passed." if local else "Recording the GitHub draft after checks passed.",
            metadata={"github_writes_enabled": runtime_settings.github_writes_enabled, "pr_number": pr_number},
        )
        db.add(
            AgentStep(
                run_id=run.id,
                step_name=AgentRunState.OPEN_DRAFT_PR.value,
                output_json={
                    "pr_number": pr_number,
                    "url": pr.url,
                    "branch_name": branch.branch_name,
                    "body": body,
                    "body_hash": body_hash,
                    "title": title,
                    "mode": "real_github_write" if real_write_evidence else "local_record",
                    "github_write_evidence": real_write_evidence,
                },
                status="succeeded",
            )
        )
        await transition_run(
            db,
            run=run,
            next_state=AgentRunState.LOCAL_REVIEW if local else AgentRunState.WAIT_FOR_CI,
            actor_type="agent",
            reason="Local patch is ready for human review." if local else "Draft PR is waiting for CI evidence.",
            metadata={"pr_number": pr_number, "url": pr.url},
        )
        await record_audit(
            db,
            actor_type="agent",
            action="draft_pr.opened",
            entity_type="agent_run",
            entity_id=str(run.id),
            metadata={"pr_number": pr_number, "url": pr.url, "body_hash": body_hash},
        )
        await db.commit()
        await db.refresh(pr)
        await db.refresh(branch)
        mode = "real GitHub write" if real_write_evidence else "local draft PR record"
        return self._result(pr=pr, branch=branch, summary=f"Draft PR opened as {mode} with validation and security evidence.")

    async def _ensure_security_scan(self, db: AsyncSession, *, run_id: UUID, patch_hash: str) -> None:
        result = await db.execute(
            select(AgentStep).where(AgentStep.run_id == run_id, AgentStep.step_name == AgentRunState.RUN_SECURITY_CHECKS.value)
        )
        scans = [step for step in result.scalars().all()
                 if isinstance(step.output_json, dict) and step.output_json.get("patch_hash") == patch_hash
                 and "scanned_files" in step.output_json]
        current_scan = max(scans, key=lambda step: step.created_at, default=None)
        if current_scan and (current_scan.status != "succeeded" or current_scan.output_json.get("status") != "passed"):
            raise ValueError("The current patch requires a passing security scan.")
        if current_scan is None:
            result = await SecurityScanner().scan_run(db, run_id=run_id, request=SecurityScanRequest())
            if result.status.value != "passed":
                raise ValueError("The current patch requires a passing security scan.")

    async def _has_passed_validation(self, db: AsyncSession, *, run_id: UUID, patch_hash: str) -> bool:
        result = await db.execute(select(ValidationResult).where(ValidationResult.run_id == run_id))
        return validation_evidence_summary(result.scalars().all(), patch_hash=patch_hash)["status"] == "passed"

    async def _blocking_security_findings(
        self,
        db: AsyncSession,
        *,
        run_id: UUID,
        patch_hash: str,
    ) -> list[SecurityFinding]:
        result = await db.execute(
            select(SecurityFinding).where(
                SecurityFinding.run_id == run_id,
                SecurityFinding.patch_hash == patch_hash,
                SecurityFinding.status == "open",
                SecurityFinding.severity.in_([SecuritySeverity.HIGH.value, SecuritySeverity.CRITICAL.value]),
            )
        )
        return list(result.scalars().all())

    async def _existing_pr(self, db: AsyncSession, *, run_id: UUID) -> PullRequest | None:
        result = await db.execute(select(PullRequest).where(PullRequest.run_id == run_id).order_by(PullRequest.created_at.desc()))
        return result.scalars().first()

    async def _branch_for_run(self, db: AsyncSession, *, run_id: UUID) -> Branch | None:
        result = await db.execute(select(Branch).where(Branch.run_id == run_id).order_by(Branch.created_at.desc()))
        return result.scalars().first()

    async def _latest_patch_hash(self, db: AsyncSession, *, run_id: UUID) -> str | None:
        result = await db.execute(
            select(AgentStep)
            .where(AgentStep.run_id == run_id, AgentStep.step_name == AgentRunState.IMPLEMENT_PATCH.value)
            .order_by(AgentStep.created_at.desc())
        )
        step = result.scalars().first()
        if not step or not isinstance(step.output_json, dict):
            return None
        value = step.output_json.get("patch_hash")
        return str(value) if value else None

    async def _latest_patch_payload(self, db: AsyncSession, *, run_id: UUID) -> dict[str, object] | None:
        result = await db.execute(
            select(AgentStep)
            .where(AgentStep.run_id == run_id, AgentStep.step_name == AgentRunState.IMPLEMENT_PATCH.value)
            .order_by(AgentStep.created_at.desc())
        )
        step = result.scalars().first()
        if not step or not isinstance(step.output_json, dict):
            return None
        return step.output_json

    async def _write_real_github_pr(
        self,
        db: AsyncSession,
        *,
        run: AgentRun,
        request: DraftPullRequestRequest,
        issue: Issue | None,
        repository: Repository | None,
        plan: Plan,
        branch_name: str,
        patch_hash: str | None,
        body: str,
        title: str,
        body_hash: str,
    ) -> dict[str, object]:
        if repository is None or issue is None:
            raise ValueError("Real GitHub PR creation requires a linked repository and issue.")
        installation = await db.get(Installation, repository.installation_id)
        if installation is None:
            raise ValueError("Real GitHub PR creation requires a linked GitHub App installation.")
        if source_mode(installation.github_installation_id) == "local":
            raise ValueError("Local snapshots cannot publish to GitHub.")
        await verify_plan_source(db, plan)
        if installation.github_installation_id.startswith("oauth:"):
            raise ValueError(
                "Real GitHub PR creation requires the GitHub App to be installed on this repository; "
                "OAuth-synced repositories are read-only for write-mode PR creation."
            )
        patch_payload = await self._latest_patch_payload(db, run_id=run.id)
        if not patch_payload or patch_payload.get("patch_hash") != patch_hash:
            raise ValueError("Real GitHub PR creation requires the latest validated patch hash.")

        target = {
            "installation_id": installation.github_installation_id,
            "owner": repository.owner,
            "repo": repository.name,
        }
        source = plan.plan_json.get("source") or {}
        base_sha = source.get("commit_sha")
        if (
            not self._looks_like_commit_sha(base_sha) or base_sha != repository.last_indexed_sha
            or source.get("repository_id") != str(repository.id)
            or (request.base_branch and request.base_branch != repository.default_branch)
        ):
            raise ValueError("Refresh the plan against the current default branch before publishing.")
        if not re.fullmatch(r"[a-zA-Z0-9_-]+(?:/[a-zA-Z0-9_-]+)*", request.branch_prefix):
            raise ValueError("Use letters, digits, underscores, slashes or hyphens for the branch prefix.")
        changed_files = self._changed_file_contents(patch_payload, run_id=run.id)
        client = GitHubApiClient()
        try:
            latest = await client.get_ref_sha(**target, branch=repository.default_branch)
            if latest != base_sha:
                raise ValueError("The GitHub base branch moved. Re-index and review a fresh plan before publishing.")
            head_sha, reused = await client.publish_patch_branch(
                **target, branch_name=branch_name, parent_sha=base_sha,
                message=f"RepoPilot: {issue.title}\n\nRepoPilot-Run: {run.id}\nRepoPilot-Patch: {patch_hash}",
                changed_files=changed_files,
            )
            prior = await client.find_branch_pull(**target, branch_name=branch_name) if reused else None
            pr_payload = prior or await client.open_pull_request(
                **target, branch_name=branch_name, base_branch=repository.default_branch, title=title, body=body, draft=True,
            )
            base = pr_payload.get("base") or {}
            head = pr_payload.get("head") or {}
            number = pr_payload.get("number")
            expected = f"https://github.com/{repository.owner}/{repository.name}/pull/{number}"
            if (
                not isinstance(number, int) or number <= 0 or pr_payload.get("state") != "open"
                or not pr_payload.get("draft") or base.get("ref") != repository.default_branch
                or base.get("sha") != base_sha or head.get("sha") != head_sha or head.get("ref") != branch_name
                or str(pr_payload.get("html_url")).lower() != expected.lower()
            ):
                raise ValueError("GitHub's PR no longer matches the reviewed draft. Inspect the branch on GitHub.")
        except (GitHubIntegrationError, httpx.HTTPError) as exc:
            raise ValueError(
                f"Could not confirm the GitHub draft. Check access and branch {branch_name}. "
                "Retrying reuses only an identical branch and draft."
            ) from exc

        issue_comment_posted = request.comment_on_issue and issue.number > 0 and not prior
        issue_comment_error: str | None = None
        try:
            if issue_comment_posted:
                await client.comment_issue(
                    installation_id=installation.github_installation_id,
                    owner=repository.owner,
                    repo=repository.name,
                    issue_number=issue.number,
                    body=f"RepoPilot opened draft PR #{pr_payload.get('number')} with validation and security evidence.",
                )
        except (GitHubIntegrationError, httpx.HTTPError) as exc:
            issue_comment_posted = False
            issue_comment_error = f"GitHub comment unavailable ({type(exc).__name__})."
            await record_audit(
                db,
                actor_type="system",
                action="draft_pr.issue_comment_failed",
                entity_type="agent_run",
                entity_id=str(run.id),
                metadata={"error": issue_comment_error, "pr_number": pr_payload.get("number")},
            )

        return {
            "base_sha": base_sha,
            "head_sha": head_sha,
            "pr_number": pr_payload.get("number"),
            "url": pr_payload.get("html_url") or pr_payload.get("url"),
            "patch_hash": patch_hash,
            "body_hash": self._body_hash(pr_payload.get("body") or body) if prior else body_hash,
            "recovered_existing_draft": bool(prior),
            "issue_comment_posted": issue_comment_posted,
            "issue_comment_error": issue_comment_error,
        }

    def _looks_like_commit_sha(self, value: str | None) -> bool:
        return bool(value and re.fullmatch(r"[0-9a-fA-F]{40}", value))

    def _changed_file_contents(
        self,
        patch_payload: dict[str, object],
        *,
        run_id: UUID,
    ) -> list[dict[str, str | None]]:
        workspace = isolated_workspace(run_id, str(patch_payload.get("working_workspace_path") or ""))
        current = workspace_snapshot(workspace)
        current_diff = snapshot_diff(load_baseline(workspace), current)
        expected_patch_hash = str(patch_payload.get("patch_hash") or "")
        if not expected_patch_hash or current_diff.get("patch_hash") != expected_patch_hash:
            raise ValueError("Run workspace changed after validation; generate and validate a fresh patch before GitHub writes.")
        if current_diff["truncated"] or ("diff" in patch_payload and patch_payload["diff"] != current_diff["diff"]):
            raise ValueError("Cannot publish an incomplete patch or a diff that differs from the reviewed artifact.")
        expected_paths = {
            str(change.get("path") or "")
            for change in patch_payload.get("changed_files", [])
            if isinstance(change, dict) and change.get("path")
        }
        actual_paths = {
            str(change.get("path") or "")
            for change in current_diff.get("changed_files", [])
            if isinstance(change, dict) and change.get("path")
        }
        if expected_paths != actual_paths:
            raise ValueError("Run workspace changed-file manifest no longer matches the validated patch.")

        changed_files: list[dict[str, str | None]] = []
        for change in patch_payload.get("changed_files", []):
            if not isinstance(change, dict):
                continue
            path = str(change.get("path") or "")
            if not path:
                continue
            relative = PurePosixPath(path.replace("\\", "/"))
            if relative.is_absolute() or ".." in relative.parts or is_sensitive_workspace_path(relative.as_posix()):
                raise ValueError(f"Validated patch contains an unsafe GitHub write path: {path}")
            unresolved = workspace / relative.as_posix()
            if unresolved.is_symlink():
                raise ValueError(f"Validated patch path is not a regular file: {path}")
            candidate = unresolved.resolve(strict=False)
            if candidate != workspace and not candidate.is_relative_to(workspace):
                raise ValueError(f"Validated patch path escaped the run workspace: {path}")
            entry = current.get(path)
            if entry is None:
                if candidate.exists() or change.get("change_type") != "delete":
                    raise ValueError("The validated file is no longer available.")
                changed_files.append({"path": relative.as_posix(), "content": None, "mode": "100644"})
                continue
            if "content" not in entry or not candidate.is_file():
                raise ValueError("Only reviewed text files can be published.")
            changed_files.append({"path": path, "content": entry["content"], "mode": entry["mode"]})
        if not changed_files:
            raise ValueError("Real GitHub PR creation requires changed files in the latest patch payload.")
        return changed_files

    async def _default_body(self, db: AsyncSession, *, run: AgentRun, plan: Plan) -> str:
        implementation_plan = implementation_plan_from_db(plan)
        validations_result = await db.execute(select(ValidationResult).where(ValidationResult.run_id == run.id))
        validations = list(validations_result.scalars().all())
        findings_result = await db.execute(select(SecurityFinding).where(SecurityFinding.run_id == run.id))
        findings = list(findings_result.scalars().all())
        traces_result = await db.execute(select(LLMTrace).where(LLMTrace.agent_run_id == run.id))
        traces = list(traces_result.scalars().all())
        patch_payload = await self._latest_patch_payload(db, run_id=run.id)
        patch_hash = str(patch_payload.get("patch_hash")) if patch_payload and patch_payload.get("patch_hash") else None
        plan_hash = self._plan_evidence_hash(plan)
        return "\n".join(
            [
                "## RepoPilot Evidence",
                "",
                "### Approved plan",
                f"- Plan hash: `{plan_hash}`" if plan_hash else "- Plan hash: not recorded",
                "- Target files:",
                *[f"- `{path}`" for path in implementation_plan.files_to_modify],
                "",
                "### Patch",
                f"- Patch hash: `{patch_hash}`" if patch_hash else "- Patch hash: not recorded",
                *self._changed_file_evidence_lines(patch_payload),
                "",
                "### Validation",
                *self._validation_evidence_lines(validations),
                "",
                "### Security",
                *self._security_evidence_lines(findings),
                "",
                "### Model trace",
                *self._model_trace_evidence_lines(traces),
                "",
                "### Rollback",
                f"- {self._short(redact_text(implementation_plan.rollback_plan), limit=400)}",
            ]
        )

    def _body_hash(self, body: str) -> str:
        return stable_json_hash({"body": body})

    def _plan_evidence_hash(self, plan: Plan) -> str | None:
        for key in ("approved_plan_hash", "plan_hash"):
            value = plan.plan_json.get(key)
            if isinstance(value, str) and value:
                return value
        return None

    def _changed_file_evidence_lines(self, patch_payload: dict[str, object] | None) -> list[str]:
        if not patch_payload:
            return []
        changed_files = patch_payload.get("changed_files")
        if not isinstance(changed_files, list) or not changed_files:
            return []
        lines = ["- Changed files:"]
        for change in changed_files[:20]:
            if not isinstance(change, dict):
                continue
            path = change.get("path")
            if path:
                lines.append(f"- `{redact_text(str(path))}`")
        if len(changed_files) > 20:
            lines.append(f"- ...and {len(changed_files) - 20} more files")
        return lines

    def _validation_evidence_lines(self, validations: list[ValidationResult]) -> list[str]:
        if not validations:
            return ["- No validation evidence recorded."]
        lines: list[str] = []
        for validation in validations:
            details: list[str] = []
            if validation.parsed_summary:
                details.append(self._short(redact_text(validation.parsed_summary)))
            if validation.evidence_hash:
                details.append(f"evidence `{validation.evidence_hash}`")
            if validation.log_uri:
                details.append(f"log `{redact_text(validation.log_uri)}`")
            if validation.duration_ms is not None:
                details.append(f"{validation.duration_ms} ms")
            suffix = f" ({'; '.join(details)})" if details else ""
            lines.append(f"- `{redact_text(validation.command)}`: {validation.status}{suffix}")
        return lines

    def _security_evidence_lines(self, findings: list[SecurityFinding]) -> list[str]:
        if not findings:
            return ["- No security findings recorded by enforced scans."]
        open_findings = [finding for finding in findings if finding.status == "open"]
        blocking_findings = [
            finding
            for finding in open_findings
            if finding.severity in {SecuritySeverity.HIGH.value, SecuritySeverity.CRITICAL.value}
        ]
        lines = [
            f"- Finding count: {len(findings)} total, {len(open_findings)} open, {len(blocking_findings)} blocking.",
        ]
        for finding in findings[:20]:
            path = f" in `{redact_text(finding.file_path)}`" if finding.file_path else ""
            reason = f"; reason: {self._short(redact_text(finding.status_reason))}" if finding.status_reason else ""
            description = self._short(redact_text(finding.description))
            lines.append(
                f"- `{finding.severity}` via `{finding.tool}`{path}: {description} "
                f"(status: {finding.status}{reason})"
            )
        if len(findings) > 20:
            lines.append(f"- ...and {len(findings) - 20} more findings")
        return lines

    def _model_trace_evidence_lines(self, traces: list[LLMTrace]) -> list[str]:
        if not traces:
            return ["- No LLM trace evidence recorded for this run."]
        total_tokens = sum(trace.tokens or 0 for trace in traces)
        total_cost = sum(trace.cost or 0.0 for trace in traces)
        providers = sorted({f"{trace.provider}/{trace.model}" for trace in traces})
        lines = [
            f"- Calls: {len(traces)}; tokens: {total_tokens}; cost: ${total_cost:.6f}.",
            f"- Providers: {', '.join(providers)}.",
        ]
        for trace in traces[:10]:
            response = f"; response `{trace.response_hash}`" if trace.response_hash else ""
            latency = f"; {trace.latency_ms} ms" if trace.latency_ms is not None else ""
            lines.append(
                f"- `{trace.agent_name}`: {trace.provider}/{trace.model} ({trace.mode}); "
                f"prompt `{trace.prompt_hash}`{response}; tokens {trace.tokens}; cost ${trace.cost:.6f}{latency}"
            )
        if len(traces) > 10:
            lines.append(f"- ...and {len(traces) - 10} more LLM calls")
        return lines

    def _short(self, value: str | None, *, limit: int = 180) -> str:
        if not value:
            return ""
        collapsed = " ".join(value.split())
        return collapsed if len(collapsed) <= limit else f"{collapsed[: limit - 1]}..."

    def _branch_name(self, *, request: DraftPullRequestRequest, issue: Issue | None, run: AgentRun) -> str:
        issue_part = (f"t{abs(issue.number)}" if issue.number < 0 else str(issue.number)) if issue else "run"
        title_part = self._slug(issue.title if issue else "agent-run")
        return f"{request.branch_prefix}/{issue_part}-{title_part}-{str(run.id)[:8]}"

    def _default_title(self, *, issue: Issue | None) -> str:
        return f"RepoPilot: {issue.title}" if issue else "RepoPilot generated draft PR"

    def _slug(self, value: str) -> str:
        return re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")[:48] or "task"

    def _pr_url(self, *, repository: Repository | None, pr_number: int) -> str:
        return f"local://repopilot/draft-pr/{pr_number}"

    def _result(self, *, pr: PullRequest, branch: Branch | None, summary: str) -> DraftPullRequestResult:
        is_real_github_pr = pr.url.startswith(("https://", "http://"))
        return DraftPullRequestResult(
            pr_id=str(pr.id),
            run_id=str(pr.run_id),
            pr_number=abs(pr.pr_number),
            url=pr.url,
            pr_mode="real_github" if is_real_github_pr else "local_record",
            is_local_record=not is_real_github_pr,
            github_url=pr.url if is_real_github_pr else None,
            status=pr.status,
            branch_name=branch.branch_name if branch else "unknown",
            ci_status=pr.ci_status,
            summary=summary,
        )
