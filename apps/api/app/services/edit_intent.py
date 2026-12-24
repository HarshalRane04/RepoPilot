"""Resolve bounded local edits consistently during planning and execution."""

from __future__ import annotations

import json
import re
from pathlib import PurePosixPath
from typing import Any

from repopilot_contracts import ImplementationPlan


def document_section_note(
    *,
    instructions: str,
    implementation_plan: ImplementationPlan,
    snippets: list[dict[str, Any]],
) -> tuple[str, str, str] | None:
    approved_paths = {
        PurePosixPath(item).as_posix()
        for item in implementation_plan.files_to_modify + implementation_plan.tests_to_add
    }
    if len(approved_paths) != 1:
        return None
    approved_path = next(iter(approved_paths))
    if not approved_path.lower().endswith((".md", ".mdx")):
        return None

    normalized = " ".join(instructions.split())
    # Whitespace is already normalized. Search each clause once and keep
    # following instructions separate from the text inserted in the document.
    for clause in re.finditer(
        r"(?:^|[.,])(?P<lead>[^.,]*) section, ?add (?:a )?(?:concise )?note that ",
        normalized,
        flags=re.IGNORECASE,
    ):
        match = re.search(r"\bin the (.+)", clause["lead"], flags=re.IGNORECASE)
        if match:
            break
    else:
        return None
    section = match[1].strip()
    note = re.split(
        r"\. (?:do not|validate|only|run)\b", normalized[clause.end():], maxsplit=1, flags=re.IGNORECASE,
    )[0].strip().rstrip(".")
    if not section or not note:
        return None
    note += "."

    for snippet in snippets:
        path = str(snippet.get("path") or "")
        content = str(snippet.get("content") or "")
        if path != approved_path or note.casefold() in content.casefold():
            continue
        headings = [
            line
            for line in content.splitlines()
            if re.match(r"^#{1,6}\s+", line) and section.casefold() in line.casefold()
        ]
        if len(headings) != 1 or content.count(headings[0]) != 1:
            continue
        heading = headings[0]
        return path, heading, f"{heading}\n\n{note}"
    return None

REPLACEMENT = re.compile(
    r"""\breplace\s+(?P<q>[`'"])(?P<old>[^\n]+?)(?P=q)[ \t]+with[ \t]+"""
    r"""(?P<r>[`'"])(?P<new>[^\n]*?)(?P=r)"""
    r"""(?:[ \t]+in[ \t]+(?:[`'"](?P<quoted>[^`'"\n]+)[`'"]|(?P<path>[\w./-]+)))?""",
    re.IGNORECASE,
)


def explicit_replacement(*, instructions: str, snippets: list[dict[str, Any]]) -> tuple[str, str, str] | None:
    """Return one unambiguous replacement. Whitespace inside code is significant."""
    matches = list(REPLACEMENT.finditer(instructions))
    if len(matches) > 1:
        return None
    candidates = []
    if matches:
        match = matches[0]
        target = match["quoted"] or (match["path"] or "").rstrip(".")
        old, new = match["old"], match["new"]
        if old == new:
            return None
        for file in snippets:
            path = str(file.get("path") or "")
            if target and PurePosixPath(target).as_posix() != path:
                continue
            occurrences = str(file.get("content") or "").count(old)
            if occurrences > 1:
                return None
            if occurrences:
                candidates.append((path, old, new))
    else:
        # Retain the small literal-return shortcut for an unambiguous single return.
        value = re.search(r"""\breturns?\s+exactly\s+[`'"]?([A-Za-z0-9][^`'"\n.]*?)[`'"]?(?:\.|$)""",
                          instructions, re.IGNORECASE | re.MULTILINE)
        if not value:
            return None
        for file in snippets:
            path = str(file.get("path") or "")
            if not path.endswith((".py", ".js", ".jsx", ".ts", ".tsx")):
                continue
            content = str(file.get("content") or "")
            for line in re.finditer(r"""(?m)^([ \t]*)return\s+(["'])[^\n]*?\2[ \t]*$""", content):
                new = f"{line[1]}return {json.dumps(value[1].strip(), ensure_ascii=False)}"
                candidates.append((path, line[0], new))
    return candidates[0] if len(candidates) == 1 else None
