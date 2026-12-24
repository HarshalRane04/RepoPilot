"""Recover missing PR text from GitHub's unified diff, strictly for read-only display."""

from __future__ import annotations

import re

from pydantic import BaseModel, Field

_INDEX = re.compile(r"index ([0-9a-f]{7,40})\.\.([0-9a-f]{7,40})(?: \d{6})?")
_HUNK = re.compile(r"@@ -\d{1,10}(?:,(\d{1,10}))? \+\d{1,10}(?:,(\d{1,10}))? @@(?: .*)?")


class RemoteFile(BaseModel):
    filename: str = Field(min_length=1, max_length=2048)
    previous_filename: str | None = Field(default=None, max_length=2048)
    sha: str | None = None
    patch: str | None = None
    status: str
    additions: int = Field(ge=0)
    deletions: int = Field(ge=0)


def candidate(row: RemoteFile, limit: int) -> bool:
    if (not row.sha or not re.fullmatch(r"[0-9a-f]{40}", row.sha)
            or row.status not in {"modified", "added", "removed"} or row.previous_filename
            or not 0 < row.additions + row.deletions <= limit // 2):
        return False
    if not row.patch:
        return True
    if len(row.patch.encode()) > limit or "\x00" in row.patch:
        return False
    return (not row.patch.startswith("@@ ") or row.patch.count("\n+") != row.additions
            or row.patch.count("\n-") != row.deletions)


def _complete(patch: str, row: RemoteFile) -> bool:
    """Check individual hunk lengths as well as file totals, including final context."""
    if not patch.startswith("@@ ") or "\x00" in patch:
        return False
    plus = minus = old = new = 0
    for line in patch.split("\n"):
        if line.startswith("@@ "):
            header = _HUNK.fullmatch(line)
            if old or new or not header:
                return False
            old, new = int(header[1] or 1), int(header[2] or 1)
        elif line.startswith("+"):
            new -= 1
            plus += 1
        elif line.startswith("-"):
            old -= 1
            minus += 1
        elif line.startswith(" "):
            old -= 1
            new -= 1
        elif line != r"\ No newline at end of file":
            return False
        if old < 0 or new < 0:
            return False
    return old == new == 0 and plus == row.additions and minus == row.deletions


def _matching_patch(block: bytes, row: RemoteFile, limit: int) -> str | None:
    # Accept only literal matching paths. Quoted, renamed, binary and unusual
    # formats retain the original warning. Never apply or follow a diff path.
    if len(block) > limit + 10_000 or not block.endswith(b"\n"):
        return None
    try:
        raw = block.decode("utf-8")
    except UnicodeDecodeError:
        return None
    prefix, marker, rest = raw.partition("\n@@ ")
    if not marker:
        return None
    lines = prefix.split("\n")
    if len(lines) < 4:
        return None
    index = _INDEX.fullmatch(lines[-3])
    if not index or not row.sha:
        return None
    original = "/dev/null" if row.status == "added" else "a/" + row.filename
    updated = "/dev/null" if row.status == "removed" else "b/" + row.filename
    if lines[-2].rstrip("\t") != "--- " + original or lines[-1].rstrip("\t") != "+++ " + updated:
        return None
    if (not index[1].strip("0")) != (row.status == "added") or (not index[2].strip("0")) != (row.status == "removed"):
        return None
    if not row.sha.startswith(index[1] if row.status == "removed" else index[2]):
        return None
    patch = "@@ " + rest.removesuffix("\n")
    return patch if len(patch.encode()) <= limit and _complete(patch, row) else None


def matching_patches(body: bytes, rows: list[RemoteFile], *, limit: int, file_count: int) -> dict[str, str]:
    """One bounded response for all eligible files. Reject duplicate or ambiguous sections."""
    expected = {f"a/{r.filename} b/{r.filename}".encode(): r for r in rows}
    parts = re.split(rb"^diff --git ", body, maxsplit=file_count + 1, flags=re.MULTILINE)
    if parts[0] or len(parts) != file_count + 1:
        return {}
    result = {}
    seen = set()
    for part in parts[1:]:
        name = part.split(b"\n", 1)[0]
        if name in seen:
            return {}
        seen.add(name)
        row = expected.get(name)
        if row and (patch := _matching_patch(part, row, limit)):
            result[row.filename] = patch
    return result
