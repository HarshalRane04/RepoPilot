#!/usr/bin/env python3
"""Preview a Git export or bring back a finished local review. Read-only by default."""

from __future__ import annotations

import argparse
import difflib
import fnmatch
import glob
import hashlib
import http.client
import io
import json
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path, PurePosixPath
from typing import Iterable, NamedTuple
from uuid import UUID, uuid4

EXTENSIONS = {"cjs", "cts", "mts", "go", "java", "js", "jsx", "json", "md", "mjs", "py", "rs", "toml", "ts", "tsx", "txt", "yaml", "yml"}
SKIP = {"build", "coverage", "dist", "htmlcov", "node_modules", "out", "secrets", "target", "vendor", "venv", "__pycache__"}
CHECKS = ("pytest", "python -m pytest", "npm test", "npm run lint", "npm run typecheck", "ruff check .", "mypy .")
SECRET = re.compile(
    r"""(?ix)(?:glpat-|sntry[a-z]_|ATAT|lin_api_|xox[baprs]-)[a-z0-9_.=+/\-]{8,}"""
    r"""|ghp_[a-z0-9_]{20,}|github_pat_[a-z0-9_]{20,}|AKIA[a-z0-9]{16}|sk-[a-z0-9_-]{13,}"""
    r"""|-----BEGIN\s+(?:RSA\s+|EC\s+|OPENSSH\s+)?PRIVATE\s+KEY-----"""
    r"""|["']?(?:api[_-]?key|password|secret|token|authorization|private[_-]?key)["']?\s*(?:=|:\s*["'])\s*[^\s,;]+"""
)
MAX_FILE_BYTES = 100_000
PROJECT_FILES = {"pyproject.toml", "requirements.txt", "package.json", "setup.cfg", "pytest.ini", "pytest.toml", "tox.ini", "go.mod"}
SNAPSHOT_MARKERS = PROJECT_FILES | {"conftest.py"}
# Detection only. The hidden files themselves stay out of the snapshot.
HIDDEN_TEST_CONFIG = {".pytest.ini", ".pytest.toml"}


def git(root: Path, *args: str, data: bytes | None = None) -> bytes:
    result = subprocess.run(
        ["git", "--no-optional-locks", "--no-replace-objects", "-C", str(root), *args],
        input=data, check=False, capture_output=True,
        env={**os.environ, "GIT_NO_LAZY_FETCH": "1", "GIT_TERMINAL_PROMPT": "0"},
    )
    if result.returncode:
        raise ValueError("Cannot read the Git checkout. Supply the project root and make sure it has a HEAD commit.")
    return result.stdout


def blobs(root: Path, entries: list[tuple[str, str, int]]):
    """One bounded binary read for the selected blobs, including repeated object IDs."""
    batch = "".join(f"{oid}\n" for _, oid, _ in entries).encode("ascii")
    stream = io.BytesIO(git(root, "cat-file", "--batch", data=batch))
    for path, oid, size in entries:
        if stream.readline() != f"{oid} blob {size}\n".encode("ascii"):
            raise ValueError("The selected Git object changed or is missing. Retry with a complete checkout.")
        content = stream.read(size)
        if len(content) != size or stream.read(1) != b"\n":
            raise ValueError("Git returned an incomplete source file.")
        yield path, text(content, path)
    if stream.read(1):
        raise ValueError("Git returned unexpected source data.")


def supported(path: str) -> bool:
    parts = path.casefold().split("/")
    return bool(
        len(path) <= 240 and len(parts) <= 30 and re.fullmatch(r"[a-zA-Z0-9_@+()\[\] .\-/]+", path)
        and not any(not p or p.startswith(".") or p in SKIP or p.strip() != p or p.endswith(".") for p in parts)
        and (PurePosixPath(path).suffix.lower().lstrip(".") in EXTENSIONS or PurePosixPath(path).name in PROJECT_FILES)
        and not re.search(r"(^|[._-])(credentials?|private[_-]?key|secrets?|tokens?|service[_-]?account)([._-]|$)", parts[-1])
        and not any(marker in parts[-1] for marker in (".gen.", ".generated.", ".min.", ".pb."))
    )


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


def text(data: bytes, path: str) -> str:
    if len(data) > MAX_FILE_BYTES or b"\0" in data:
        raise ValueError(f"Binary or oversized file {path}. Select up to 100 KB per file.")
    try:
        value = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError(f"Use UTF-8 source files. Check {path}.") from exc
    scanned = _scan_input(path, value)
    if problem := SECRET.search(scanned) or re.search(r"[\u202a-\u202e\u2066-\u2069]", scanned):
        line = scanned.count("\n", 0, problem.start()) + 1
        raise ValueError(f"Possible credentials or control characters in {path} at line {line}. Remove the file from the selection.")
    return value


def resolve_commit(root: Path, ref: str) -> str:
    if not ref or ref.startswith("-") or not ref.isprintable():
        raise ValueError("Supply a local Git branch, tag or commit.")
    try:
        value = git(root, "rev-parse", "--verify", "--end-of-options", f"{ref}^{{commit}}")
    except ValueError as exc:
        raise ValueError("Could not resolve a local commit. Check the reference and fetch the branch first.") from exc
    return value.decode("ascii").strip()


def branch_range(root: Path, base: str, head: str) -> tuple[str, str]:
    """Pin both tips once. Exclude worktree changes and unrelated updates on the base."""
    start, tip = resolve_commit(root, base), resolve_commit(root, head)
    try:
        common = git(root, "merge-base", "--all", start, tip).decode("ascii").splitlines()
    except ValueError as exc:
        raise ValueError("No common ancestor. Check the branches and whether this is a shallow checkout.") from exc
    if len(common) != 1:
        raise ValueError("These refs have multiple merge bases. Choose the intended ancestor with --base.")
    return common[0], tip


def checkout_root(folder: Path) -> tuple[Path, str]:
    """Keep Git-root paths in the exported patch, even for a single component."""
    folder = folder.resolve(strict=True)
    prefix = git(folder, "rev-parse", "--show-prefix").decode().removesuffix("\n")
    if not prefix:
        return folder, ""
    if not prefix.endswith("/") or not supported(prefix + "a.py"):
        raise ValueError("Choose a visible source directory in this checkout.")
    root = folder.parents[len(PurePosixPath(prefix).parts) - 1]
    if root / prefix != folder:
        raise ValueError("Cannot determine the Git root of this directory.")
    return root, prefix


