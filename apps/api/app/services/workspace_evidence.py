from __future__ import annotations

import difflib
import hashlib
import json
import re
from pathlib import Path, PurePosixPath
from typing import Any
from uuid import UUID

from app.services.repo_indexer import IGNORED_DIRS, SENSITIVE_FILE_NAMES, SENSITIVE_SUFFIXES
from app.services.source_types import supported_text
from app.services.security_envelope import stable_json_hash


WORKSPACE_ROOT = Path("/tmp/repopilot-agent-workspaces")
INTERNAL_DIR = ".repopilot"
MAX_READ_BYTES = 200_000
MAX_DIFF_BYTES = 240_000
PATCH_ONLY_EXTENSIONS = {"", ".sh", ".bash", ".zsh"}
IGNORED_WORKSPACE_DIRS = {
    ".git",
    ".mypy_cache",
    ".next",
    ".pytest_cache",
    ".ruff_cache",
    "__pycache__",
    "build",
    "coverage",
    "dist",
    "htmlcov",
    "node_modules",
    "venv",
    ".venv",
}
IGNORED_TOOL_DIRS = set(IGNORED_DIRS) | IGNORED_WORKSPACE_DIRS | {INTERNAL_DIR}
SENSITIVE_TOOL_DIR_NAMES = {"secrets", ".secrets"}


class WorkspaceBoundaryError(ValueError):
    pass


def isolated_workspace(run_id: UUID, workspace_path: str) -> Path:
    root = WORKSPACE_ROOT.resolve()
    expected = root / str(run_id)
    expected_resolved = expected.resolve()
    supplied = workspace_path.strip()
    if supplied not in {str(expected), str(expected_resolved)}:
        raise WorkspaceBoundaryError(f"Workspace write tools may only target isolated run workspace: {expected_resolved}")
    if expected.is_symlink() or not expected_resolved.is_dir():
        raise WorkspaceBoundaryError(f"Workspace path is not a non-symlink directory: {expected_resolved}")
    if expected_resolved.parent != root or expected_resolved.name != str(run_id):
        raise WorkspaceBoundaryError(f"Workspace escaped the configured run workspace root: {root}")
    return expected_resolved


def is_sensitive_workspace_path(relative_path: str) -> bool:
    path = PurePosixPath(relative_path.replace("\\", "/"))
    lowered_parts = {part.lower() for part in path.parts}
    if lowered_parts.intersection(SENSITIVE_TOOL_DIR_NAMES):
        return True
    name = path.name.lower()
    if name in SENSITIVE_FILE_NAMES:
        return True
    if any(name.startswith(prefix) for prefix in (".env.", "secret.", "secrets.")):
        return True
    return path.suffix.lower() in SENSITIVE_SUFFIXES


def iter_workspace_files(workspace: Path) -> list[Path]:
    files: list[Path] = []
    for path in workspace.rglob("*"):
        if path.is_symlink() or not path.is_file():
            continue
        relative = path.relative_to(workspace)
        if any(part in IGNORED_TOOL_DIRS for part in relative.parts):
            continue
        if is_sensitive_workspace_path(relative.as_posix()):
            continue
        files.append(path)
    return sorted(files)


def workspace_snapshot(workspace: Path) -> dict[str, dict[str, str]]:
    snapshot: dict[str, dict[str, str]] = {}
    for path in iter_workspace_files(workspace):
        relative = path.relative_to(workspace).as_posix()
        stat = path.stat()
        entry = {"mode": "100755" if stat.st_mode & 0o111 else "100644"}
        if (supported_text(path) or path.suffix.lower() in PATCH_ONLY_EXTENSIONS) and stat.st_size <= MAX_READ_BYTES:
            # Hash the exact same bytes used for display and publishing, including CRLF.
            data = path.read_bytes()
            entry["sha256"] = hashlib.sha256(data).hexdigest()
            try:
                content = data.decode("utf-8")
            except UnicodeDecodeError:
                # Keep the exact digest and mode even when the file is binary.
                content = None
            if content is not None and "\x00" not in content and len(data) <= MAX_READ_BYTES:
                entry["content"] = content
        else:
            with path.open("rb") as source:
                entry["sha256"] = hashlib.file_digest(source, "sha256").hexdigest()
        snapshot[relative] = entry
    return snapshot


