"""Small, immutable local source snapshots. Never accept a checkout path from the browser."""

import asyncio
import re
import shutil
import tempfile
from pathlib import Path, PurePosixPath
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field
from repopilot_contracts import RepositoryIndexRequest
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, settings
from app.db.models import Installation, Plan, Repository, RepositoryIndex
from app.services.plan_contract import MAX_FILE_BYTES, ProposedChange, SourceFile
from app.services.repo_indexer import GENERATED_FILE_MARKERS, IGNORED_DIRS, RepositoryIndexer
from app.services.source_types import supported_text
from app.services.security_envelope import redact_text, stable_json_hash
from app.services.source_identity import current_index, require_indexed_source, source_identity
from app.services.workspace_evidence import is_sensitive_workspace_path

MAX_SOURCE_BYTES = 650_000
MAX_FILES = 200
SAMPLE_TITLE = "Fix the extra page when the last page is full"
SAMPLE_PROMPT = (
    "Steps to reproduce: page_count(20, 10) returns 3. Expect 2 pages and no empty trailing page. "
    "Zero items should return 0.\n"
    "Modify `pagination.py` only. Replace `total // size + 1` with `(total + size - 1) // size` in `pagination.py`.\n"
    "Validate with pytest"
)
SAMPLE_FILES = {
    "pagination.py": '''def page_count(total: int, size: int) -> int:
    """Return the number of pages needed for total items."""
    if size <= 0:
        raise ValueError("Page size must be positive")
    return total // size + 1
''',
    "test_pagination.py": '''import pytest

from pagination import page_count


@pytest.mark.parametrize("total,size,expected", [
    (0, 10, 0),
    (1, 10, 1),
    (9, 10, 1),
    (10, 10, 1),
    (20, 10, 2),
    (21, 10, 3),
])
def test_page_count(total, size, expected):
    assert page_count(total, size) == expected


def test_invalid_size():
    with pytest.raises(ValueError):
        page_count(10, 0)
''',
    "README.md": """# Page count

A small Python project with a pagination bug. Run pytest from this directory.
Zero items need zero pages. A full page should never add an empty page.
The original version fails three of the seven checks.
""",
}


class ImportProject(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,79}$")
    base_sha: str | None = Field(default=None, pattern=r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")
    files: list[SourceFile] = Field(min_length=1, max_length=MAX_FILES)
    worktree_paths: list[str] = Field(default_factory=list, max_length=MAX_FILES)
    git_links: dict[str, str] = Field(default_factory=dict, max_length=12)
    omitted_config_count: int = Field(default=0, ge=0, le=1_000_000, strict=True)
    trusted: bool = False
    proposal: ProposedChange | None = None
    request_id: UUID | None = None


def local_project_blocker(config: Settings) -> str | None:
    if config.environment != "local":
        return "Snapshots are available in a local installation only."
    if config.sandbox_backend != "remote":
        return "Start the isolated sandbox service to use local snapshots."
    if config.github_writes_enabled or config.embedding_source_transfer_enabled:
        return "Disable GitHub writes and embedding source transfer to use local snapshots."
    return None


# Only exclude syntax with no credential value, or a version label in a Python
# function signature. Keep scanning the rest of the line, including other defaults.
_TOKEN_SYNTAX = re.compile(
    r"""(?m)^([ \t]*(?:(?:async[ \t]+)?def[ \t]+\w+\([^\n#]*?[(, \t]))token(?=[ \t]*=[ \t]*["'](?:dev|alpha|beta|pre|rc|post|build)["'][ \t]*[,)])"""
    r"""|^([ \t]*(?:if|elif|while|assert)[ \t]+)token(?=[ \t]*==[ \t]*(?:""|'')[ \t]*(?:[:#]|$))"""
    r"""|^([ \t]*)((?:\w+_)?)token(?=[ \t]*=[ \t]*str\(\4token\)[ \t]*(?:#|$))"""
)


def _scan_input(path: str, content: str) -> str:
    if not path.lower().endswith(".py"):
        return content
    return _TOKEN_SYNTAX.sub(r"\1\2\3\4label", content)


def validate_files(files: list[SourceFile]) -> dict[str, str]:
    result: dict[str, str] = {}
    paths: set[str] = set()
    directories: set[str] = set()
    size = 0
    for file in files:
        name = file.path
        path = PurePosixPath(name)
        parts = name.lower().split("/")
        if (
            not re.fullmatch(r"[a-zA-Z0-9_@+()\[\] .\-/]+", name)
            or any(not part or part.strip() != part or part.startswith(".") or part.endswith(".") for part in parts)
            or any(part in IGNORED_DIRS for part in parts)
            or len(parts) > 30
            or not supported_text(path)
            or any(marker in path.name.lower() for marker in GENERATED_FILE_MARKERS)
            or is_sensitive_workspace_path(name)
            or re.search(r"(^|[._-])(credentials?|private[_-]?key|secrets?|tokens?|service[_-]?account)([._-]|$)", path.name, re.IGNORECASE)
        ):
            raise ValueError("Choose supported source files only. Hidden, generated, sensitive and unsafe paths are excluded.")
        key = name.casefold()
        ancestors = {str(part).casefold() for part in path.parents}
        if key in paths or key in directories or ancestors & paths:
            raise ValueError(f"Duplicate or conflicting path: {name}")
        paths.add(key)
        directories.update(ancestors)
        content = file.content
        if "\x00" in content or re.search(r"[\u202a-\u202e\u2066-\u2069]", content):
            raise ValueError(f"Binary or directional control characters in {name}. Use plain UTF-8 source.")
        scanned = _scan_input(name, content)
        if redact_text(scanned) != scanned or re.search(
            r"""(?ix)["']?(?:password|api[_-]?key|authorization|secret|token|private[_-]?key)["']?\s*(?:=|:\s*["'])\s*[^\s,;]+""",
            scanned,
        ):
            raise ValueError(f"Possible credentials in {name}. Remove them before importing.")
        nbytes = len(content.encode())
        size += nbytes
        if nbytes > MAX_FILE_BYTES or size > MAX_SOURCE_BYTES:
            raise ValueError("Use up to 100 KB per file and 650 KB total.")
        result[name] = content
    if not result:
        raise ValueError("Choose at least one source file.")
    return result


def read_plan_snapshot(index: RepositoryIndex, plan: Plan) -> dict[str, str]:
    """Check the selected source identity and verify its contents in a single pass."""
    if plan.plan_json.get("source") != source_identity(index):
        raise ValueError("The repository changed after planning. Generate a new plan for the current source.")
    return read_snapshot(index)


def read_snapshot(index: RepositoryIndex) -> dict[str, str]:
    root = require_indexed_source(index)
    digest = index.metadata_json.get("snapshot_sha256")
    if not digest:
        raise ValueError("This repository is not a local snapshot.")
    files: dict[str, str] = {}
    size = 0
    try:
        for file in root.rglob("*"):
            if file.is_symlink():
                raise ValueError("A source link was found. Import a fresh snapshot.")
            if file.is_file():
                file_size = file.stat().st_size
                size += file_size
                if len(files) >= MAX_FILES or file_size > MAX_FILE_BYTES or size > MAX_SOURCE_BYTES:
                    raise ValueError("The snapshot grew unexpectedly. Import a fresh snapshot.")
                files[file.relative_to(root).as_posix()] = file.read_bytes().decode("utf-8")
    except (OSError, UnicodeError) as exc:
        raise ValueError("The snapshot is no longer readable. Import the files again.") from exc
    if stable_json_hash(files) != digest:
        raise ValueError("Snapshot files changed on disk. Import a new snapshot to continue.")
    return files


def _write_snapshot(files: dict[str, str]) -> Path:
    root = Path(settings.repository_workspace_root).expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)
    destination = Path(tempfile.mkdtemp(dir=root, prefix="snapshot-"))
    try:
        for path, content in files.items():
            target = destination / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content.encode())
    except OSError:
        shutil.rmtree(destination, ignore_errors=True)
        raise
    return destination