class Selection(NamedTuple):
    prefix: str
    include: tuple[str, ...] = ()
    exclude: tuple[str, ...] = ()

    def allows(self, path: str) -> bool:
        if not path.startswith(self.prefix):
            return False
        relative = path[len(self.prefix):]
        return (not self.include or any(fnmatch.fnmatchcase(relative, p) for p in self.include)) and not any(
            fnmatch.fnmatchcase(relative, p) for p in self.exclude
        )


def git_link(root: Path, name: str, oid: str, size: int, *, check_disk: bool = False) -> str:
    """Resolve one literal relative Git object name, never open the filesystem link."""
    if not supported(name) or not 1 <= size <= 240:
        raise ValueError("Expected a short relative Git link between two supported source files.")
    data = git(root, "cat-file", "blob", oid)
    raw = data.decode("utf-8", errors="replace")
    parts = list(PurePosixPath(name).parent.parts)
    suffix = raw.removeprefix("./")
    while suffix.startswith("../") and parts:
        parts.pop()
        suffix = suffix[3:]
    if not supported(suffix):
        raise ValueError(f"{name} must point directly to a supported file inside the Git project.")
    target = "/".join([*parts, suffix])
    if not supported(target) or target == name or len(data) != size:
        raise ValueError("Unsupported Git link target.")
    if check_disk:
        entry = root / name
        if entry.parent.resolve() != entry.parent or not entry.is_symlink() or os.readlink(entry) != raw:
            raise ValueError(f"Git link {name} differs from its committed target. Re-import the project.")
    return target


def tree(root: Path, revision: str, selection: Selection, *, manifests: set[str] | None = None,
         links: dict[str, tuple[str, int]] | None = None):
    # Scope the object listing too. Brackets in a folder name are literal.
    paths = ["--", selection.prefix] if selection.prefix else []
    for row in git(root, "--literal-pathspecs", "ls-tree", "-rlz", revision, *paths).split(b"\0"):
        if not row:
            continue
        info, raw_path = row.split(b"\t", 1)
        mode, kind, oid, size = info.decode().split()
        path = raw_path.decode(errors="surrogateescape")
        if mode == "120000" and kind == "blob" and links is not None and selection.allows(path) and supported(path):
            links[path] = (oid, int(size))
        if kind != "blob" or mode not in {"100644", "100755"}:
            continue
        if manifests is not None:
            filename = path.rsplit("/", 1)[-1]
            if filename in SNAPSHOT_MARKERS and supported(path):
                manifests.add(path)
            elif filename in HIDDEN_TEST_CONFIG and supported(str(PurePosixPath(path).with_name(filename[1:]))):
                manifests.add(path)
        if selection.allows(path) and supported(path):
            yield path, oid, int(size)


def snapshot_commit(root: Path, commit: str | None) -> str:
    """Resolve only a locally available commit, with no checkout, fetch or mutable ref."""
    if commit is None:
        return resolve_commit(root, "HEAD")
    if not re.fullmatch(r"(?:[a-f0-9]{40}|[a-f0-9]{64})", commit) or resolve_commit(root, commit) != commit:
        raise ValueError("Use the full commit SHA from the PR with --commit.")
    return commit


def list_projects(folder: Path, *, commit: str | None = None) -> None:
    root, prefix = checkout_root(folder)
    revision = snapshot_commit(root, commit)
    oversized: dict[str, list[str]] = {}
    totals: dict[str, tuple[int, int, int]] = {".": (0, 0, 0)}
    manifests: dict[str, set[str]] = {".": set()}
    for path, _, size in tree(root, revision, Selection(prefix)):
        relative = path[len(prefix):]
        directory, _, filename = relative.rpartition("/")
        if filename in PROJECT_FILES:
            manifests.setdefault(directory or ".", set()).add(filename)
        while True:
            key = directory or "."
            count, total, largest = totals.get(key, (0, 0, 0))
            totals[key] = count + 1, total + size, max(largest, size)
            if size > MAX_FILE_BYTES and len(oversized.setdefault(key, [])) < 3:
                oversized[key].append(f"{relative} ({size:,} bytes)")
            if not directory:
                break
            directory = directory.rpartition("/")[0]
    label = "Commit" if commit else "HEAD"
    print(f"{label} {revision[:10]} · supported tracked files by directory · size estimates only")
    print("Pass a project directory instead of the entire checkout. Patch paths stay relative to the Git root.")
    for directory, markers in sorted(manifests.items()):
        count, total, largest = totals[directory]
        limit = " · narrow with --include or --exclude" if count > 200 or total > 650_000 or largest > MAX_FILE_BYTES else ""
        print(f"{directory} · {count} files · {total:,} bytes · {', '.join(sorted(markers)) or 'no manifest'}{limit}")
        if directory in oversized:
            print("  Over 100 KB (up to 3 shown) · " + ", ".join(oversized[directory]))


def checks_for(paths: set[str], changed: Iterable[str]) -> tuple[list[str], str]:
    # Convenience only. The API determines and signs the actual directory.
    roots = set()
    changed = list(changed)
    for path in changed:
        for parent in PurePosixPath(path).parents:
            if any(str(parent / name) in paths for name in PROJECT_FILES):
                roots.add(parent)
                break
        else:
            roots.add(PurePosixPath("."))
    if len(roots) > 1:
        raise ValueError("Selected edits span multiple projects. Review one project directory at a time.")
    directory = roots.pop() if roots else PurePosixPath(".")
    suffixes = {PurePosixPath(path).suffix.lower() for path in changed}
    commands = []
    if ".py" in suffixes:
        commands.append("pytest")
    if suffixes & {".js", ".jsx", ".ts", ".tsx", ".cjs", ".mjs", ".cts", ".mts"}:
        commands.append("npm test")
    if not commands and not suffixes & {".go", ".java", ".rs"}:
        if str(directory / "package.json") in paths:
            commands.append("npm test")
        elif any(p.endswith(".py") or PurePosixPath(p).name in PROJECT_FILES - {"package.json", "go.mod"} for p in paths):
            commands.append("pytest")
    return commands, str(directory)


