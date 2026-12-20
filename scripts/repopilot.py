#!/usr/bin/env python3
"""Preview a Git export or bring back a finished local review. Read-only by default."""

from __future__ import annotations

import argparse
import difflib
import fnmatch
import hashlib
import http.client
import io
import json
import os
import re
import subprocess
import sys
from pathlib import Path, PurePosixPath
from typing import Iterable, NamedTuple
from uuid import UUID, uuid4

EXTENSIONS = {"cjs", "cts", "mts", "go", "java", "js", "jsx", "json", "md", "mjs", "py", "rs", "toml", "ts", "tsx", "txt", "yaml", "yml"}
SKIP = {"build", "coverage", "dist", "htmlcov", "node_modules", "out", "secrets", "target", "vendor", "venv", "__pycache__"}
CHECKS = ("pytest", "python -m pytest", "npm test", "npm run lint", "npm run typecheck", "ruff check .", "mypy .")
SECRET = re.compile(
    r"""(?ix)ghp_[a-z0-9_]{20,}|github_pat_[a-z0-9_]{20,}|AKIA[a-z0-9]{16}|sk-[a-z0-9_-]{13,}"""
    r"""|-----BEGIN\s+(?:RSA\s+|EC\s+|OPENSSH\s+)?PRIVATE\s+KEY-----"""
    r"""|["']?(?:api[_-]?key|password|secret|token|authorization|private[_-]?key)["']?\s*(?:=|:\s*["'])\s*[^\s,;]+"""
)
MAX_FILE_BYTES = 100_000
PROJECT_FILES = {"pyproject.toml", "requirements.txt", "package.json", "setup.cfg", "pytest.ini", "pytest.toml", "tox.ini", "go.mod"}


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


def text(data: bytes, path: str) -> str:
    if len(data) > MAX_FILE_BYTES or b"\0" in data:
        raise ValueError(f"Binary or oversized file {path}. Select up to 100 KB per file.")
    try:
        value = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError(f"Use UTF-8 source files. Check {path}.") from exc
    if SECRET.search(value) or re.search(r"[\u202a-\u202e\u2066-\u2069]", value):
        raise ValueError(f"Possible credentials or control characters in {path}. Remove the file from the selection.")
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


def tree(root: Path, revision: str, selection: Selection, *, manifests: set[str] | None = None):
    # Scope the object listing too. Brackets in a folder name are literal.
    paths = ["--", selection.prefix] if selection.prefix else []
    for row in git(root, "--literal-pathspecs", "ls-tree", "-rlz", revision, *paths).split(b"\0"):
        if not row:
            continue
        info, raw_path = row.split(b"\t", 1)
        mode, kind, oid, size = info.decode().split()
        path = raw_path.decode(errors="surrogateescape")
        if kind != "blob" or mode not in {"100644", "100755"}:
            continue
        if manifests is not None and path.rsplit("/", 1)[-1] in PROJECT_FILES and supported(path):
            manifests.add(path)
        if selection.allows(path) and supported(path):
            yield path, oid, int(size)


