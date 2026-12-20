from __future__ import annotations

import json
import shlex
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from app.services.policy import PolicyEngine
from app.services.source_types import PROJECT_FILES, PYTHON_ROOTS


@dataclass(frozen=True)
class ProjectProfile:
    language: str
    frameworks: list[str] = field(default_factory=list)
    validation_commands: list[str] = field(default_factory=list)


class ProjectDetector:
    def detect(self, workspace_path: str | Path) -> ProjectProfile:
        workspace = Path(workspace_path).expanduser().resolve()
        frameworks: list[str] = []
        commands: list[str] = []

        package_json = workspace / "package.json"
        if package_json.is_file():
            scripts = self._package_scripts(package_json)
            language = "typescript" if (workspace / "tsconfig.json").is_file() else "javascript"
            if "next" in self._package_text(package_json):
                frameworks.append("Next.js")
            for script, command in (
                ("test", "npm test"),
                ("lint", "npm run lint"),
                ("typecheck", "npm run typecheck"),
            ):
                if script in scripts:
                    commands.append(command)
            return ProjectProfile(language=language, frameworks=frameworks, validation_commands=commands or ["npm test"])

        if (workspace / "go.mod").is_file():
            return ProjectProfile(language="go", frameworks=["Go"], validation_commands=["go test ./..."])

        python_files = list(workspace.glob("*.py")) + list(workspace.glob("src/**/*.py")) + list(workspace.glob("app/**/*.py"))
        if python_files or any((workspace / name).is_file() for name in PYTHON_ROOTS):
            if any((workspace / name).is_file() for name in ("pytest.ini", "pytest.toml")) or (workspace / "tests").is_dir():
                frameworks.append("pytest")
            commands.append("python -m pytest")
            if self._has_ruff_config(workspace):
                commands.append("ruff check .")
            if self._has_mypy_config(workspace):
                commands.append("mypy .")
            return ProjectProfile(language="python", frameworks=frameworks, validation_commands=commands)

        return ProjectProfile(language="unknown", frameworks=[], validation_commands=["pytest"])

    def _package_scripts(self, package_json: Path) -> set[str]:
        try:
            payload = json.loads(package_json.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            return set()
        scripts = payload.get("scripts")
        if not isinstance(scripts, dict):
            return set()
        return {str(script) for script in scripts}

    def _package_text(self, package_json: Path) -> str:
        return package_json.read_text(encoding="utf-8", errors="ignore").lower()

    def _has_ruff_config(self, workspace: Path) -> bool:
        pyproject = workspace / "pyproject.toml"
        return pyproject.is_file() and "ruff" in pyproject.read_text(encoding="utf-8", errors="ignore").lower()

    def _has_mypy_config(self, workspace: Path) -> bool:
        pyproject = workspace / "pyproject.toml"
        return (
            (workspace / "mypy.ini").is_file()
            or ((workspace / "setup.cfg").is_file() and "[mypy]" in (workspace / "setup.cfg").read_text(encoding="utf-8", errors="ignore"))
            or (pyproject.is_file() and "mypy" in pyproject.read_text(encoding="utf-8", errors="ignore").lower())
        )


class ValidationPlanner:
    def __init__(self, *, policy_engine: PolicyEngine | None = None) -> None:
        self.policy_engine = policy_engine or PolicyEngine()

    def commands_for(self, *, workspace_path: str | Path, plan_commands: list[str]) -> list[str]:
        detector_commands = ProjectDetector().detect(workspace_path).validation_commands
        commands = [*plan_commands, *detector_commands]
        deduped: list[str] = []
        for command in commands:
            normalized = normalize_command(command)
            if not normalized or normalized in deduped:
                continue
            if self.policy_engine.is_command_allowed(normalized):
                deduped.append(normalized)
        return deduped or ["python -m pytest"]


def project_directory(paths: Iterable[str], has_file: Callable[[str], bool]) -> str:
    """Identify the nearest project for each write, independently of retrieval order."""
    roots = set()
    for path in paths:
        relative = PurePosixPath(path)
        if relative.is_absolute() or ".." in relative.parts or "\\" in path:
            raise ValueError("Select source files inside the repository.")
        for parent in relative.parents:
            if any(has_file(str(parent / name)) for name in PROJECT_FILES):
                roots.add(str(parent))
                break
        else:
            roots.add(".")
    if len(roots) > 1:
        raise ValueError("Edits span multiple projects. Review one project at a time so the check covers its files.")
    return next(iter(roots), ".")


def command_for_working_directory(command: str, *, working_directory: str) -> str:
    """Use the same project-relative arguments for validation and comparison."""
    if working_directory in {"", "."}:
        return command
    prefix = f"{working_directory.rstrip('/')}/"
    return shlex.join([argument.removeprefix(prefix) for argument in shlex.split(command)])


def authorized_invocations(commands: Iterable[str], directory: str) -> set[str]:
    """Match saved results against the exact commands the worker runs."""
    return {command_for_working_directory(normalize_command(command), working_directory=directory) for command in commands}


def normalize_command(command: str) -> str:
    normalized = " ".join(command.split())
    if normalized == "pytest" or normalized.startswith("pytest "):
        return f"python -m {normalized}"
    if normalized == "python3 -m pytest" or normalized.startswith("python3 -m pytest "):
        return f"python{normalized.removeprefix('python3')}"
    return normalized