def review_checks(files: dict[str, str], changed: Iterable[str], requested: str | list[str] | None, warnings: list[str] | None):
    paths = set(files)
    changed = list(changed)
    defaults, directory = checks_for(paths, changed)
    commands = [requested] if isinstance(requested, str) else requested or defaults
    if not commands:
        raise ValueError("No matching Python or Node check. Use --check for an existing test harness, or use repository CI.")
    if len(commands) > 3 or any(c not in CHECKS for c in commands):
        raise ValueError("Select at most three supported --check commands.")
    if len({"pytest" if c == "python -m pytest" else c for c in commands}) != len(commands):
        raise ValueError("Choose distinct checks. pytest and python -m pytest run the same command.")
    if warnings is not None:
        suffixes = {PurePosixPath(path).suffix.lower() for path in changed}
        if suffixes & {".go", ".java", ".rs"}:
            warnings.append("The bundled runner has no Go, Java or Rust toolchain. Use repository CI for native checks.")
        if ".py" in suffixes and all(c.startswith("npm ") for c in commands):
            warnings.append("Python edited with only npm checks. Verify the script covers Python or add --check pytest.")
        if "npm test" in defaults and not any(c.startswith("npm ") for c in commands):
            warnings.append("No Node check selected. Check package coverage or add --check 'npm test'.")
        manifest = str(PurePosixPath(directory) / "package.json")
        scripts = [c.split()[-1] for c in commands if c.startswith("npm ")]
        if scripts and manifest not in paths:
            warnings.append(f"Missing {manifest}. npm needs its scripts. Include the project configuration.")
        elif scripts:
            try:
                data = json.loads(files[manifest].removeprefix("\ufeff"))
                declared = data.get("scripts", {}) if isinstance(data, dict) else None
                if not isinstance(declared, dict):
                    raise ValueError
                for name in scripts:
                    if not isinstance(declared.get(name), str) or not declared[name].strip():
                        warnings.append(f"Missing script '{name}' in {manifest}. Select a different --check or add the script.")
            except (ValueError, RecursionError):
                warnings.append(f"Cannot read scripts from {manifest}. Check the package JSON before running.")
    return commands


def changes(
    root: Path, base: str, head: str | None, selection: Selection, *, staged: bool = False,
) -> tuple[dict[str, str], list[str], int]:
    raw = git(root, "diff", *(["--cached"] if staged else []), "--raw", "--no-abbrev", "--no-ext-diff", "--no-textconv", "--no-renames",
              "-z", base, *([head] if head else []), "--")
    rows = raw.rstrip(b"\0").split(b"\0") if raw else []
    changed: dict[str, str] = {}
    added: list[str] = []
    excluded = 0
    if len(rows) % 2:
        raise ValueError("Git returned incomplete change metadata.")
    for i in range(0, len(rows), 2):
        info, name = rows[i:i + 2]
        path = name.decode(errors="surrogateescape")
        if not selection.allows(path):
            excluded += 1
            continue
        old, new, _, oid, status = info.decode("ascii").split()
        if not supported(path):
            raise ValueError("A selected change is hidden, sensitive or unsupported. Narrow the selection with --include.")
        if status == "A" and new == "100644":
            added.append(path)
        elif status != "M" or old != ":" + new or new not in {"100644", "100755"}:
            raise ValueError(f"Only edits to regular files and new non-executable files are supported. Check {path}.")
        changed[path] = oid
    return changed, added, excluded


def worktree_additions(root: Path, selection: Selection, names: list[str]) -> tuple[list[str], int]:
    """Count eligible files without reading their bodies. Only exact names opt in."""
    prefix = selection.prefix
    requested = [prefix + name for name in names]
    if len(requested) > 5 or len(set(requested)) != len(requested):
        raise ValueError("Select up to five distinct untracked paths.")
    for path in requested:
        if not supported(path) or not selection._replace(include=()).allows(path):
            raise ValueError("Supply exact relative paths to supported source files matching your selection. Exclusions take precedence.")
        if not selection.allows(path):
            option = shlex.quote(glob.escape(path[len(prefix):]))
            raise ValueError(f"The untracked file is outside the selected paths. Add --include {option} to your command.")
    paths = git(root, "--literal-pathspecs", "ls-files", "--others", "--exclude-standard", "-z", "--",
                *([prefix] if prefix else []))
    eligible = set()
    for raw in paths.split(b"\0"):
        path = raw.decode(errors="surrogateescape")
        if selection.allows(path) and supported(path):
            eligible.add(path)
    if not set(requested).issubset(eligible):
        raise ValueError("Select an untracked, non-ignored source file relative to the project directory.")
    for path in requested:
        source = root / path
        if source.resolve() != source or not source.is_file() or source.stat().st_mode & 0o111:
            raise ValueError("An untracked file must be a regular, non-executable source file.")
    return requested, len(eligible) - len(requested)


def committed_edits(root: Path, changed: dict[str, str]) -> dict[str, str]:
    # Check sizes before asking Git to expand any blobs into memory.
    query = "".join(f"{oid}\n" for oid in changed.values()).encode("ascii")
    rows = git(root, "cat-file", "--batch-check", data=query).decode("ascii").splitlines()
    entries = []
    if len(rows) != len(changed):
        raise ValueError("Git returned incomplete blob metadata.")
    for i, (path, oid) in enumerate(changed.items()):
        info = rows[i]
        pieces = info.split()
        if len(pieces) != 3 or pieces[:2] != [oid, "blob"] or not pieces[2].isdigit():
            raise ValueError("Missing Git object. Use a complete local checkout.")
        if int(pieces[2]) > MAX_FILE_BYTES:
            raise ValueError(f"Keep {path} under 100 KB.")
        entries.append((path, oid, int(pieces[2])))
    return dict(blobs(root, entries))


def working_edits(root: Path, changed: dict[str, str]) -> dict[str, str]:
    edits = {}
    for path in changed:
        candidate = root / path
        if not candidate.is_file() or candidate.resolve() != candidate or candidate.stat().st_size > MAX_FILE_BYTES:
            raise ValueError(f"Only edits to regular files are supported. Check {path}.")
        edits[path] = text(candidate.read_bytes(), path)
    return edits


