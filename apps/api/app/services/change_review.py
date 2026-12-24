"""Review and replay a developer's existing edits, independent of which editor produced them."""

import asyncio
import hashlib
import json
import re
from collections.abc import Sequence
from pathlib import PurePosixPath
from uuid import UUID, uuid4

from repopilot_contracts import ImplementationPlan, PolicyDecisionType
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import AgentRun, AgentStep, ArtifactRecord, Issue, Plan, Repository, RepositoryIndex
from app.services.artifacts import ArtifactStore, ArtifactUnavailable
from app.services.audit import record_audit
from app.services.edit_intent import document_section_note, explicit_replacement
from app.services.plan_contract import ConnectedChange, ORIGIN_FIELDS
from app.services.local_projects import (
    MAX_FILE_BYTES, MAX_FILES, MAX_SOURCE_BYTES, ProposedChange, SourceFile, read_snapshot, validate_files,
)
from app.services.policy import PolicyEngine
from app.services.report_links import without_check_evidence
from app.services.security_envelope import redact_text
from app.services.source_identity import current_index, require_editable_paths, require_indexed_source, source_identity
from app.services.tasks import create_task
from app.services.validation import project_directory
from app.services.workspace_evidence import snapshot_diff, text_snapshot


def preview_change(files: dict[str, str], edits: dict[str, str], added_paths: Sequence[str] = ()) -> dict:
    added = set(added_paths)
    if added != edits.keys() - files.keys() or len(added) != len(added_paths):
        raise ValueError("List each new file once. All other files must be in the original snapshot.")
    if not 1 <= len(edits) <= 5 or any(files.get(path) == content for path, content in edits.items()):
        raise ValueError("Choose one to five new or modified source files.")
    if len(files) + len(added) > MAX_FILES:
        raise ValueError("The resulting snapshot must have at most 200 files.")
    if sum(len(content.encode()) for content in (files | edits).values()) > MAX_SOURCE_BYTES:
        raise ValueError("The resulting snapshot must be at most 650 KB.")
    if added:
        # A new file cannot shadow a directory, an existing file under a
        # different case, or follow a protected/unsupported path.
        validate_files([SourceFile(path=path, content=content) for path, content in (files | edits).items()])
    if any(PolicyEngine()._is_high_risk_file(path) for path in edits):
        raise ValueError("This change includes a protected path. Remove it from the proposal.")
    before = {path: files[path] for path in edits if path in files}
    preview = snapshot_diff(text_snapshot(before), text_snapshot(edits))
    if preview["truncated"] or not preview["diff"] or redact_text(preview["diff"]) != preview["diff"]:
        raise ValueError("The proposed patch is too large or contains possible secrets. Narrow the changes and retry.")
    return preview


def preview_proposal(files: dict[str, str], change: ProposedChange) -> dict:
    edits = validate_files(change.files)
    preview = preview_change(files, edits, change.added_paths)
    preview["working_directory"] = project_directory(edits, lambda path: path in files or path in edits)
    return preview


def _edit_sources(index: RepositoryIndex, paths: list[str]) -> dict[str, str]:
    """Use the complete bounded source. Never infer uniqueness from a retrieved excerpt."""
    if index.metadata_json.get("snapshot_sha256"):
        snapshot = read_snapshot(index)
        return {path: snapshot[path] for path in paths if path in snapshot}
    root = require_indexed_source(index)
    files = {}
    for path in paths:
        relative = PurePosixPath(path)
        if relative.as_posix() != path or relative.is_absolute() or ".." in relative.parts:
            continue
        try:
            validate_files([SourceFile(path=path, content="")])
            source = root / relative
            if source.resolve(strict=True) != source or not source.is_file() or source.stat().st_size > MAX_FILE_BYTES:
                continue
            content = source.read_bytes().decode()
            files.update(validate_files([SourceFile(path=path, content=content)]))
        except (OSError, ValueError, RuntimeError):
            continue
    return files


