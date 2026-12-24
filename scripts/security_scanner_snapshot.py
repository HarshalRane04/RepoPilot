from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import tomllib
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Mapping, Sequence


DEFAULT_JSON_OUT = Path("Docs/release-artifacts/security-scanner-snapshot.json")
DEFAULT_MD_OUT = Path("Docs/release-artifacts/security-scanner-snapshot.md")
DEFAULT_CODEQL_EVIDENCE_PATH = Path("Docs/release-artifacts/codeql-run-evidence.json")
SECURITY_ENV_KEYS = ("SEMGREP_ENABLED", "DEPENDENCY_AUDIT_ENABLED", "CODEQL_ENABLED")
DEPENDENCY_MANIFEST_PATTERNS = ("package-lock.json", "requirements.txt", "pyproject.toml")
PYTHON_DEPENDENCY_MANIFEST_SUFFIXES = ("requirements.txt", "pyproject.toml")
REQUIREMENT_NAME_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*")
PYTHON_AUDIT_VERSION = "3.12"
PYTHON_AUDIT_PLATFORM = "x86_64-unknown-linux-gnu"
SOURCE_BOUNDARY_ROOTS = ("apps", "packages", "services", "integrations", "scripts", "tests", ".github/workflows")
SOURCE_BOUNDARY_FILES = (
    ".env.example",
    "Makefile",
    "requirements.txt",
    "pyproject.toml",
    "package.json",
    "package-lock.json",
    "docker-compose.yml",
    "docker-compose.ghcr.yml",
    "docker-compose.dev.yml",
    ".dockerignore",
)


Runner = Callable[[Sequence[str]], subprocess.CompletedProcess[str]]


@dataclass
class ToolVersion:
    name: str
    command: list[str]
    available: bool
    version: str | None = None
    detail: str | None = None

    def as_dict(self) -> dict[str, object]:
        return {
            "name": self.name,
            "command": self.command,
            "available": self.available,
            "version": self.version,
            "detail": self.detail,
        }


@dataclass
class ScannerStatus:
    name: str
    env_key: str | None
    enabled: bool
    status: str
    detail: str
    required_for_release: bool
    tools: list[str] = field(default_factory=list)
    next_step: str | None = None

    def as_dict(self) -> dict[str, object]:
        return {
            "name": self.name,
            "env_key": self.env_key,
            "enabled": self.enabled,
            "status": self.status,
            "detail": self.detail,
            "required_for_release": self.required_for_release,
            "tools": self.tools,
            "next_step": self.next_step,
        }


@dataclass
class ScanExecution:
    name: str
    command: list[str]
    status: str
    exit_code: int | None
    detail: str

    def as_dict(self) -> dict[str, object]:
        return {
            "name": self.name,
            "command": self.command,
            "status": self.status,
            "exit_code": self.exit_code,
            "detail": self.detail,
        }


@dataclass
class PythonAuditInput:
    requirements: list[str]
    errors: list[str]


@dataclass
class SecurityScannerSnapshot:
    generated_at: str
    root: str
    source_fingerprint: str
    source_revision: str | None
    release_scanner_proof_ready: bool
    environment: dict[str, bool]
    dependency_manifests: list[str]
    codeql_workflow_present: bool
    codeql_run_evidence_present: bool
    codeql_evidence_revision: str | None
    tool_versions: list[ToolVersion]
    scanners: list[ScannerStatus]
    scan_executions: list[ScanExecution]
    warnings: list[str]
    blockers: list[str]

    def as_dict(self) -> dict[str, object]:
        return {
            "generated_at": self.generated_at,
            "root": self.root,
            "source_fingerprint": self.source_fingerprint,
            "source_revision": self.source_revision,
            "release_scanner_proof_ready": self.release_scanner_proof_ready,
            "environment": self.environment,
            "dependency_manifests": self.dependency_manifests,
            "codeql_workflow_present": self.codeql_workflow_present,
            "codeql_run_evidence_present": self.codeql_run_evidence_present,
            "codeql_evidence_revision": self.codeql_evidence_revision,
            "tool_versions": [tool.as_dict() for tool in self.tool_versions],
            "scanners": [scanner.as_dict() for scanner in self.scanners],
            "scan_executions": [execution.as_dict() for execution in self.scan_executions],
            "warnings": self.warnings,
            "blockers": self.blockers,
        }