def missing_manifests(paths: set[str], manifests: set[str]) -> list[str]:
    """Find the closest tracked configuration skipped by a filter, without reading its contents."""
    if not manifests - paths:
        return []
    by_folder: dict[PurePosixPath, set[str]] = {}
    for path in manifests:
        by_folder.setdefault(PurePosixPath(path).parent, set()).add(path)
    missing = set()
    for path in paths:
        for parent in PurePosixPath(path).parents:
            if parent in by_folder:
                missing.update(by_folder[parent] - paths)
                break
    return sorted(missing)


def prepare(
    root: Path, *, review: bool, include: list[str], title: str | None = None,
    check: str | list[str] | None = None, base: str | None = None, head: str | None = None,
    staged: bool = False, with_untracked: list[str] | None = None, exclude: list[str] | None = None,
    warnings: list[str] | None = None, worktree: bool = False, git_links: list[str] | None = None,
    against: str | None = None, changed_tests: bool = False, commit: str | None = None,
) -> dict:
    if commit is not None and (
        review or staged or worktree or against or with_untracked or changed_tests or base is not None or head is not None
        or title or check
    ):
        raise ValueError("Use --commit for a starting snapshot, separately from reviews and working edits.")
    if git_links and (against or len(git_links) > 12 or len(set(git_links)) != len(git_links)):
        raise ValueError("Use up to 12 distinct --git-link paths with a local snapshot.")
    if against is not None and (str(UUID(against)) != against or not (review or staged or base is not None)):
        raise ValueError("Use --against with a connected repository ID and --review, --staged or --base.")
    if changed_tests and (not against or check):
        raise ValueError("Use --changed-tests with --against and omit --check.")
    if worktree and (review or staged or base is not None or head is not None or check or title):
        raise ValueError("Use --worktree by itself to capture your current code as the starting point for a new task.")
    if staged and (base is not None or head is not None or review):
        raise ValueError("Choose one review source. Use --staged by itself for changes in the Git index.")
    if with_untracked and (not (review or worktree) or base is not None or head is not None or staged):
        raise ValueError("Use --with-untracked only with --review or --worktree.")
    review = review or staged
    project = root.resolve(strict=True)
    root, prefix = checkout_root(project)
    if head is not None and base is None:
        raise ValueError("--head requires --base.")
    if base is not None:
        review = True
        revision, tip = branch_range(root, base, head if head is not None else "HEAD")
    else:
        revision, tip = snapshot_commit(root, commit), None
    name = re.sub(r"[^a-zA-Z0-9._-]", "-", project.name).strip("._-")[:80] or "checkout"
    sources: list[tuple[str, str, int]] = []
    total = 0
    selection = Selection(prefix, tuple(include), tuple(exclude or ()))
    manifests: set[str] = set()
    change_set = changes(root, revision, tip, selection, staged=staged) if against else None
    links: dict[str, tuple[str, int]] = {}
    for path, oid, size in tree(root, revision, selection, manifests=manifests, links=links):
        if change_set and path not in change_set[0]:
            continue
        total += size
        if size > MAX_FILE_BYTES:
            raise ValueError(
                f"{path} is {size:,} bytes. Select files up to 100 KB each. "
                "Use --exclude GLOB to omit a path, or --include GLOB to select only the code and tests you need."
            )
        if total > 650_000 or len(sources) >= 200:
            raise ValueError("Try --projects, pass a subfolder, or use --include to limit the snapshot to 200 files, 100 KB per file and 650 KB total.")
        sources.append((path, oid, size))
    if not sources and not against:
        raise ValueError("Select at least one tracked source file from the base, including the code or tests needed to run the check.")
    aliases: dict[str, str] = {}
    regular = {path for path, _, _ in sources}
    for relative in git_links or []:
        link = prefix + relative
        if link not in links:
            raise ValueError("Select a tracked file link matching your filters, relative to the supplied directory.")
        target = git_link(root, link, *links[link], check_disk=worktree or (review and not tip and not staged))
        if not target.startswith(prefix) or target not in regular:
            raise ValueError(f"Include the regular Git target of {relative} in this project too. Check --include and --exclude.")
        aliases[link] = target
    skipped_links = sorted(links.keys() - aliases.keys())
    if warnings is not None and skipped_links and not against:
        names = ", ".join(skipped_links[:3])
        warnings.append(f"Skipped {len(skipped_links)} Git link(s) ({names}). Inspect the targets first. "
                        "Use --git-link PATH and select both paths for a read-only copy of a tracked helper.")
    worktree_paths = []
    if worktree:
        changed, _, excluded = changes(root, revision, None, selection)
        untracked, omitted = worktree_additions(root, selection, with_untracked or [])
        for path in untracked:
            if path in changed or any(name == path for name, _, _ in sources):
                raise ValueError("An untracked file conflicts with the index. Resolve it before importing.")
            changed[path] = ""
        if len(changed) > 200:
            raise ValueError("Select at most 200 files. Narrow the working copy with --include.")
        original = dict(blobs(root, [row for row in sources if row[0] not in changed]))
        original.update(working_edits(root, changed))
        if len(original) > 200 or sum(len(body.encode()) for body in original.values()) > 650_000:
            raise ValueError("Limit the working copy to 200 files and 650 KB total.")
        worktree_paths = sorted(changed)
        if warnings is not None:
            if excluded:
                warnings.append(f"Partial working copy. {excluded} changed path(s) outside the selection.")
            if omitted:
                warnings.append(f"{omitted} untracked file(s) omitted. Add --with-untracked PATH to include one.")
    else:
        original = dict(blobs(root, sources))
        if not review and warnings is not None:
            dirty = git(root, "diff", "--name-only", "--no-ext-diff", "--no-textconv", "--no-renames", "-z", revision, "--")
            if any(name.decode(errors="surrogateescape") in original for name in dirty.split(b"\0")):
                warnings.append("Reading committed files only. Add --worktree for a task with local edits or --review to test them as a patch.")
    if aliases:
        if set(aliases.values()).intersection(worktree_paths):
            raise ValueError("Use unchanged Git targets for read-only links.")
        original.update({link: original[target] for link, target in aliases.items()})
        if len(original) > 200 or sum(len(body.encode()) for body in original.values()) > 650_000:
            raise ValueError("The Git-linked snapshot exceeds 200 files or 650 KB.")
    files = [{"path": path, "content": content} for path, content in original.items()]
    payload = {"name": name, "base_sha": revision, "files": files, "request_id": str(uuid4())}
    if aliases:
        payload["git_links"] = aliases
    if worktree_paths:
        payload["worktree_paths"] = worktree_paths
    if review:
        changed, added, excluded = change_set or changes(root, revision, tip, selection, staged=staged)
        untracked, omitted = ([], 0) if tip or staged else worktree_additions(root, selection, with_untracked or [])
        if any(path in original or path in changed for path in untracked):
            raise ValueError("A selected untracked file has a tracked counterpart. Resolve the index first.")
        changed.update(dict.fromkeys(untracked, ""))
        added.extend(untracked)
        if not 1 <= len(changed) <= 5:
            hint = "Stage changes in Git first." if staged else "Check your branch refs." if tip else (
                "Untracked files are excluded unless named with --with-untracked PATH."
            )
            raise ValueError(f"Select 1–5 edits or additions. {hint} Narrow the selection with --include.")
        if changed.keys() - set(added) - original.keys():
            raise ValueError("One of the changes has no matching original file. Check the source selection.")
        if set(aliases.values()).intersection(changed):
            raise ValueError("Use unchanged Git targets for read-only links.")
        updates = committed_edits(root, changed) if tip or staged else working_edits(root, changed)
        for path, content in updates.items():
            if original.get(path) == content:
                raise ValueError(f"Mode-only changes cannot be verified. Check {path}.")
        if len(original) + len(added) > 200 or sum(len(body.encode()) for body in (original | updates).values()) > 650_000:
            raise ValueError("Limit the updated snapshot to 200 files and 650 KB total.")
        if changed_tests:
            if not selected_tests(changed) or not all(p.endswith(".py") for p in changed):
                raise ValueError("Select only Python edits including at least one test_*.py or *_test.py.")
            commands = ["python -m pytest"]
        else:
            commands = review_checks(original | updates, changed, check, None if against else warnings)
        payload["proposal"] = {
            "title": title or f"Review changes in {name}", "command": commands[0],
            **({"additional_commands": commands[1:]} if len(commands) > 1 else {}),
            "files": [{"path": path, "content": content} for path, content in updates.items()],
            **({"added_paths": added} if added else {}),
            **({"head_sha": tip} if tip else {"checkout": "staged" if staged else "worktree"}),
            **({"untracked_paths": untracked} if untracked else {}),
            **({"omitted_untracked": omitted} if omitted else {}),
            **({"excluded_changes": excluded} if excluded else {}),
        }
    if against:
        payload["proposal"].update({
            "base_sha": revision, "before": {path: digest(content.encode()) for path, content in original.items()},
            "changed_tests": changed_tests,
        })
        # The server has the full checkout. Only the new bytes and expected
        # original hashes cross this boundary, even for large repositories.
        return payload
    selected = set(original) | {edit["path"] for edit in payload.get("proposal", {}).get("files", [])}
    fixtures = {path for path in manifests if PurePosixPath(path).name == "conftest.py"}
    hidden = {p for p in manifests if PurePosixPath(p).name in HIDDEN_TEST_CONFIG}
    missing = missing_manifests(selected, manifests - fixtures - hidden)
    omitted_hidden = sorted(hidden.intersection(
        str(folder / name) for file in selected if file.endswith(".py")
        for folder in PurePosixPath(file).parents for name in HIDDEN_TEST_CONFIG
    ))
    if omitted_hidden and warnings is not None:
        warnings.append(f"Hidden pytest configuration excluded ({', '.join(omitted_hidden[:3])}). "
                        "Compare the test paths and options with your checkout.")
    missing_count = len(missing) + len(omitted_hidden)
    # pytest loads fixtures from the entire ancestor chain, including those
    # outside the nearest configuration directory. Don't read excluded files.
    missing_fixtures = sorted((fixtures - selected).intersection(
        str(folder / "conftest.py")
        for file in selected if file.endswith(".py") and (
            PurePosixPath(file).name.startswith("test_") or file.endswith("_test.py")
        )
        for folder in PurePosixPath(file).parents
    ))
    if missing_fixtures and warnings is not None:
        options = " ".join("--include " + shlex.quote(glob.escape(path[len(prefix):])) for path in missing_fixtures[:3])
        warnings.append(
            f"pytest fixture configuration omitted ({', '.join(missing_fixtures[:3])}). "
            f"Missing fixtures can cause setup errors. Review your filters, include local helpers and add {options}."
        )
    if (missing_count or missing_fixtures) and review:
        # Keep omitted paths local. Only the count follows the proposal.
        payload["proposal"]["omitted_manifests"] = missing_count + len(missing_fixtures)
    if (missing_count or missing_fixtures) and not review:
        payload["omitted_config_count"] = missing_count + len(missing_fixtures)
    if missing and warnings is not None:
        names = ", ".join(missing[:3]) + (f" and {len(missing) - 3} more" if len(missing) > 3 else "")
        warnings.append(f"Project configuration omitted by filters ({names}). This may change the test directory or which tests run.")
    if len(json.dumps(payload, ensure_ascii=False).encode()) > 990_000:
        raise ValueError("The encoded snapshot exceeds the API limit. Narrow the selection with --include.")
    return payload


