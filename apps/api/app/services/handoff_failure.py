"""Only the lines previewed by a developer can be returned through this tool."""

import json
import re

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import ArtifactRecord, Plan, RepositoryIndex, SourceCheck
from app.services.artifacts import ArtifactStore, ArtifactUnavailable
from app.services.check_comparison import comparison_state
from app.services.original_check import check_key, selected_command
from app.services.security_envelope import redact_text, stable_json_hash
from app.services.source_identity import source_identity

_DIAGNOSTIC = re.compile(
    r"^(?:FAILED |FAIL\s|ERROR (?:collecting |\S+::)|not ok \d+|[✖×●]\s|E\s+(?:assert\b|fixture [^ ]+ not found|\w*(?:Error|Exception))"
    r"|(?:(?:[\w.]*?(?:Error|Exception|InvalidOperation))(?::|$)|(?:expected|received|actual|error TS\d+|fatal|panic|npm error)[:\s])"
    r"|.{1,130}\.\w+(?::\d+(?::\d+)?|\(\d+,\d+\))[: ]+.*(?:error|[A-Z]+\d{2,}))", re.I,
)
_UNSAFE = re.compile(
    r"(?i)authorization|bearer |cookie|api[_-]?key|password|secret|token|https?://|-----BEGIN|[\u202a-\u202e\u2066-\u2069]"
)


def failure_lines(output: str) -> list[str]:
    # Test output is arbitrary text. Omit known sensitive lines entirely.
    # The operator still has to inspect the exact strings before sharing.
    lines: dict[str, None] = {}
    for raw in output[-64_000:].splitlines():
        if len(raw) > 1000:
            continue
        line = re.sub(r"\x1b\[[0-9;]*m", "", raw).strip()
        if not line.isprintable() or _UNSAFE.search(line) or not _DIAGNOSTIC.search(line) or redact_text(line) != line:
            continue
        short = line if len(line) <= 220 else line[:219] + "…"
        lines[short] = None
    if len(lines) <= 5:
        return list(lines)
    # Repetitions of one parametrized failure must not bury a separate setup error.
    chosen: dict[str, str] = {}
    for text in lines:
        if re.match(r"^E\s+fixture [^ ]+ not found", text):
            chosen.setdefault("fixture", text)
        elif text.startswith("ERROR "):
            chosen.setdefault("setup", text)
        elif text.startswith("FAILED "):
            chosen.setdefault("test", text)
    for text in lines:
        if len(chosen) == 5:
            break
        if text not in chosen.values():
            chosen.setdefault(text.partition("[")[0] if text.startswith("FAILED ") else text, text)
    return list(dict.fromkeys([*chosen.values(), *lines]))[:5]


async def before_edits(db: AsyncSession, plan: Plan, index: RepositoryIndex | None) -> dict | None:
    # Keep the normal status probe metadata-only.
    if not index or plan.approval_status != "waiting" or plan.plan_json.get("source") != source_identity(index):
        return None
    directory = plan.plan_json.get("working_directory")
    snapshot = index.metadata_json.get("snapshot_sha256")
    if not directory or not snapshot:
        return None
    try:
        command = selected_command(plan)
    except ValueError:
        return None
    row = await db.get(SourceCheck, check_key(plan, snapshot, directory, command))
    if not row or row.snapshot_hash != snapshot:
        return None
    return {"status": comparison_state(row), "command": command, "working_directory": directory}


def preview_lines(plan: Plan, check: dict, file: ArtifactRecord) -> dict:
    result = check["result"]
    if (
        not result or result["status"] != "failed" or file.deleted_at or file.artifact_type != "baseline.log"
        or str(file.run_id) != result["source_run_id"] or str(file.id) != result["artifact_id"]
    ):
        raise ValueError("The original failure is unavailable.")
    try:
        data = json.loads(ArtifactStore().resolve_record(file).read_bytes())
        if not isinstance(data, dict) or not isinstance(data.get("stdout"), str) or not isinstance(data.get("stderr"), str):
            raise ValueError
        if data.get("job_id") != result["job_id"] or data.get("status") != "failed" or any(
            data.get(key) != check[key] for key in ("command", "scope_hash", "working_directory", "snapshot_hash")
        ):
            raise ValueError
    except (OSError, ValueError, ArtifactUnavailable) as exc:
        raise ValueError("The original failure could not be verified.") from exc
    lines = failure_lines(data["stdout"] + "\n" + data["stderr"])
    if not lines:
        raise ValueError("No shareable failure lines found. Inspect the original log in the plan.")
    payload = {
        "task": str(plan.issue_id), "plan": str(plan.id), "command": check["command"],
        "working_directory": check["working_directory"], "lines": lines,
    }
    return {**payload, "digest": stable_json_hash({"job": result["job_id"], "payload": payload})}