def validate_git_copies(files: dict[str, str], links: dict[str, str], changed: set[str], base: str | None) -> None:
    if not links:
        return
    if (not base or len(links) > 12 or set(links.values()) & links.keys()
            or (links.keys() | set(links.values())) & changed
            or any(name not in files or files.get(target) != files[name] for name, target in links.items())):
        raise ValueError("Git copies require unchanged, matching source and target files from one Git revision.")


async def index_snapshot(
    db: AsyncSession, *, name: str, files: dict[str, str], base_sha: str | None = None, sample: bool = False,
    worktree_paths: list[str] | None = None, git_links: dict[str, str] | None = None,
    omitted_config_count: int = 0,
) -> tuple[Repository, RepositoryIndex]:
    """Reuse identical snapshots. Only publish a repository after its entire index succeeds."""
    digest = stable_json_hash(files)
    paths = sorted(worktree_paths or [])
    if paths and (not base_sha or len(set(paths)) != len(paths) or not set(paths) <= files.keys()):
        raise ValueError("A Git working copy must name distinct files in this snapshot and include the base commit.")
    # Dirty trees must remain distinguishable from a clean HEAD in plans, handoffs and reviews.
    validate_git_copies(files, git_links or {}, set(paths), base_sha)
    identity = [name, digest, base_sha, sample]
    if git_links:
        identity.append(git_links)
    if omitted_config_count:
        identity.append(omitted_config_count)
    key = "local:" + stable_json_hash([*identity, paths] if paths else identity)[:48]
    await db.execute(insert(Installation).values(
        github_installation_id=key, account_name="local", permissions_json={"source": "sample" if sample else "snapshot"}
    ).on_conflict_do_nothing(index_elements=[Installation.github_installation_id]))
    installation = await db.scalar(
        select(Installation).where(Installation.github_installation_id == key).with_for_update()
    )
    repo = await db.scalar(select(Repository).where(Repository.installation_id == installation.id))
    if repo:
        index = await current_index(db, repo.id)
        if index:
            try:
                await asyncio.to_thread(read_snapshot, index)
                return repo, index
            except ValueError:
                pass  # restore lost disk storage from the same verified input
    else:
        repo = Repository(installation_id=installation.id, owner="local", name=name, default_branch="main")
        db.add(repo)
        await db.flush()
    destination = await asyncio.to_thread(_write_snapshot, files)
    try:
        result = await RepositoryIndexer().index_repository(
            db, repository_id=repo.id, commit=False, request=RepositoryIndexRequest(
                source_path=str(destination), commit_sha=digest if paths or git_links else (base_sha or digest),
                max_files=MAX_FILES, max_file_bytes=MAX_FILE_BYTES,
            ),
        )
        if result.files_indexed != len(files) or not result.chunks_indexed:
            raise ValueError("Some files could not be indexed. Check UTF-8 content and include non-empty source code.")
        index = await db.get(RepositoryIndex, UUID(result.index_id))
        index.metadata_json = {
            **index.metadata_json, "snapshot_sha256": digest, "base_sha": base_sha, "sample": sample,
            **({"worktree_paths": paths} if paths else {}),
            **({"git_links": git_links} if git_links else {}),
            **({"omitted_config_count": omitted_config_count} if omitted_config_count else {}),
        }
        await db.commit()
        return repo, index
    except Exception:
        await db.rollback()
        await asyncio.to_thread(shutil.rmtree, destination, ignore_errors=True)
        raise