def preview_connected(index: RepositoryIndex, change: ConnectedChange) -> tuple[dict[str, str], dict]:
    """Rebuild the diff from the server-owned GitHub archive, including on approval and replay."""
    if index.metadata_json.get("snapshot_sha256") or change.base_sha != index.commit_sha:
        raise ValueError("The base commit differs from the connected index. Refresh the source or rebase your checkout.")
    root = require_indexed_source(index)
    edits = validate_files(change.files)
    files = _edit_sources(index, list(edits))
    if {path: hashlib.sha256(content.encode()).hexdigest() for path, content in files.items()} != change.before:
        raise ValueError("A changed file does not match the indexed base. Verify the checkout and refresh the source.")
    for path in edits:
        target = root / path
        if target.resolve() != target or target.is_symlink() or (path not in files and target.exists()):
            raise ValueError("An edited path is unavailable or unsafe in the indexed source.")
        if any(parent.is_file() for parent in target.parents if parent != root and parent.is_relative_to(root)):
            raise ValueError("A proposed file would replace a directory or overlap an existing file.")
    preview = preview_change(files, edits, change.added_paths)
    preview["working_directory"] = "." if change.changed_tests else project_directory(
        edits, lambda name: name in edits or (root / name).is_file(),
    )
    return files, preview


def _exact_change(files: dict[str, str], replacement: dict) -> tuple[dict[str, str], dict]:
    path = replacement["path"]
    before = files.get(path)
    if before is None or not replacement["old"] or before.count(replacement["old"]) != 1:
        raise ValueError("The exact text must match once in the reviewed file. Refresh the plan.")
    text = before.replace(replacement["old"], replacement["new"], 1)
    if len(text.encode()) > MAX_FILE_BYTES:
        raise ValueError("Keep the edited file under 100 KB.")
    edits = validate_files([SourceFile(path=path, content=text)])
    return edits, preview_change(files, edits)


def prepare_local_edit(
    *, issue: Issue, index: RepositoryIndex, plan: ImplementationPlan, instructions: str = "",
) -> tuple[ImplementationPlan, dict]:
    """Make the built-in provider's actual edit reviewable before offering approval."""
    paths = list(dict.fromkeys(plan.files_to_modify + plan.tests_to_add))
    if not paths or len(paths) > 10:
        return plan, {"execution_blocker": "Narrow the plan to one file or supply the edits you want checked."}
    files = _edit_sources(index, paths)
    snippets = [{"path": name, "content": content} for name, content in files.items()]
    original = without_check_evidence(issue.body_text or issue.title)
    # A new replacement supersedes the old one. An invalid replacement must
    # never cause the previous edit to be silently executed.
    requested = instructions if re.search(r"\breplace\b|\breturns?\s+exactly\b|\bsection,\s*add\b", instructions, re.IGNORECASE) else original
    match = explicit_replacement(instructions=requested, snippets=snippets) or document_section_note(
        instructions=requested, snippets=snippets, implementation_plan=plan,
    )
    if not match:
        return plan, {"execution_blocker": (
            "Edit a copy, connect an agent or use Revise to specify a replacement. "
            "You’ll review the diff before approval."
        )}
    path, old, new = match
    replacement = {"path": path, "old": old, "new": new}
    try:
        _, preview = _exact_change(files, replacement)
    except ValueError as exc:
        return plan, {"execution_blocker": str(exc)}
    exact = plan.model_copy(update={
        "summary": f"Apply the requested change to {path}.",
        "files_to_modify": [path],
        "tests_to_add": [],
        "intended_changes": [f"Apply the exact replacement in {path} and verify the resulting patch."],
        "rollback_plan": "Discard the isolated copy. The original source stays unchanged.",
    })
    return exact, {"proposal": {
        "kind": "exact", "replacement": replacement,
        "patch_hash": preview["patch_hash"], "changed_files": preview["changed_files"],
    }}


async def propose_review(
    db: AsyncSession, *, repo: Repository, index: RepositoryIndex, change: ProposedChange,
    preview: dict, actor: str, request_id: UUID | None,
) -> Issue:
    paths = sorted(file.path for file in change.files)
    issue, created = await create_task(
        db, repository=repo, title=change.title,
        body=f"Review the imported edits to {', '.join(paths)}. Run {', '.join(change.commands())} on a separate copy.",
        actor=actor, request_id=request_id,
    )
    if not created:
        previous = await db.scalar(select(Plan).where(Plan.issue_id == issue.id).order_by(Plan.version.desc()).limit(1))
        stored = previous.plan_json.get("proposal", {}) if previous else {}
        if (
            not previous or previous.plan_json.get("source") != source_identity(index)
            or stored.get("patch_hash") != preview["patch_hash"]
            or previous.plan_json.get("commands_to_run") != change.commands()
            or change.origin() != {key: stored[key] for key in ORIGIN_FIELDS if key in stored}
        ):
            raise ValueError("This request already belongs to a different change.")
        return issue
    issue.issue_type = "review"
    issue.status = "agent_ready"
    await create_review_plan(
        db, issue=issue, index=index, change=change, preview=preview, actor=actor,
    )
    return issue