def selected_tests(paths: Iterable[str]) -> list[str]:
    return sorted(p for p in paths if re.fullmatch(
        r"(?:[a-zA-Z0-9_][a-zA-Z0-9_.-]*/)*(?:test_[a-zA-Z0-9_]+|[a-zA-Z0-9_]+_test)\.py", p,
    ))


def send(payload: dict, port: int, web_port: int = 3001, *, against: str | None = None) -> None:
    # Do not follow redirects, consult proxy variables or send Git credentials.
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=90)
    try:
        headers = {"Content-Type": "application/json"}
        endpoint = "/local/import"
        upload = {**payload, "trusted": True}
        if against is not None:
            endpoint = f"/repos/{UUID(against)}/changes"
            headers["X-RepoPilot-Intent"] = "review-checkout"
            upload = {"request_id": payload["request_id"], "proposal": payload["proposal"]}
        body = json.dumps(upload, ensure_ascii=False).encode()
        if len(body) > 990_000:
            raise ValueError("The encoded change exceeds the API limit. Narrow the selection.")
        connection.request("POST", endpoint, body, headers)
        response = connection.getresponse()
        if response.status != 201:
            detail = "Check the repository, base revision and owner permissions." if against else "Check local mode, source limits and your permissions."
            if response.status in {403, 409, 422}:
                try:
                    error = json.loads(response.read(2048))
                except ValueError:
                    error = None
                reason = error.get("detail") if isinstance(error, dict) else None
                if isinstance(reason, str) and reason.isprintable():
                    detail = reason[:320]
            raise ValueError(f"Import refused (HTTP {response.status}). {detail}")
        result = json.loads(response.read(4096))
    finally:
        connection.close()
    destination = "issues/" + result["issue_id"] if result.get("issue_id") else "repositories/" + result["repository_id"]
    print(f"Open http://localhost:{web_port}/#{destination}")