def list_projects(folder: Path) -> None:
    root, prefix = checkout_root(folder)
    revision = resolve_commit(root, "HEAD")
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
    print(f"HEAD {revision[:10]} · supported tracked files by directory · size estimates only")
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
    if any(not supported(path) or not selection.allows(path) for path in requested):
        raise ValueError("Supply exact relative paths to supported source files matching your selection.")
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
    warnings: list[str] | None = None,
) -> dict:
    if staged and (base is not None or head is not None or review):
        raise ValueError("Choose one review source. Use --staged by itself for changes in the Git index.")
    if with_untracked and (not review or base is not None or head is not None or staged):
        raise ValueError("Use --with-untracked only with --review for a working tree.")
    review = review or staged
    project = root.resolve(strict=True)
    root, prefix = checkout_root(project)
    if head is not None and base is None:
        raise ValueError("--head requires --base.")
    if base is not None:
        review = True
        revision, tip = branch_range(root, base, head if head is not None else "HEAD")
    else:
        revision, tip = resolve_commit(root, "HEAD"), None
    name = re.sub(r"[^a-zA-Z0-9._-]", "-", project.name).strip("._-")[:80] or "checkout"
    sources: list[tuple[str, str, int]] = []
    total = 0
    selection = Selection(prefix, tuple(include), tuple(exclude or ()))
    manifests: set[str] = set()
    for path, oid, size in tree(root, revision, selection, manifests=manifests):
        total += size
        if size > MAX_FILE_BYTES:
            raise ValueError(
                f"{path} is {size:,} bytes. Select files up to 100 KB each. "
                "Use --exclude GLOB to omit a path, or --include GLOB to select only the code and tests you need."
            )
        if total > 650_000 or len(sources) >= 200:
            raise ValueError("Try --projects, pass a subfolder, or use --include to limit the snapshot to 200 files, 100 KB per file and 650 KB total.")
        sources.append((path, oid, size))
    if not sources:
        raise ValueError("Select at least one tracked source file from the base, including the code or tests needed to run the check.")
    original = dict(blobs(root, sources))
    files = [{"path": path, "content": content} for path, content in original.items()]
    payload = {"name": name, "base_sha": revision, "files": files, "request_id": str(uuid4())}
    if review:
        changed, added, excluded = changes(root, revision, tip, selection, staged=staged)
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
        updates = committed_edits(root, changed) if tip or staged else working_edits(root, changed)
        for path, content in updates.items():
            if original.get(path) == content:
                raise ValueError(f"Mode-only changes cannot be verified. Check {path}.")
        if len(original) + len(added) > 200 or sum(len(body.encode()) for body in (original | updates).values()) > 650_000:
            raise ValueError("Limit the updated snapshot to 200 files and 650 KB total.")
        commands = review_checks(original | updates, changed, check, warnings)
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
    selected = set(original) | {edit["path"] for edit in payload.get("proposal", {}).get("files", [])}
    missing = missing_manifests(selected, manifests)
    if missing and review:
        # Keep omitted paths local. Only the count follows the proposal.
        payload["proposal"]["omitted_manifests"] = len(missing)
    if missing and warnings is not None:
        names = ", ".join(missing[:3]) + (f" and {len(missing) - 3} others" if len(missing) > 3 else "")
        warnings.append(f"Project configuration omitted by filters ({names}). This may change the test directory or which tests run.")
    if len(json.dumps(payload, ensure_ascii=False).encode()) > 990_000:
        raise ValueError("The encoded snapshot exceeds the API limit. Narrow the selection with --include.")
    return payload


def send(payload: dict, port: int, web_port: int = 3001) -> None:
    # Do not follow redirects, consult proxy variables or send Git credentials.
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=90)
    try:
        body = json.dumps({**payload, "trusted": True}, ensure_ascii=False).encode()
        connection.request("POST", "/local/import", body, {"Content-Type": "application/json"})
        response = connection.getresponse()
        if response.status != 201:
            raise ValueError(f"Import refused (HTTP {response.status}). Check local mode, source limits and your permissions.")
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