def parse_bool(value: str | None) -> bool:
    return str(value or "").strip().lower() in {"1", "true", "yes", "on"}


def default_runner(command: Sequence[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(command, capture_output=True, check=False, text=True, timeout=180)


def _source_files(root: Path):
    # Never traverse local workspaces, secret stores, nested clones or installed
    # dependencies when constructing the input for external package audits.
    skip = {".git", ".local", ".venv", ".next", "node_modules", "__pycache__", ".pytest_cache", "release-artifacts"}
    for name in SOURCE_BOUNDARY_FILES:
        path = root / name
        if path.is_file():
            yield path
    for name in SOURCE_BOUNDARY_ROOTS:
        for folder, dirs, files in os.walk(root / name):
            dirs[:] = [directory for directory in dirs if directory not in skip]
            for file in files:
                yield Path(folder) / file


def source_fingerprint(root: Path) -> str:
    digest = hashlib.sha256()
    for path in sorted(set(_source_files(root))):
        relative = path.relative_to(root)
        if path.is_symlink():
            raise ValueError(f"Release source must be regular files. Check {relative.as_posix()}.")
        digest.update(relative.as_posix().encode("utf-8"))
        digest.update(b"\0")
        digest.update(path.read_bytes())
        digest.update(b"\0")
    return digest.hexdigest()


def run_scan(name: str, command: list[str], *, runner: Runner) -> ScanExecution:
    try:
        result = runner(command)
    except (OSError, subprocess.SubprocessError) as exc:
        return ScanExecution(name=name, command=command, status="blocked", exit_code=None, detail=exc.__class__.__name__)
    line_count = len((result.stdout or "").splitlines()) + len((result.stderr or "").splitlines())
    return ScanExecution(
        name=name,
        command=command,
        status="passed" if result.returncode == 0 else "failed",
        exit_code=result.returncode,
        detail=f"Command exited {result.returncode} and produced {line_count} output lines.",
    )


def collect_tool_version(name: str, command: list[str], *, runner: Runner = default_runner) -> ToolVersion:
    if shutil.which(command[0]) is None:
        return ToolVersion(name=name, command=command, available=False, detail=f"{command[0]} executable was not found.")
    try:
        result = runner(command)
    except (OSError, subprocess.SubprocessError) as exc:
        return ToolVersion(name=name, command=command, available=True, detail=str(exc))
    output = (result.stdout or result.stderr or "").strip()
    first_line = output.splitlines()[0] if output else None
    if result.returncode != 0:
        return ToolVersion(name=name, command=command, available=True, version=first_line, detail=f"Version command exited {result.returncode}.")
    return ToolVersion(name=name, command=command, available=True, version=first_line)


def find_dependency_manifests(root: Path) -> list[str]:
    manifests = {
        path.relative_to(root).as_posix()
        for path in _source_files(root)
        if path.name in DEPENDENCY_MANIFEST_PATTERNS and not path.is_symlink()
    }
    return sorted(manifests)


def normalize_distribution_name(value: str) -> str:
    return re.sub(r"[-_.]+", "-", value).lower()


def _read_pyproject(path: Path, *, root: Path, errors: list[str]) -> dict[str, object] | None:
    try:
        payload = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as exc:
        relative = path.relative_to(root).as_posix()
        errors.append(f"Could not parse {relative}: {exc.__class__.__name__}.")
        return None
    if not isinstance(payload, dict):
        relative = path.relative_to(root).as_posix()
        errors.append(f"Could not parse {relative}: the TOML root is not a table.")
        return None
    return payload


def _dependency_values(payload: Mapping[str, object], *, manifest: str, errors: list[str]) -> list[str]:
    values: list[str] = []
    project = payload.get("project")
    if isinstance(project, dict):
        dependencies = project.get("dependencies", [])
        if isinstance(dependencies, list):
            values.extend(value for value in dependencies if isinstance(value, str))
            if any(not isinstance(value, str) for value in dependencies):
                errors.append(f"Could not audit {manifest}: project.dependencies contains a non-string value.")
        elif dependencies is not None:
            errors.append(f"Could not audit {manifest}: project.dependencies is not a list.")

        optional_dependencies = project.get("optional-dependencies", {})
        if isinstance(optional_dependencies, dict):
            for group, dependencies in optional_dependencies.items():
                if not isinstance(dependencies, list):
                    errors.append(
                        f"Could not audit {manifest}: project.optional-dependencies.{group} is not a list."
                    )
                    continue
                values.extend(value for value in dependencies if isinstance(value, str))
                if any(not isinstance(value, str) for value in dependencies):
                    errors.append(
                        f"Could not audit {manifest}: project.optional-dependencies.{group} contains a non-string value."
                    )
        elif optional_dependencies is not None:
            errors.append(f"Could not audit {manifest}: project.optional-dependencies is not a table.")

    build_system = payload.get("build-system")
    if isinstance(build_system, dict):
        build_requirements = build_system.get("requires", [])
        if isinstance(build_requirements, list):
            values.extend(value for value in build_requirements if isinstance(value, str))
            if any(not isinstance(value, str) for value in build_requirements):
                errors.append(f"Could not audit {manifest}: build-system.requires contains a non-string value.")
        elif build_requirements is not None:
            errors.append(f"Could not audit {manifest}: build-system.requires is not a list.")
    return values


def _requirement_name(value: str) -> str | None:
    match = REQUIREMENT_NAME_PATTERN.match(value.strip())
    return normalize_distribution_name(match.group(0)) if match else None


def _registry_requirement(
    value: str,
    *,
    source: str,
    local_project_names: set[str],
    errors: list[str],
) -> str | None:
    requirement = value.strip()
    if not requirement or requirement.startswith("#"):
        return None
    requirement = re.split(r"\s+#", requirement, maxsplit=1)[0].strip()
    if not requirement or requirement.startswith("-"):
        return None

    name = _requirement_name(requirement)
    if name in local_project_names:
        return None
    if name is None or requirement.startswith((".", "/", "~")):
        errors.append(f"Could not audit unsupported Python dependency in {source}.")
        return None
    if " @ " in requirement or "://" in requirement or requirement.lower().startswith(("file:", "git+")):
        errors.append(f"Could not audit direct-reference Python dependency {name!r} in {source}.")
        return None
    return requirement


def collect_python_audit_input(root: Path, dependency_manifests: Sequence[str]) -> PythonAuditInput:
    root = root.resolve()
    errors: list[str] = []
    parsed_pyprojects: dict[str, dict[str, object]] = {}
    local_project_names: set[str] = set()

    for manifest in dependency_manifests:
        if not manifest.endswith("pyproject.toml"):
            continue
        payload = _read_pyproject(root / manifest, root=root, errors=errors)
        if payload is None:
            continue
        parsed_pyprojects[manifest] = payload
        project = payload.get("project")
        if isinstance(project, dict) and isinstance(project.get("name"), str):
            local_project_names.add(normalize_distribution_name(project["name"]))

    requirements: set[str] = set()
    for manifest, payload in parsed_pyprojects.items():
        for value in _dependency_values(payload, manifest=manifest, errors=errors):
            requirement = _registry_requirement(
                value,
                source=manifest,
                local_project_names=local_project_names,
                errors=errors,
            )
            if requirement:
                requirements.add(requirement)

    visited_requirement_files: set[Path] = set()
    requirement_files = [root / manifest for manifest in dependency_manifests if manifest.endswith("requirements.txt")]
    while requirement_files:
        path = requirement_files.pop()
        try:
            resolved_path = path.resolve()
            resolved_path.relative_to(root)
        except (OSError, ValueError):
            errors.append("Could not audit a requirements include outside the repository root.")
            continue
        if resolved_path in visited_requirement_files:
            continue
        visited_requirement_files.add(resolved_path)
        try:
            lines = resolved_path.read_text(encoding="utf-8").splitlines()
        except OSError as exc:
            relative = resolved_path.relative_to(root).as_posix()
            errors.append(f"Could not read {relative}: {exc.__class__.__name__}.")
            continue
        relative = resolved_path.relative_to(root).as_posix()
        for line_number, raw_line in enumerate(lines, start=1):
            line = raw_line.strip()
            include_match = re.match(r"^(?:-r|--requirement(?:=|\s+))\s*(.+)$", line)
            if include_match:
                include_value = include_match.group(1).strip()
                requirement_files.append(resolved_path.parent / include_value)
                continue
            requirement = _registry_requirement(
                line,
                source=f"{relative}:{line_number}",
                local_project_names=local_project_names,
                errors=errors,
            )
            if requirement:
                requirements.add(requirement)

    return PythonAuditInput(requirements=sorted(requirements), errors=sorted(set(errors)))


def has_tool(tools: Mapping[str, ToolVersion], name: str) -> bool:
    return bool(tools[name].available)


def codeql_run_evidence_path(root: Path, env: Mapping[str, str]) -> Path:
    configured = (env.get("CODEQL_RUN_EVIDENCE_PATH") or "").strip()
    path = Path(configured) if configured else DEFAULT_CODEQL_EVIDENCE_PATH
    if not path.is_absolute():
        path = root / path
    return path


def current_source_revision(root: Path, env: Mapping[str, str]) -> str | None:
    configured = str(env.get("GITHUB_SHA") or "").strip()
    if configured:
        return configured
    if shutil.which("git") is None:
        return None
    try:
        revision = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "HEAD"],
            capture_output=True,
            check=False,
            text=True,
            timeout=10,
        )
        status = subprocess.run(
            [
                "git",
                "-C",
                str(root),
                "status",
                "--porcelain",
                "--untracked-files=all",
                "--",
                *SOURCE_BOUNDARY_ROOTS,
                *SOURCE_BOUNDARY_FILES,
            ],
            capture_output=True,
            check=False,
            text=True,
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if revision.returncode != 0 or status.returncode != 0 or status.stdout.strip():
        return None
    return revision.stdout.strip() or None


def codeql_run_evidence_status(
    root: Path,
    env: Mapping[str, str],
    *,
    source_revision: str | None,
) -> tuple[bool, str | None]:
    path = codeql_run_evidence_path(root, env)
    if not path.exists():
        return False, None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False, None
    if not isinstance(payload, dict):
        return False, None
    workflow = str(payload.get("workflowName") or payload.get("workflow") or "").lower()
    status = str(payload.get("status") or "").lower()
    conclusion = str(payload.get("conclusion") or "").lower()
    evidence_revision = str(payload.get("head_sha") or payload.get("source_sha") or "").strip() or None
    has_successful_workflow = "codeql" in workflow and status == "completed" and conclusion == "success"
    alerts_verified = payload.get("codeql_alert_fetch_verified") is True or payload.get("sarif_ingestion_verified") is True
    revision_matches = bool(source_revision and evidence_revision == source_revision)
    return (has_successful_workflow or alerts_verified) and revision_matches, evidence_revision


def collect_snapshot(
    *,
    root: Path,
    env: Mapping[str, str] | None = None,
    runner: Runner = default_runner,
) -> SecurityScannerSnapshot:
    root = root.resolve()
    env = os.environ if env is None else env
    env_flags = {key: parse_bool(env.get(key)) for key in SECURITY_ENV_KEYS}
    dependency_manifests = find_dependency_manifests(root)
    npm_roots = [Path(name).parent for name in dependency_manifests if Path(name).name == "package-lock.json"]
    codeql_workflow_present = any((root / ".github/workflows").glob("*codeql*.yml")) or any(
        (root / ".github/workflows").glob("*codeql*.yaml")
    )
    source_revision = current_source_revision(root, env)
    codeql_run_evidence_present, codeql_evidence_revision = codeql_run_evidence_status(
        root,
        env,
        source_revision=source_revision,
    )

    versions = [
        collect_tool_version("semgrep", ["semgrep", "--version"], runner=runner),
        collect_tool_version("npm", ["npm", "--version"], runner=runner),
        collect_tool_version("uv", ["uv", "--version"], runner=runner),
        collect_tool_version("pip-audit", ["pip-audit", "--version"], runner=runner),
        collect_tool_version("codeql", ["codeql", "--version"], runner=runner),
    ]
    tools = {tool.name: tool for tool in versions}
    scan_executions: list[ScanExecution] = []
    scanners: list[ScannerStatus] = [
        ScannerStatus(
            name="built_in_prompt_and_secret_guards",
            env_key=None,
            enabled=True,
            status="ready",
            detail="Deterministic prompt-injection and secret-pattern guards are implemented in the local control plane.",
            required_for_release=True,
            tools=[],
        ),
        ScannerStatus(
            name="release_hygiene_secret_scan",
            env_key=None,
            enabled=True,
            status="ready",
            detail="Source-boundary hygiene scanning is available through make release-hygiene.",
            required_for_release=True,
            tools=[],
        ),
    ]
    blockers: list[str] = []
    warnings: list[str] = []

    if env_flags["SEMGREP_ENABLED"]:
        if has_tool(tools, "semgrep"):
            semgrep_execution = run_scan(
                "semgrep",
                [
                    "semgrep",
                    "scan",
                    "--config",
                    "p/default",
                    "--error",
                    "--metrics=off",
                    "--exclude",
                    "packages/evals/fixtures",
                    "--exclude",
                    ".next",
                    "--exclude",
                    "node_modules",
                    str(root / "apps/api/app"),
                    str(root / "apps/web/app"),
                    str(root / "apps/web/lib"),
                    str(root / "integrations/mcp"),
                    str(root / "packages"),
                    str(root / "services"),
                    str(root / "scripts"),
                ],
                runner=runner,
            )
            scan_executions.append(semgrep_execution)
            semgrep_passed = semgrep_execution.status == "passed"
            detail = (
                "Semgrep completed with no blocking findings."
                if semgrep_passed
                else f"Semgrep scan did not pass: {semgrep_execution.detail}"
            )
            if not semgrep_passed:
                blockers.append(detail)
            scanners.append(
                ScannerStatus(
                    name="semgrep",
                    env_key="SEMGREP_ENABLED",
                    enabled=True,
                    status="ready" if semgrep_passed else "blocked",
                    detail=detail,
                    required_for_release=True,
                    tools=["semgrep"],
                    next_step=None if semgrep_passed else "Resolve or explicitly justify every blocking Semgrep finding, then rerun the scan.",
                )
            )
        else:
            detail = "SEMGREP_ENABLED is true, but semgrep is not installed in this runtime."
            blockers.append(detail)
            scanners.append(
                ScannerStatus(
                    name="semgrep",
                    env_key="SEMGREP_ENABLED",
                    enabled=True,
                    status="blocked",
                    detail=detail,
                    required_for_release=True,
                    tools=["semgrep"],
                    next_step="Install Semgrep in the API/worker runtime or disable the gate until the tool image includes it.",
                )
            )
    else:
        detail = "SEMGREP_ENABLED is false; Semgrep evidence remains local-placeholder only."
        warnings.append(detail)
        scanners.append(
            ScannerStatus(
                name="semgrep",
                env_key="SEMGREP_ENABLED",
                enabled=False,
                status="disabled",
                detail=detail,
                required_for_release=True,
                tools=["semgrep"],
                next_step="Install Semgrep and set SEMGREP_ENABLED=true for release scanner proof.",
            )
        )

    if env_flags["DEPENDENCY_AUDIT_ENABLED"]:
        python_manifests = [
            path for path in dependency_manifests if path.endswith(PYTHON_DEPENDENCY_MANIFEST_SUFFIXES)
        ]
        python_audit_input = collect_python_audit_input(root, python_manifests)
        missing_tools: list[str] = []
        if any(path.endswith("package-lock.json") for path in dependency_manifests) and not has_tool(tools, "npm"):
            missing_tools.append("npm")
        if python_audit_input.requirements:
            for tool_name in ("uv", "pip-audit"):
                if not has_tool(tools, tool_name):
                    missing_tools.append(tool_name)
        if python_audit_input.errors:
            detail = "Could not build a complete Python dependency audit input: " + " ".join(
                python_audit_input.errors
            )
            blockers.append(detail)
            status = "blocked"
            next_step = "Correct the unreadable or unsupported Python dependency declarations, then rerun the audit."
        elif missing_tools:
            detail = f"DEPENDENCY_AUDIT_ENABLED is true, but required tool(s) are unavailable: {', '.join(missing_tools)}."
            blockers.append(detail)
            status = "blocked"
            next_step = "Install the missing dependency audit tools in the API/worker runtime."
        elif dependency_manifests:
            audit_executions: list[ScanExecution] = []
            if python_audit_input.requirements:
                with tempfile.TemporaryDirectory(prefix="repopilot-pip-audit-") as temporary_directory:
                    audit_requirements = Path(temporary_directory) / "requirements.in"
                    resolved_requirements = Path(temporary_directory) / "requirements.txt"
                    audit_requirements.write_text(
                        "\n".join(python_audit_input.requirements) + "\n",
                        encoding="utf-8",
                    )
                    resolution_execution = run_scan(
                        "python-dependency-resolve",
                        [
                            "uv",
                            "pip",
                            "compile",
                            str(audit_requirements),
                            "--output-file",
                            str(resolved_requirements),
                            "--python-version",
                            PYTHON_AUDIT_VERSION,
                            "--python-platform",
                            PYTHON_AUDIT_PLATFORM,
                            "--no-annotate",
                            "--no-header",
                            "--quiet",
                        ],
                        runner=runner,
                    )
                    if resolution_execution.status == "passed" and not resolved_requirements.is_file():
                        resolution_execution.status = "failed"
                        resolution_execution.detail = "Resolver exited successfully without producing the pinned audit input."
                    audit_executions.append(resolution_execution)
                    if resolution_execution.status == "passed":
                        audit_executions.append(
                            run_scan(
                                "pip-audit",
                                [
                                    "pip-audit",
                                    "--requirement",
                                    str(resolved_requirements),
                                    "--progress-spinner",
                                    "off",
                                    "--no-deps",
                                    "--disable-pip",
                                ],
                                runner=runner,
                            )
                        )
            for project in npm_roots:
                audit_executions.append(
                    run_scan(
                        "npm-audit" if project == Path("apps/web") else "npm-audit:" + project.as_posix(),
                        [
                            "npm",
                            "--prefix",
                            str(root / project),
                            "audit",
                            "--package-lock-only",
                            "--omit=dev",
                            "--audit-level=high",
                        ],
                        runner=runner,
                    )
                )
            scan_executions.extend(audit_executions)
            failed_audits = [execution for execution in audit_executions if execution.status != "passed"]
            if failed_audits:
                detail = "Dependency audit command(s) did not pass: " + ", ".join(
                    f"{execution.name} ({execution.detail})" for execution in failed_audits
                )
                blockers.append(detail)
                status = "blocked"
                next_step = "Resolve reported dependency vulnerabilities or audit runtime failures, then rerun both dependency audits."
            else:
                audited_inputs: list[str] = []
                if python_audit_input.requirements:
                    audited_inputs.append(
                        f"{len(python_audit_input.requirements)} Python registry requirements resolved for "
                        f"CPython {PYTHON_AUDIT_VERSION} on Linux"
                    )
                elif python_manifests:
                    audited_inputs.append("no external Python registry requirements")
                if npm_roots:
                    audited_inputs.append(f"{len(npm_roots)} npm production lockfile(s)")
                detail = (
                    f"Dependency audits passed for {', '.join(audited_inputs)} across "
                    f"{len(dependency_manifests)} discovered manifests."
                )
                status = "ready"
                next_step = None
        else:
            detail = "Dependency audit is enabled, but no dependency manifests were found in the source boundary."
            warnings.append(detail)
            status = "warning"
            next_step = "Confirm whether this source boundary intentionally has no dependency manifests."
        scanners.append(
            ScannerStatus(
                name="dependency_audit",
                env_key="DEPENDENCY_AUDIT_ENABLED",
                enabled=True,
                status=status,
                detail=detail,
                required_for_release=True,
                tools=["npm", "uv", "pip-audit"],
                next_step=next_step,
            )
        )
    else:
        detail = "DEPENDENCY_AUDIT_ENABLED is false; npm/pip audit evidence is not production-proven."
        warnings.append(detail)
        scanners.append(
            ScannerStatus(
                name="dependency_audit",
                env_key="DEPENDENCY_AUDIT_ENABLED",
                enabled=False,
                status="disabled",
                detail=detail,
                required_for_release=True,
                tools=["npm", "uv", "pip-audit"],
                next_step="Install audit tools and set DEPENDENCY_AUDIT_ENABLED=true for release scanner proof.",
            )
        )

    if env_flags["CODEQL_ENABLED"]:
        if codeql_workflow_present:
            if codeql_run_evidence_present:
                detail = "CODEQL_ENABLED is true, a CodeQL workflow file is present, and successful GitHub CodeQL evidence matches the clean source revision."
                status = "ready"
                next_step = None
            else:
                detail = "CODEQL_ENABLED is true and a CodeQL workflow file is present; successful GitHub CodeQL evidence for the clean current source revision is still required."
                warnings.append(detail)
                status = "workflow_ready"
                next_step = (
                    "Commit the source boundary, run CodeQL on that exact revision, and capture "
                    "Docs/release-artifacts/codeql-run-evidence.json with its head SHA."
                )
        else:
            detail = "CODEQL_ENABLED is true, but no CodeQL workflow file is present under .github/workflows."
            blockers.append(detail)
            status = "blocked"
            next_step = "Add the recommended CodeQL workflow and capture credentialed alert-fetch evidence."
        scanners.append(
            ScannerStatus(
                name="codeql",
                env_key="CODEQL_ENABLED",
                enabled=True,
                status=status,
                detail=detail,
                required_for_release=True,
                tools=["codeql"],
                next_step=next_step,
            )
        )
    else:
        if codeql_workflow_present:
            detail = "CODEQL_ENABLED is false; CodeQL workflow is present, but SARIF/alert evidence remains credential-blocked."
            next_step = "Set CODEQL_ENABLED=true after GitHub credentials and code-scanning/Advanced Security access are verified."
        else:
            detail = "CODEQL_ENABLED is false; CodeQL SARIF/alert evidence remains credential-blocked."
            next_step = "Add/enable CodeQL workflow proof and set CODEQL_ENABLED=true after GitHub credentials and code-scanning/Advanced Security access are verified."
        warnings.append(detail)
        scanners.append(
            ScannerStatus(
                name="codeql",
                env_key="CODEQL_ENABLED",
                enabled=False,
                status="disabled",
                detail=detail,
                required_for_release=True,
                tools=["codeql"],
                next_step=next_step,
            )
        )

    release_scanner_proof_ready = (
        not blockers
        and not warnings
        and all(scanner.status == "ready" for scanner in scanners if scanner.required_for_release)
    )
    return SecurityScannerSnapshot(
        generated_at=datetime.now(timezone.utc).isoformat(),
        root=str(root),
        source_fingerprint=source_fingerprint(root),
        source_revision=source_revision,
        release_scanner_proof_ready=release_scanner_proof_ready,
        environment=env_flags,
        dependency_manifests=dependency_manifests,
        codeql_workflow_present=codeql_workflow_present,
        codeql_run_evidence_present=codeql_run_evidence_present,
        codeql_evidence_revision=codeql_evidence_revision,
        tool_versions=versions,
        scanners=scanners,
        scan_executions=scan_executions,
        warnings=warnings,
        blockers=blockers,
    )


def render_markdown(snapshot: SecurityScannerSnapshot) -> str:
    lines = [
        "# RepoPilot Security Scanner Snapshot",
        "",
        f"- Generated at: `{snapshot.generated_at}`",
        f"- Root: `{snapshot.root}`",
        f"- Source fingerprint: `{snapshot.source_fingerprint}`",
        f"- Clean source revision: `{snapshot.source_revision or 'Unavailable'}`",
        f"- Release scanner proof ready: `{snapshot.release_scanner_proof_ready}`",
        f"- CodeQL workflow present: `{snapshot.codeql_workflow_present}`",
        f"- CodeQL run evidence present: `{snapshot.codeql_run_evidence_present}`",
        f"- CodeQL evidence revision: `{snapshot.codeql_evidence_revision or 'Unavailable'}`",
        f"- Dependency manifests found: `{len(snapshot.dependency_manifests)}`",
        "",
        "## Scanner Status",
        "",
        "| Scanner | Env Key | Enabled | Status | Required For Release | Detail | Next Step |",
        "|---|---|---|---|---|---|---|",
    ]
    for scanner in snapshot.scanners:
        lines.append(
            "| "
            + " | ".join(
                [
                    scanner.name,
                    scanner.env_key or "",
                    str(scanner.enabled),
                    scanner.status,
                    str(scanner.required_for_release),
                    scanner.detail.replace("|", "/"),
                    (scanner.next_step or "").replace("|", "/"),
                ]
            )
            + " |"
        )
    lines.extend(
        [
            "",
            "## Tool Availability",
            "",
            "| Tool | Available | Version | Detail |",
            "|---|---|---|---|",
        ]
    )
    for tool in snapshot.tool_versions:
        lines.append(
            "| "
            + " | ".join(
                [
                    tool.name,
                    str(tool.available),
                    (tool.version or "").replace("|", "/"),
                    (tool.detail or "").replace("|", "/"),
                ]
            )
            + " |"
        )
    lines.extend(
        [
            "",
            "## Executed Scans",
            "",
            "| Scan | Status | Exit Code | Command | Detail |",
            "|---|---|---|---|---|",
        ]
    )
    for execution in snapshot.scan_executions:
        lines.append(
            "| "
            + " | ".join(
                [
                    execution.name,
                    execution.status,
                    str(execution.exit_code if execution.exit_code is not None else ""),
                    " ".join(execution.command).replace("|", "/"),
                    execution.detail.replace("|", "/"),
                ]
            )
            + " |"
        )
    lines.extend(["", "## Dependency Manifests", ""])
    if snapshot.dependency_manifests:
        for manifest in snapshot.dependency_manifests:
            lines.append(f"- `{manifest}`")
    else:
        lines.append("- None found.")
    if snapshot.blockers:
        lines.extend(["", "## Blockers", ""])
        lines.extend(f"- {item}" for item in snapshot.blockers)
    if snapshot.warnings:
        lines.extend(["", "## Warnings", ""])
        lines.extend(f"- {item}" for item in snapshot.warnings)
    lines.append("")
    return "\n".join(lines)


def write_outputs(*, snapshot: SecurityScannerSnapshot, json_out: Path, md_out: Path) -> None:
    json_out.parent.mkdir(parents=True, exist_ok=True)
    md_out.parent.mkdir(parents=True, exist_ok=True)
    json_out.write_text(json.dumps(snapshot.as_dict(), indent=2, sort_keys=True) + "\n", encoding="utf-8")
    md_out.write_text(render_markdown(snapshot), encoding="utf-8")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Capture redacted security scanner readiness evidence.")
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument("--json-out", type=Path, default=DEFAULT_JSON_OUT)
    parser.add_argument("--md-out", type=Path, default=DEFAULT_MD_OUT)
    parser.add_argument("--allow-warnings", action="store_true")
    parser.add_argument("--allow-blockers", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    snapshot = collect_snapshot(root=args.root)
    write_outputs(snapshot=snapshot, json_out=args.json_out, md_out=args.md_out)
    print(json.dumps(snapshot.as_dict(), indent=2, sort_keys=True))
    if snapshot.blockers and not args.allow_blockers:
        return 2
    if snapshot.warnings and not args.allow_warnings:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