def baseline_path(workspace: Path) -> Path:
    return workspace / INTERNAL_DIR / "baseline.json"


def write_baseline(workspace: Path) -> None:
    metadata_dir = workspace / INTERNAL_DIR
    metadata_dir.mkdir(parents=True, exist_ok=True)
    baseline_path(workspace).write_text(json.dumps(workspace_snapshot(workspace), sort_keys=True), encoding="utf-8")


def load_baseline(workspace: Path) -> dict[str, dict[str, str]]:
    path = baseline_path(workspace)
    if not path.is_file():
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return {}
    if not isinstance(payload, dict):
        return {}
    return {str(key): value for key, value in payload.items() if isinstance(value, dict)}


def workspace_diff_payload(workspace: Path) -> dict[str, Any]:
    return {"workspace_path": str(workspace), **snapshot_diff(load_baseline(workspace), workspace_snapshot(workspace))}


def text_snapshot(files: dict[str, str]) -> dict[str, dict[str, str]]:
    return {path: {"content": text, "sha256": hashlib.sha256(text.encode()).hexdigest()} for path, text in files.items()}


def _lines(text: str) -> list[str]:
    # Git splits only at LF. Keep CR bytes and missing final newlines intact.
    lines = text.split("\n")
    return [line + "\n" for line in lines[:-1]] + ([lines[-1]] if lines[-1] else [])


def _diff_path(prefix: str, path: str) -> str:
    value = f"{prefix}/{path}"
    return json.dumps(value, ensure_ascii=False) if any(ch in path for ch in ' \\"') else value


def snapshot_diff(baseline: dict[str, dict[str, str]], current: dict[str, dict[str, str]]) -> dict[str, Any]:
    changed_files: list[dict[str, Any]] = []
    patch_evidence: list[dict[str, str | None]] = []
    diff_parts: list[str] = []
    remaining = MAX_DIFF_BYTES
    truncated = False
    for path in sorted(set(baseline) | set(current)):
        before = baseline.get(path, {})
        after = current.get(path, {})
        old_mode, new_mode = before.get("mode", "100644"), after.get("mode", "100644")
        if before.get("sha256") == after.get("sha256") and old_mode == new_mode:
            continue
        change_type = "create" if not before else "delete" if not after else "modify"
        patch_evidence.append({
            "path": path, "change_type": change_type,
            "before_sha256": before.get("sha256"), "after_sha256": after.get("sha256"),
        })
        if old_mode != "100644" or new_mode != "100644":
            patch_evidence[-1].update(before_mode=old_mode, after_mode=new_mode)
        change = {"path": path, "change_type": change_type, "additions": 0, "deletions": 0}
        changed_files.append(change)
        unsafe = (
            not path or path.startswith("/") or "\\" in path or any(ord(ch) < 32 for ch in path)
            or any(part.casefold() in {"", ".", "..", ".git"} for part in path.split("/"))
        )
        if unsafe or any(item and "content" not in item for item in (before, after)):
            truncated = True
            continue
        a, b = _diff_path("a", path), _diff_path("b", path)
        parts = [f"diff --git {a} {b}\n"]
        if change_type == "create":
            parts.append(f"new file mode {new_mode}\n")
        elif change_type == "delete":
            parts.append(f"deleted file mode {old_mode}\n")
        elif old_mode != new_mode:
            parts.extend((f"old mode {old_mode}\n", f"new mode {new_mode}\n"))
        for i, line in enumerate(difflib.unified_diff(
            _lines(before.get("content", "")), _lines(after.get("content", "")),
            fromfile=a if before else "/dev/null", tofile=b if after else "/dev/null",
        )):
            if i > 1:
                if line.startswith("+"):
                    change["additions"] += 1
                if line.startswith("-"):
                    change["deletions"] += 1
            parts.append(line)
            if not line.endswith("\n"):
                parts.append("\n\\ No newline at end of file\n")
        block = "".join(parts)
        remaining -= len(block.encode("utf-8"))
        if remaining < 0:
            truncated = True
        else:
            diff_parts.append(block)
    return {
        "changed_files": changed_files,
        "patch_hash": stable_json_hash({"changes": patch_evidence}),
        # Never pass a plausible partial patch to a reviewer, scanner or exporter.
        "diff": "" if truncated else "".join(diff_parts),
        "truncated": truncated,
    }