def checkout_delta(root: Path, review: dict, files: dict[str, bytes]) -> bytes:
    """Accept only the base, the developer's precise original export, or the reviewed result."""
    head = resolve_commit(root, "HEAD")
    if head not in {review["base"], review.get("tip")}:
        raise ValueError(f"HEAD changed. Open a checkout at {review['base']} or import your new work.")
    original, imported = review["original"], review["imported"]
    names = sorted(original.keys() | imported.keys() | files.keys())
    index = git(root, "--literal-pathspecs", "ls-files", "--stage", "-z", "--", *names)
    staged = set()
    for entry in index.split(b"\0"):
        if not entry:
            continue
        mode, _, stage = entry.split(b"\t", 1)[0].split()
        name = entry.split(b"\t", 1)[1].decode()
        if mode not in {b"100644", b"100755"} or stage != b"0" or name not in names:
            raise ValueError("Resolve conflicts, path collisions or non-regular index entries first.")
        staged.add(name)
    chunks = []
    for name in names:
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
    print(f"Reviewed {patch[:12]} · {len(edits)} paths · {len(review['original'])} original files checked")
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
    parser.add_argument("--projects", action="store_true", help="List tracked projects and sizes at HEAD. Reads metadata only.")
    parser.add_argument("--review", action="store_true", help="Include tracked working edits relative to HEAD for exact replay.")
    parser.add_argument("--staged", action="store_true", help="Review only the Git index compared with HEAD. Ignore unstaged edits.")
    parser.add_argument("--with-untracked", action="append", default=[], metavar="PATH",
                        help="With --review, include one exact untracked file relative to the supplied directory. Repeat for more.")
    parser.add_argument("--base", metavar="REF", help="Review committed changes since the common ancestor of REF and HEAD. Ignores all uncommitted edits.")
    parser.add_argument("--head", metavar="REF", help="With --base, review a specific local branch, tag or commit instead of HEAD.")
    parser.add_argument("--title")
    parser.add_argument("--check", choices=CHECKS, action="append", help="Override suggested checks. Repeat for up to three.")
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
        if args.receive is not None or args.patch is not None or args.apply:
            if (
                not args.receive or not args.patch or args.send or args.projects or args.review or args.include or args.exclude
                or args.staged or args.with_untracked or args.title or args.check or args.base is not None or args.head is not None
            ):
                raise ValueError("Use --receive RUN --patch HASH with a Git root, separately from export options.")
            receive(args.checkout, args.receive, args.patch, args.port, apply=args.apply, output=args.output)
            return 0
        if args.projects:
            if args.output or args.send or args.review or args.staged or args.with_untracked or args.include or args.exclude or args.base or args.head or args.title or args.check:
                raise ValueError("Use --projects by itself with a checkout or project directory.")
            list_projects(args.checkout)
            return 0
        if (args.title or args.check) and not args.review and not args.staged and args.base is None:
            raise ValueError("--title and --check require --review, --staged or --base.")
        warnings: list[str] = []
        payload = prepare(args.checkout, review=args.review, include=args.include, exclude=args.exclude, title=args.title, check=args.check,
                          base=args.base, head=args.head, staged=args.staged, with_untracked=args.with_untracked, warnings=warnings)
        proposal = payload.get("proposal", {})
        edited = {file["path"] for file in proposal.get("files", [])}
        base = payload["base_sha"][:10]
        ref = f"Base {base} → {proposal['head_sha'][:10]} (committed only)" if "head_sha" in proposal else f"HEAD {base}"
        if args.staged:
            ref += " (staged only)"
        elif args.review and not args.base:
            ref += " (working tree)"
        changes_label = "change" if len(edited) == 1 else "changes"
        print(f"{payload['name']} · {ref} · {len(payload['files'])} source files · {len(edited)} {changes_label}")
        for file in payload["files"]:
            print("M" if file["path"] in edited else " ", file["path"])
        for name in proposal.get("added_paths", []):
            print("A", name, "(untracked)" if name in proposal.get("untracked_paths", []) else "(tracked)")
        for warning in warnings:
            print(warning, file=sys.stderr)
        if proposal.get("omitted_untracked"):
            print(f"{proposal['omitted_untracked']} eligible untracked file(s) omitted. Add --with-untracked PATH to include one.")
        if proposal.get("excluded_changes"):
            print(f"Partial review. {proposal['excluded_changes']} changed path(s) outside the selection.")
        if proposal:
            _, directory = checks_for({f["path"] for f in payload["files"]} | edited, edited)
            for command in [proposal["command"], *proposal.get("additional_commands", [])]:
                print(f"Check after approval · {command} · directory {directory}")
        if args.output:
            with os.fdopen(os.open(args.output, os.O_CREAT | os.O_WRONLY | os.O_EXCL, 0o600), "w", encoding="utf-8") as out:
                json.dump(payload, out, ensure_ascii=False)
            print(f"Private source saved to {args.output}. Keep this file outside version control.")
        elif args.send:
            send(payload, args.port, args.web_port)
        else:
            print("Preview only. Check for private data, then add --output FILE or --send to import trusted code.")
    except (OSError, ValueError, http.client.HTTPException) as exc:
        print(f"RepoPilot could not complete the checkout operation. {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