def fetch_review(port: int, run: str, patch: str) -> dict:
    if str(UUID(run)) != run or not re.fullmatch("[0-9a-f]{64}", patch):
        raise ValueError("Copy the full run ID and patch hash from the finished local review.")
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=20)
    try:
        connection.request("GET", f"/local/checkout/{run}?patch_hash={patch}")
        response = connection.getresponse()
        if response.status != 200:
            raise ValueError(
                f"Review unavailable (HTTP {response.status}). Check the local port, finish reviewing this patch "
                "in RepoPilot and copy its command again."
            )
        # Reject redirects and excessively large responses. Never send local files.
        raw = response.read(1_500_001)
        if len(raw) > 1_500_000:
            raise ValueError("The review is too large.")
        payload = json.loads(raw)
    finally:
        connection.close()
    if not isinstance(payload, dict) or payload.get("run") != run or payload.get("patch") != patch:
        raise ValueError("The server returned a different review.")
    return payload


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def verify_review(payload: dict) -> dict[str, bytes]:
    """Reconstruct the approved digest independently of the server's paths and metadata."""
    original, imported, files = (payload.get(name) for name in ("original", "imported", "files"))
    if (
        payload.get("version") != 1 or not isinstance(original, dict) or not 1 <= len(original) <= 200
        or not isinstance(imported, dict) or len(imported) > 5 or not isinstance(files, dict) or not 1 <= len(files) <= 5
        or any(not re.fullmatch(r"[0-9a-f]{64}", str(value)) for group in (original, imported) for value in group.values())
        or not re.fullmatch(r"[0-9a-f]{40}(?:[0-9a-f]{24})?", str(payload.get("base")))
        or (payload.get("tip") is not None and not re.fullmatch(r"[0-9a-f]{40}(?:[0-9a-f]{24})?", str(payload["tip"])))
    ):
        raise ValueError("Invalid checkout evidence.")
    all_paths = original.keys() | imported.keys() | files.keys()
    paths = {name.casefold() for name in all_paths}
    if (
        len(paths) != len(all_paths) or not all(supported(name) for name in all_paths)
        or any(str(folder) in paths for name in paths for folder in PurePosixPath(name).parents)
    ):
        raise ValueError("The review has unsafe, unsupported or conflicting paths.")
    review_links(payload, files)
    edits = {}
    changes = []
    for name, content in sorted(files.items()):
        if not isinstance(content, str):
            raise ValueError("Expected plain text changes.")
        raw = content.encode("utf-8")
        text(raw, name)
        edits[name] = raw
        changes.append({
            "path": name, "change_type": "modify" if name in original else "create",
            "before_sha256": original.get(name), "after_sha256": digest(raw),
        })
    if digest(json.dumps({"changes": changes}, sort_keys=True, separators=(",", ":")).encode()) != payload.get("patch"):
        raise ValueError("The file contents do not match the approved patch hash.")
    return edits


def checkout_bytes(root: Path, name: str) -> bytes | None:
    file = root / name
    if file.is_symlink() or file.resolve() != file:
        raise ValueError(f"Cannot return changes through a link. Check {name}.")
    if any((folder / ".git").exists() for folder in file.parents if folder != root and root in folder.parents):
        raise ValueError(f"Cannot cross a nested Git checkout at {name}.")
    if not file.exists():
        return None
    if not file.is_file() or file.stat().st_size > MAX_FILE_BYTES:
        raise ValueError(f"Expected a small regular file at {name}.")
    with file.open("rb") as source:
        return source.read(MAX_FILE_BYTES + 1)


def file_delta(name: str, before: bytes | None, after: bytes) -> bytes:
    def label(folder: str) -> str:
        value = folder + "/" + name
        return json.dumps(value) if " " in name else value

    def lines(raw: bytes) -> list[str]:
        pieces = raw.decode("utf-8").split("\n")
        return [line + "\n" for line in pieces[:-1]] + ([pieces[-1]] if pieces[-1] else [])

    a, b = label("a"), label("b")
    result = [f"diff --git {a} {b}\n"]
    if before is None:
        result.append("new file mode 100644\n")
    for line in difflib.unified_diff(lines(before or b""), lines(after), fromfile=a if before is not None else "/dev/null", tofile=b):
        result.append(line)
        if not line.endswith("\n"):
            result.append("\n\\ No newline at end of file\n")
    return "".join(result).encode("utf-8")


def review_links(review: dict, files: dict) -> dict[str, str]:
    links = review.get("git_links", {})
    original = review["original"]
    if (not isinstance(links, dict) or len(links) > 12
            or not all(isinstance(p, str) and supported(p) for p in [*links, *links.values()])
            or links.keys() & set(links.values())
            or (links.keys() | set(links.values())) & (review["imported"].keys() | files.keys())
            or any(name not in original or original[name] != original.get(target) for name, target in links.items())):
        raise ValueError("Invalid read-only Git link evidence.")
    return links


def link_entries(root: Path, head: str, links: dict[str, str], original: dict) -> dict[str, tuple[bytes, bytes]]:
    """Verify both sides from Git itself. A server cannot grant permission to traverse a link."""
    if not links:
        return {}
    wanted = links.keys() | set(links.values())
    entries = {}
    targets = []
    for row in git(root, "--literal-pathspecs", "ls-tree", "-lz", head, "--", *sorted(wanted)).split(b"\0"):
        if not row:
            continue
        info, raw_path = row.split(b"\t", 1)
        name = raw_path.decode()
        mode, kind, oid, size = info.split()
        if kind != b"blob" or name not in wanted or name in entries:
            raise ValueError("Invalid Git link entries in HEAD.")
        if name in links:
            if (mode != b"120000"
                    or git_link(root, name, oid.decode(), int(size), check_disk=True) != links[name]):
                raise ValueError(f"Git link {name} does not match the snapshot.")
        elif mode in {b"100644", b"100755"} and int(size) <= MAX_FILE_BYTES:
            targets.append((name, oid.decode(), int(size)))
        else:
            raise ValueError(f"Expected a regular Git target for {name}.")
        entries[name] = (mode, oid)
    if entries.keys() != wanted or any(digest(value.encode()) != original[name] for name, value in blobs(root, targets)):
        raise ValueError("The committed Git link targets differ from this snapshot.")
    return entries