def original_selection(parent: Plan | None) -> dict:
    """Preserve the scope of the export without claiming a repair is the exported revision."""
    if not parent:
        return {}
    proposal = parent.plan_json.get("proposal") or {}
    source = proposal.get("revised_from") or proposal
    return {key: source[key] for key in ORIGIN_FIELDS if key in source}


async def create_review_plan(
    db: AsyncSession, *, issue: Issue, index: RepositoryIndex, change: ProposedChange,
    preview: dict, actor: str, parent: Plan | None = None, identity: UUID | None = None,
) -> Plan:
    paths = sorted(file.path for file in change.files)
    require_editable_paths(index, paths)
    plan_id = identity or uuid4()
    connected = isinstance(change, ConnectedChange)
    plan = ImplementationPlan(
        issue_id=str(issue.id), plan_id=str(plan_id), summary="Verify the imported change without generating additional edits.",
        files_to_inspect=paths, files_to_modify=paths,
        commands_to_run=change.commands(),
        intended_changes=[f"Create {path}." if path in change.added_paths else f"Apply the supplied edits to {path}." for path in paths],
        validation_strategy=[
            "Compare the resulting patch to the reviewed diff.",
            *(f"Run {command} on a separate copy." for command in change.commands()),
        ],
        risk_notes=["Runs on the indexed GitHub revision with the supplied edits. Publishing requires separate review."
                    if connected else "Only the supplied source and tests are included. Network access is disabled."],
        rollback_plan="Discard the isolated copy. The original checkout stays unchanged.",
    )
    policy = PolicyEngine().evaluate_plan(plan)
    if policy.decision != PolicyDecisionType.ALLOW:
        raise ValueError(policy.reason)
    record = Plan(id=plan_id, issue_id=issue.id, approval_status="waiting", version=parent.version + 1 if parent else 1, plan_json={})
    db.add(record)
    await db.flush()
    run = AgentRun(issue_id=issue.id, plan_id=record.id, state="WAIT_FOR_APPROVAL", model_used=None)
    db.add(run)
    await db.flush()
    artifact = ArtifactStore().write_json(
        db, run_id=run.id, artifact_type="review.input",
        payload=change.model_dump(mode="json"), metadata={"plan_id": str(plan_id)},
    )
    selection = original_selection(parent)
    record.plan_json = {
        **plan.model_dump(mode="json"), "source": source_identity(index), "policy_decision": policy.model_dump(mode="json"),
        "working_directory": preview["working_directory"],
        **({"revision_parent_plan_id": str(parent.id)} if parent else {}),
        "proposal": {
            "kind": "connected" if connected else "supplied",
            **change.origin(),
            **({"revised_from": selection} if selection else {}),
            "artifact_id": str(artifact.id), "sha256": artifact.sha256, "run_id": str(run.id),
            "patch_hash": preview["patch_hash"], "changed_files": preview["changed_files"],
        },
    }
    for stage, output in [
        ("IMPORT_CHANGE", record.plan_json["proposal"]),
        ("GENERATE_PLAN", plan.model_dump(mode="json")),
        ("POLICY_REVIEW_PLAN", record.plan_json["policy_decision"]),
    ]:
        db.add(AgentStep(run_id=run.id, step_name=stage, output_json=output, status="succeeded"))
    await record_audit(
        db, actor_type="user", actor_id=actor, action="review.imported", entity_type="issue", entity_id=str(issue.id),
        metadata={"run_id": str(run.id), "plan_id": str(record.id), "patch_hash": preview["patch_hash"]},
    )
    return record


