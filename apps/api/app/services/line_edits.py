"""Replace explicit line ranges in one immutable revision, preserving other bytes."""

from __future__ import annotations

from collections.abc import Iterable
from itertools import groupby

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.services.plan_contract import MAX_FILE_BYTES, SourceFile


class LineEdit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    path: str = Field(min_length=1, max_length=240)
    start_line: int = Field(ge=1, le=1_000_000, strict=True, description="First numbered line to replace, starting at 1.")
    end_line: int = Field(ge=1, le=1_000_000, strict=True, description="Last line to replace, inclusive.")
    replacement: str = Field(max_length=MAX_FILE_BYTES, description="Replacement lines without line numbers. Empty deletes the range.")

    @model_validator(mode="after")
    def ordered(self) -> LineEdit:
        if self.start_line > self.end_line:
            raise ValueError("Specify the first line before the last one.")
        return self


def descending(edits: Iterable[LineEdit]) -> list[LineEdit]:
    ordered = sorted(edits, key=lambda item: (item.path, -item.start_line))
    for later, earlier in zip(ordered, ordered[1:], strict=False):
        if later.path == earlier.path and earlier.end_line >= later.start_line:
            raise ValueError("Select non-overlapping line ranges in the original file.")
    return ordered


def replace_lines(text: str, edit: LineEdit, *, expected: str | None = None) -> str:
    """Apply edits from bottom to top so remaining coordinates never move."""
    rows = text.splitlines(keepends=True)
    start, end = edit.start_line - 1, edit.end_line
    if end > len(rows):
        raise ValueError("Read the current file and select existing line numbers.")
    old = "".join(rows[start:end])
    if expected is not None and "\n".join(old.splitlines()) != expected:
        raise ValueError("The selected lines changed. Read the current source before retrying.")
    new = edit.replacement.replace("\r\n", "\n")
    if new:
        ending = "\r\n" if "\r\n" in old or ("\n" not in old and "\r\n" in text) else "\n"
        new = new.removesuffix("\n").replace("\n", ending)
        if old.endswith("\n"):
            new += ending
    if new == old:
        raise ValueError("Select a replacement that changes the original lines.")
    return "".join([*rows[:start], new, *rows[end:]])


def edited_files(files: dict[str, str], edits: list[LineEdit]) -> list[SourceFile]:
    result = []
    for path, group in groupby(descending(edits), key=lambda item: item.path):
        if path not in files:
            raise ValueError("Line changes require an existing file in the approved snapshot.")
        content = files[path]
        for edit in group:
            content = replace_lines(content, edit)
            if len(content.encode()) > MAX_FILE_BYTES:
                raise ValueError("Keep the updated file under 100 KB.")
        result.append(SourceFile(path=path, content=content))
    return result