def _replay_hunks(before: str, lines: list[str]) -> str:
    """Apply only our own text hunks in memory, without path access or fuzzy matching."""
    original = _lines(before)
    after: list[str] = []
    cursor = 0
    i = 0
    while i < len(lines):
        header = re.fullmatch(r"@@ -(\d{1,7})(?:,(\d{1,7}))? \+\d{1,7}(?:,\d{1,7})? @@\n", lines[i])
        if not header:
            raise ValueError("Unrecognized change hunk.")
        start = int(header[1]) - (0 if header[2] == "0" else 1)
        if not cursor <= start <= len(original):
            raise ValueError("The change is outside the original source.")
        after.extend(original[cursor:start])
        cursor = start
        i += 1
        while i < len(lines) and not lines[i].startswith("@@ "):
            op, text = lines[i][0], lines[i][1:]
            i += 1
            if i < len(lines) and lines[i] == "\\ No newline at end of file\n":
                text = text.removesuffix("\n")
                i += 1
            if op not in " +-":
                raise ValueError("Unrecognized line in saved change.")
            if op != "+":
                if cursor >= len(original) or original[cursor] != text:
                    raise ValueError("The change no longer matches its original lines.")
                cursor += 1
            if op != "-":
                after.append(text)
    after.extend(original[cursor:])
    return "".join(after)


def recover_edits(files: dict[str, str], patch: dict) -> dict[str, str]:
    """Restore a bounded change from durable evidence, never a worker's mutable copy."""
    if patch.get("origin") != "captured" or not patch.get("verified"):
        raise ValueError("A verified captured patch is required to continue editing.")
    return replay_for_comparison(files, patch)


def replay_for_comparison(files: dict[str, str], patch: dict) -> dict[str, str]:
    """Reconstruct a verified proposal or capture for display, without authorizing a write."""
    if patch.get("origin") not in {"proposed", "captured"} or not patch.get("verified"):
        raise ValueError("Choose a verified proposal or tested patch.")
    diff = patch.get("diff") or ""
    changes = patch.get("changed_files") or []
    if not 1 <= len(changes) <= 5 or not diff or len(diff.encode("utf-8")) > MAX_DIFF_BYTES:
        raise ValueError("Choose a change with one to five new or modified text files.")
    blocks = re.split(r"(?=^diff --git )", diff, flags=re.MULTILINE)
    if blocks[0] or len(blocks) != len(changes) + 1:
        raise ValueError("Incomplete change in the saved run.")
    edits: dict[str, str] = {}
    for item, block in zip(changes, blocks[1:], strict=True):
        path = item["path"]
        created = item.get("change_type") == "create"
        if path in edits or item.get("change_type") not in {"create", "modify"} or created == (path in files):
            raise ValueError("The saved paths must describe new files or changes to existing source files.")
        a, b = _diff_path("a", path), _diff_path("b", path)
        prefix = f"diff --git {a} {b}\n"
        if created:
            prefix += "new file mode 100644\n"
        if block != prefix:
            prefix += f"--- {'/dev/null' if created else a}\n+++ {b}\n"
        if not block.startswith(prefix):
            raise ValueError("File metadata does not match this patch.")
        edits[path] = _replay_hunks(files.get(path, ""), _lines(block[len(prefix):]))
    # Verify every byte and every hunk header, including context, line counts
    # and missing final newlines, using the same producer as the worker.
    rebuilt = snapshot_diff(text_snapshot({path: files[path] for path in edits if path in files}), text_snapshot(edits))
    if any(rebuilt[key] != patch.get(key) for key in ("patch_hash", "diff", "changed_files")):
        raise ValueError("The saved change could not be reconstructed on this snapshot.")
    return edits