def package_preview(files: dict[str, str], edits: dict[str, str], directory: str, commands: list[str]) -> dict | None:
    """Show only scripts selected by this plan, including npm lifecycle hooks."""
    events = [command.split()[-1] for command in commands if command.startswith("npm ")]
    if not events:
        return None
    path = str(PurePosixPath(directory) / "package.json")
    text = edits.get(path, files.get(path))
    preview = {"path": path, "changed": path in edits, "state": "missing", "scripts": {}}
    if text is None:
        return preview
    try:
        manifest = json.loads(text.removeprefix("\ufeff"))
        scripts = manifest.get("scripts", {}) if isinstance(manifest, dict) else None
        if not isinstance(scripts, dict):
            raise ValueError
        for name in events:
            for key in (f"pre{name}", name, f"post{name}"):
                value = scripts.get(key)
                if not isinstance(value, str) or not value.strip():
                    continue
                value.encode()
                preview["scripts"][key] = redact_text(value) if len(value) <= 500 else None
        preview["state"] = "ready"
    except (ValueError, RecursionError):
        preview.update(state="invalid", scripts={})
    return preview


async def load_change(db: AsyncSession, plan: Plan, *, show_scripts: bool = False) -> tuple[dict[str, str], dict]:
    proposal = plan.plan_json["proposal"]
    index = await current_index(db, UUID(plan.plan_json["source"]["repository_id"]))
    if not index or source_identity(index) != plan.plan_json["source"]:
        raise ValueError("The source changed. Refresh the plan or import the checkout again.")
    if proposal.get("kind") == "exact":
        paths = plan.plan_json["files_to_modify"]
        if paths != [proposal["replacement"]["path"]]:
            raise ValueError("The exact edit is outside the planned scope.")
        directory = plan.plan_json.get("working_directory", ".")
        local_scripts = show_scripts and index.metadata_json.get("snapshot_sha256")
        lookup = [*paths, str(PurePosixPath(directory) / "package.json")] if local_scripts else paths
        files = await asyncio.to_thread(_edit_sources, index, lookup)
        edits, preview = _exact_change(files, proposal["replacement"])
        if preview["patch_hash"] != proposal["patch_hash"] or preview["changed_files"] != proposal["changed_files"]:
            raise ValueError("The exact edit changed. Revise the plan before proceeding.")
        if local_scripts:
            preview["package"] = package_preview(files, edits, directory, plan.plan_json.get("commands_to_run", []))
        return edits, preview
    record = await db.get(ArtifactRecord, UUID(proposal["artifact_id"]))
    if (
        not record or record.deleted_at is not None or record.artifact_type != "review.input"
        or str(record.run_id) != proposal["run_id"] or record.sha256 != proposal["sha256"]
        or record.metadata_json.get("plan_id") != str(plan.id)
    ):
        raise ValueError("The original change is unavailable. Re-import the checkout.")
    try:
        raw = ArtifactStore().resolve_record(record).read_bytes()
        model = ConnectedChange if proposal.get("kind") == "connected" else ProposedChange
        change = model.model_validate(json.loads(raw))
    except (ArtifactUnavailable, OSError, ValueError) as exc:
        raise ValueError("The original change failed verification. Re-import the checkout.") from exc
    edits = await asyncio.to_thread(validate_files, change.files)
    if isinstance(change, ConnectedChange):
        files, preview = await asyncio.to_thread(preview_connected, index, change)
        directory = preview["working_directory"]
        if show_scripts:
            files.update(await asyncio.to_thread(_edit_sources, index, [str(PurePosixPath(directory) / "package.json")]))
    else:
        files = await asyncio.to_thread(read_snapshot, index)
        preview = await asyncio.to_thread(preview_change, files, edits, change.added_paths)
        directory = project_directory(edits, lambda path: path in files or path in edits)
    if (
        plan.plan_json.get("working_directory", directory) != directory
        or preview["changed_files"] != proposal["changed_files"]
        or preview["patch_hash"] != proposal["patch_hash"] or sorted(edits) != plan.plan_json["files_to_modify"]
        or change.commands() != plan.plan_json["commands_to_run"]
        or change.origin() != {key: proposal[key] for key in ORIGIN_FIELDS if key in proposal}
    ):
        raise ValueError("The proposed change no longer matches the plan. Re-import the checkout.")
    if show_scripts:
        preview["package"] = package_preview(files, edits, directory, change.commands())
    return edits, preview