def checkout_delta(root: Path, review: dict, files: dict[str, bytes]) -> bytes:
    """Accept only the base, the developer's precise original export, or the reviewed result."""
    head = resolve_commit(root, "HEAD")
    if head not in {review["base"], review.get("tip")}:
        raise ValueError(f"HEAD changed. Open a checkout at {review['base']} or import your new work.")
    original, imported = review["original"], review["imported"]
    names = sorted(original.keys() | imported.keys() | files.keys())
    links = review_links(review, files)
    pinned = link_entries(root, head, links, original)
    index = git(root, "--literal-pathspecs", "ls-files", "--stage", "-z", "--", *names)
    staged = set()
    for entry in index.split(b"\0"):
        if not entry:
            continue
        mode, oid, stage = entry.split(b"\t", 1)[0].split()
        name = entry.split(b"\t", 1)[1].decode()
        if name in pinned and pinned[name] != (mode, oid):
            raise ValueError(f"The staged Git link or target {name} changed. Re-import the project.")
        if (name not in links and mode not in {b"100644", b"100755"}) or stage != b"0" or name not in names:
            raise ValueError("Resolve conflicts, path collisions or non-regular index entries first.")
        staged.add(name)
    if pinned.keys() - staged:
        raise ValueError("Restore the staged Git links and their targets before applying.")
    chunks = []
    for name in names:
        if name in links:
            continue
        current = checkout_bytes(root, name)
        if name in files and current == files[name]:
            continue
        actual = digest(current) if current is not None else None
        if name not in files:
            # This path was either unchanged, or deliberately omitted from the final patch.
            if actual != original.get(name):
                raise ValueError(f"Other work in {name} differs from the reviewed source. Use a clean checkout or re-import.")
            continue
        if actual != original.get(name) and (actual is None or actual != imported.get(name)):
            raise ValueError(f"Unrecognized edits in {name}. Keep them and import a fresh review.")
        if current is None and name in staged:
            raise ValueError(f"{name} has a staged copy and is missing on disk. Resolve it before applying.")
        chunks.append(file_delta(name, current, files[name]))
    return b"".join(chunks)


