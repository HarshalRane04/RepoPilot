"""The API and each worker calculate the plan format once, when they start."""

import json
import re
from hashlib import sha256
from typing import Literal, Self, get_args

from pydantic import BaseModel, ConfigDict, Field, model_validator

from repopilot_contracts import ImplementationPlan

MAX_FILE_BYTES = 100_000


class SourceFile(BaseModel):
    model_config = ConfigDict(extra="forbid")
    path: str = Field(min_length=1, max_length=240)
    content: str = Field(max_length=MAX_FILE_BYTES)


ReviewCommand = Literal["pytest", "python -m pytest", "npm test", "npm run lint", "npm run typecheck", "ruff check .", "mypy ."]


def valid_review_commands(commands: list[str]) -> bool:
    if not 1 <= len(commands) <= 3 or any(cmd not in get_args(ReviewCommand) for cmd in commands):
        return False
    return len({"pytest" if cmd == "python -m pytest" else cmd for cmd in commands}) == len(commands)


class ProposedChange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = Field(min_length=4, max_length=180, pattern=r"\S")
    command: ReviewCommand
    additional_commands: list[ReviewCommand] = Field(default_factory=list, max_length=2)
    files: list[SourceFile] = Field(min_length=1, max_length=5)
    # The added paths must exactly match missing paths. Never infer a creation
    # from a typo, lost file, or an incomplete export of the base.
    added_paths: list[str] = Field(default_factory=list, max_length=5)
    head_sha: str | None = Field(default=None, pattern=r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")
    excluded_changes: int = Field(default=0, ge=0, strict=True)
    checkout: Literal["worktree", "staged"] | None = None
    untracked_paths: list[str] = Field(default_factory=list, max_length=5)
    omitted_untracked: int = Field(default=0, ge=0, strict=True)
    omitted_manifests: int = Field(default=0, ge=0, le=1600, strict=True)

    @model_validator(mode="after")
    def check_origin(self) -> Self:
        if not valid_review_commands([self.command, *self.additional_commands]):
            raise ValueError("Select up to three distinct checks. The pytest aliases run the same command.")
        if self.head_sha and self.checkout:
            raise ValueError("Choose either a committed range or a local checkout.")
        if (self.untracked_paths or self.omitted_untracked) and self.checkout != "worktree":
            raise ValueError("Untracked files can only be included in a working tree change.")
        if len(set(self.untracked_paths)) != len(self.untracked_paths) or not set(self.untracked_paths) <= set(self.added_paths):
            raise ValueError("Untracked files must be distinct additions.")
        return self

    def commands(self) -> list[str]:
        return [self.command, *self.additional_commands]

    def origin(self) -> dict:
        return self.model_dump(include=ORIGIN_FIELDS, exclude_defaults=True)


class ConnectedChange(ProposedChange):
    """The checkout submits only edits and SHA-256s of files it expects to replace."""

    base_sha: str = Field(pattern=r"^[0-9a-f]{40}$")
    before: dict[str, str] = Field(max_length=5)
    changed_tests: bool = Field(default=False, strict=True)

    @model_validator(mode="after")
    def check_source(self) -> Self:
        if not self.head_sha and not self.checkout:
            raise ValueError("Select a checkout or committed range for a connected review.")
        if any(not re.fullmatch("[0-9a-f]{64}", digest) for digest in self.before.values()):
            raise ValueError("Invalid base file digest.")
        if self.changed_tests:
            if self.command != "python -m pytest" or self.additional_commands or not self._tests():
                raise ValueError("Select a modified or added Python test for the focused pytest check.")
            if any(not f.path.endswith(".py") for f in self.files):
                raise ValueError("Use a project check for changes outside Python.")
        return self

    def _tests(self) -> list[str]:
        # Only literal repository paths, never user-supplied shell or pytest options.
        return sorted(f.path for f in self.files if re.fullmatch(
            r"(?:[a-zA-Z0-9_][a-zA-Z0-9_.-]*/)*(?:test_[a-zA-Z0-9_]+|[a-zA-Z0-9_]+_test)\.py", f.path,
        ))

    def commands(self) -> list[str]:
        if self.changed_tests:
            return ["python -m pytest " + " ".join(self._tests())]
        return super().commands()


ORIGIN_FIELDS = {"head_sha", "excluded_changes", "checkout", "untracked_paths", "omitted_untracked", "omitted_manifests"}
# Metadata outside the model contract, covered by the operator's approval.
APPROVAL_FIELDS = ("source", "proposal", "execution_blocker", "execution_model", "working_directory", "submitted_via", "coding_client", "agent_repair")
PLAN_FORMAT = sha256(json.dumps({
    "schema": ImplementationPlan.model_json_schema(),
    "proposed_change": ProposedChange.model_json_schema(),
    "connected_change": ConnectedChange.model_json_schema(),
    "approval": APPROVAL_FIELDS,
    "comparison": ["original", "tests", "before_edits"],
}, sort_keys=True).encode()).hexdigest()
MISMATCH = "The API and worker use different plan formats. Restart both from the same release."
