"""Bounded, display-only facts for a single agent session.

A plan describes intent. Worker file counts describe what was recorded. Only
the full review endpoint verifies the patch and checks for approval or export.
"""
from __future__ import annotations

from typing import Any

from sqlalchemy import case, func, select, true
from sqlalchemy.dialects.postgresql import aggregate_order_by
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import AgentRun, AgentStep, Plan, ValidationResult
from app.services.security_envelope import redact_text


def edit_origin():
    """Return a fixed label from recorded inputs, never infer an agent from a prompt."""
    proposal = Plan.plan_json["proposal"]
    return case(
        (Plan.plan_json["submitted_via"].as_string() == "mcp", "mcp"),
        (proposal["revised_from"].as_string().is_not(None), "revision"),
        (proposal["checkout"].as_string() == "staged", "staged"),
        (proposal["checkout"].as_string() == "worktree", "worktree"),
        (proposal["head_sha"].as_string().is_not(None), "branch"),
        (proposal["kind"].as_string() == "exact", "exact"),
        (proposal["kind"].as_string() == "supplied", "supplied"),
    )


def _text(value: Any) -> str | None:
    if isinstance(value, str) and value and value.isprintable():
        return redact_text(value[:240])
    return None


def _names(values: Any) -> list[str]:
    if not isinstance(values, list):
        return []
    return list(dict.fromkeys(value for item in values if (value := _text(item))))


def brief_scope(*, edited, proposed, planned, tests, commands, directory, results=None, result_directory=None) -> dict:
    files = edited if edited is not None else proposed
    kind = "recorded" if edited is not None else "proposed" if proposed is not None else "planned"
    paths: list[str] = []
    stats = {}
    if kind == "planned":
        paths = list(dict.fromkeys(_names(planned) + _names(tests)))
    elif isinstance(files, list):
        entries = [file for file in files if isinstance(file, dict)]
        paths = _names([entry.get("path") for entry in entries])
        if paths and len(paths) == len(files) and all(
            type(entry.get(key)) is int and 0 <= entry[key] <= 10_000_000
            for entry in entries for key in ("additions", "deletions")
        ):
            stats = {key: sum(entry[key] for entry in entries) for key in ("additions", "deletions")}
    checked = _names(results)
    checks = checked or _names(commands)
    return {
        "kind": kind, "count": len(paths), "paths": paths[:5], "commands": checks[:3],
        "command_count": len(checks), "directory": _text(result_directory if checked else directory),
        "command_source": "result" if checked else "plan", **stats,
    }


async def run_scope(db: AsyncSession, run: AgentRun) -> dict | None:
    if not run.plan_id or not run.issue_id:
        return None
    data = Plan.plan_json
    output = AgentStep.output_json
    recorded = select(
        output["changed_files"].label("files"), output["patch_hash"].as_string().label("digest"),
    ).where(
        AgentStep.run_id == run.id, AgentStep.step_name == "IMPLEMENT_PATCH",
        output["patch_hash"].as_string().is_not(None),
    ).order_by(AgentStep.created_at.desc(), AgentStep.id.desc()).limit(1).cte()
    # The runner can expand a shorthand (pytest -> python -m pytest). A repair
    # within this run may also have replaced the patch. Only show results for
    # the latest recorded patch, independently of approval/validation status.
    results = select(func.array_agg(aggregate_order_by(
        func.left(ValidationResult.command, 240), ValidationResult.created_at.desc(), ValidationResult.id.desc(),
    ))).where(
        ValidationResult.run_id == run.id, ValidationResult.patch_hash == recorded.c.digest,
    ).correlate(recorded).scalar_subquery()
    directory = select(output["working_directory"].as_string()).where(
        AgentStep.run_id == run.id, AgentStep.step_name == "VALIDATION_STARTED",
        output["patch_hash"].as_string() == recorded.c.digest,
    ).order_by(AgentStep.created_at.desc(), AgentStep.id.desc()).limit(1).correlate(recorded).scalar_subquery()
    # Project only the requested fields. Source, tool arguments, prompts,
    # diffs and diagnostic logs must never ride along with a polling request.
    row = (await db.execute(select(
        recorded.c.files.label("edited"), data["proposal"]["changed_files"].label("proposed"),
        results.label("results"), directory.label("result_directory"),
        data["files_to_modify"].label("planned"), data["tests_to_add"].label("tests"),
        data["commands_to_run"].label("commands"), data["working_directory"].as_string().label("directory"),
    ).select_from(Plan).outerjoin(recorded, true()).where(
        Plan.id == run.plan_id, Plan.issue_id == run.issue_id,
    ))).mappings().one_or_none()
    return brief_scope(**row) if row else None