def receive(checkout: Path, run: str, patch: str, port: int, *, apply: bool, output: Path | None) -> None:
    if any(name in os.environ for name in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR")):
        raise ValueError("Run outside a Git hook or redirected Git environment.")
    root, prefix = checkout_root(checkout)
    if prefix or git(root, "rev-parse", "--is-inside-work-tree").strip() != b"true":
        raise ValueError("Pass the Git root when receiving a review, including for nested projects.")
    review = fetch_review(port, run, patch)
    edits = verify_review(review)
    delta = checkout_delta(root, review, edits)
    count = len(review["original"])
    print(f"Reviewed {patch[:12]} · {len(edits)} {'path' if len(edits) == 1 else 'paths'} · "
          f"{count} original {'file' if count == 1 else 'files'} checked")
    if not delta:
        print("Already matches the reviewed result. No files changed.")
        return
    args = ("-c", "apply.ignorewhitespace=no", "apply", "--whitespace=nowarn")
    try:
        git(root, *args, "--check", "-", data=delta)
    except ValueError as exc:
        raise ValueError("Git could not apply this correction cleanly. Inspect the checkout or start from the base.") from exc
    for name, result in edits.items():
        prior = checkout_bytes(root, name)
        action = "Already matches" if result == prior else "Create" if prior is None else "Update"
        print(action, name)
    if output:
        with os.fdopen(os.open(output, os.O_CREAT | os.O_WRONLY | os.O_EXCL, 0o600), "wb") as out:
            out.write(delta)
        print(f"Saved only the remaining changes to {output}. Protect this file like source code.")
    elif apply:
        if checkout_delta(root, review, edits) != delta:
            raise ValueError("Files changed during preview. Check them before applying again.")
        try:
            git(root, *args, "-", data=delta)
        except ValueError as exc:
            raise ValueError("Git could not apply this change. Inspect git status before retrying.") from exc
        if any(checkout_bytes(root, name) != result for name, result in edits.items()):
            raise ValueError("The files after git apply differ from the reviewed bytes. Inspect git status.")
        print("Applied and verified the reviewed files. Nothing was staged or committed.")
    else:
        print("Preview only. Add --output FILE to inspect the remaining patch or --apply to update the working tree.")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("checkout", nargs="?", type=Path, default=Path.cwd())
    parser.add_argument("--commit", metavar="SHA", help="Read a snapshot at this full local commit ID without switching branches.")
    parser.add_argument("--projects", action="store_true", help="List tracked projects and sizes at HEAD or --commit. Reads metadata only.")
    parser.add_argument("--worktree", action="store_true", help="Use tracked working files as the original snapshot, including uncommitted test changes.")
    parser.add_argument("--review", action="store_true", help="Include tracked working edits relative to HEAD for exact replay.")
    parser.add_argument("--staged", action="store_true", help="Review only the Git index compared with HEAD. Ignore unstaged edits.")
    parser.add_argument("--with-untracked", action="append", default=[], metavar="PATH",
                        help="With --review or --worktree, include one exact untracked file relative to the supplied directory. Repeat for more.")
    parser.add_argument("--base", metavar="REF", help="Review committed changes since the common ancestor of REF and HEAD. Ignores all uncommitted edits.")
    parser.add_argument("--head", metavar="REF", help="With --base, review a specific local branch, tag or commit instead of HEAD.")
    parser.add_argument("--title")
    parser.add_argument("--against", metavar="REPOSITORY_ID", help="Review edits on an indexed GitHub App revision. Sends only edited files and base hashes.")
    parser.add_argument("--changed-tests", action="store_true", help="With --against, run pytest on just the changed Python tests from the repository root.")
    parser.add_argument("--check", choices=CHECKS, action="append", help="Override suggested checks. Repeat for up to three.")
    parser.add_argument("--git-link", action="append", default=[], metavar="PATH",
                        help="Copy one selected Git link from a selected regular file at the same commit. Both stay read-only.")
    parser.add_argument("--include", action="append", default=[], metavar="GLOB", help="Match a path relative to the supplied checkout or subfolder. Repeat to include tests.")
    parser.add_argument("--exclude", action="append", default=[], metavar="GLOB",
                        help="Exclude matching relative paths from source and edits. Repeatable. * spans folders.")
    parser.add_argument("--receive", metavar="RUN", help="Compare a finished local review against the checkout without writing changes.")
    parser.add_argument("--patch", metavar="HASH", help="Full approved SHA-256 patch identity for --receive.")
    actions = parser.add_mutually_exclusive_group()
    actions.add_argument("--apply", action="store_true", help="With --receive, explicitly apply remaining reviewed edits without staging them.")
    actions.add_argument("--output", type=Path, help="Save a private import JSON or the remaining diff with --receive. Never overwrites a file.")
    actions.add_argument("--send", action="store_true", help="Confirm trusted code and import through the loopback API. Does not execute it.")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--web-port", type=int, default=3001, help="Port used for the printed link after --send.")
    args = parser.parse_args()
    try:
        if not (0 < args.port < 65536 and 0 < args.web_port < 65536):
            raise ValueError("Supply a valid port number.")
        if (args.against is not None or args.changed_tests) and (
            args.receive or args.patch or args.apply or args.output or args.projects or args.worktree
        ):
            raise ValueError("Use --against only for checkout reviews. Preview first, then use --send.")
        if args.receive is not None or args.patch is not None or args.apply:
            if (
                not args.receive or not args.patch or args.send or args.projects or args.commit is not None or args.review or args.worktree or args.include or args.exclude
                or args.staged or args.git_link or args.with_untracked or args.title or args.check or args.base is not None or args.head is not None
            ):
                raise ValueError("Use --receive RUN --patch HASH with a Git root, separately from export options.")
            receive(args.checkout, args.receive, args.patch, args.port, apply=args.apply, output=args.output)
            return 0
        if args.projects:
            if args.output or args.send or args.review or args.worktree or args.staged or args.git_link or args.with_untracked or args.include or args.exclude or args.base or args.head or args.title or args.check:
                raise ValueError("Use --projects with a checkout or project directory and optional --commit.")
            list_projects(args.checkout, commit=args.commit)
            return 0
        if (args.title or args.check) and not args.review and not args.staged and args.base is None:
            raise ValueError("--title and --check require --review, --staged or --base.")
        warnings: list[str] = []
        payload = prepare(args.checkout, review=args.review, worktree=args.worktree, include=args.include, exclude=args.exclude, title=args.title, check=args.check,
                          base=args.base, head=args.head, staged=args.staged, with_untracked=args.with_untracked, warnings=warnings,
                          against=args.against, changed_tests=args.changed_tests, git_links=args.git_link, commit=args.commit)
        proposal = payload.get("proposal", {})
        edited = {file["path"] for file in proposal.get("files", [])}
        base = payload["base_sha"][:10]
        ref = f"Base {base} → {proposal['head_sha'][:10]} (committed only)" if "head_sha" in proposal else f"HEAD {base}"
        if args.commit:
            ref = f"Commit {base} (tracked files only)"
        elif args.worktree:
            ref += " + working copy as original"
            edited = set(payload.get("worktree_paths", []))
        elif args.staged:
            ref += " (staged only)"
        elif args.review and not args.base:
            ref += " (working tree)"
        changes_label = "change" if len(edited) == 1 else "changes"
        count = len(payload["files"])
        unit = "source file" if count == 1 else "source files"
        print(f"{payload['name']} · {ref} · {count} {unit} · {len(edited)} {changes_label}")
        untracked = set()
        if args.worktree and args.with_untracked:
            _, prefix = checkout_root(args.checkout)
            untracked = {prefix + path for path in args.with_untracked}
        for file in payload["files"]:
            if file["path"] in payload.get("git_links", {}):
                print("L", file["path"], "←", payload["git_links"][file["path"]], "(read-only Git copy)")
            elif file["path"] in untracked:
                print("?", file["path"], "(untracked)")
            else:
                print("M" if file["path"] in edited else " ", file["path"])
        for name in proposal.get("added_paths", []):
            print("A", name, "(untracked)" if name in proposal.get("untracked_paths", []) else "(tracked)")
        for warning in warnings:
            print(warning, file=sys.stderr)
        if proposal.get("omitted_untracked"):
            print(f"{proposal['omitted_untracked']} eligible untracked file(s) omitted. Add --with-untracked PATH to include one.")
        if proposal.get("excluded_changes"):
            print(f"Partial review. {proposal['excluded_changes']} changed path(s) outside the selection.")
        if args.against:
            print(f"Connected review · {args.against} · sends changed files and base hashes only. No push.")
            if args.changed_tests:
                print("Check after approval · python -m pytest " + " ".join(selected_tests(edited)) + " · repository root")
            else:
                for command in [proposal["command"], *proposal.get("additional_commands", [])]:
                    print(f"Check after approval · {command} · project directory from the GitHub index")
        elif proposal:
            _, directory = checks_for({f["path"] for f in payload["files"]} | edited, edited)
            for command in [proposal["command"], *proposal.get("additional_commands", [])]:
                print(f"Check after approval · {command} · directory {directory}")
        if args.output:
            with os.fdopen(os.open(args.output, os.O_CREAT | os.O_WRONLY | os.O_EXCL, 0o600), "w", encoding="utf-8") as out:
                json.dump(payload, out, ensure_ascii=False)
            print(f"Private source saved to {args.output}. Keep this file outside version control.")
        elif args.send:
            send(payload, args.port, args.web_port, against=args.against)
        elif args.against:
            print("Preview only. Check for private data, then add --send to submit for approval.")
        else:
            print("Preview only. Check for private data, then add --output FILE or --send to import trusted code.")
    except (OSError, ValueError, http.client.HTTPException) as exc:
        print(f"RepoPilot could not complete the checkout operation. {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
