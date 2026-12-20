from __future__ import annotations

import subprocess
from pathlib import Path

from scripts.security_scanner_snapshot import collect_snapshot, render_markdown, write_outputs


def successful_scanner_runner(command: list[str]) -> subprocess.CompletedProcess[str]:
    if command[:3] == ["uv", "pip", "compile"]:
        output_path = Path(command[command.index("--output-file") + 1])
        output_path.write_text("fastapi==0.139.0\n", encoding="utf-8")
    return subprocess.CompletedProcess(args=command, returncode=0, stdout=f"{command[0]} 1.0\n", stderr="")


def test_scanner_snapshot_records_disabled_external_scanners(tmp_path: Path, monkeypatch) -> None:
    tmp_path.joinpath("apps/web").mkdir(parents=True)
    tmp_path.joinpath("apps/web/package-lock.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr("scripts.security_scanner_snapshot.shutil.which", lambda name: None)

    snapshot = collect_snapshot(root=tmp_path, env={})
    markdown = render_markdown(snapshot)

    assert snapshot.release_scanner_proof_ready is False
    assert snapshot.blockers == []
    assert len(snapshot.warnings) == 3
    assert "apps/web/package-lock.json" in snapshot.dependency_manifests
    assert "SEMGREP_ENABLED is false" in markdown
    assert "DEPENDENCY_AUDIT_ENABLED is false" in markdown
    assert "CODEQL_ENABLED is false" in markdown
    assert "code-scanning/Advanced Security access" in markdown


def test_scanner_snapshot_blocks_enabled_semgrep_when_tool_is_missing(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr("scripts.security_scanner_snapshot.shutil.which", lambda name: None)

    snapshot = collect_snapshot(root=tmp_path, env={"SEMGREP_ENABLED": "true"})

    assert snapshot.release_scanner_proof_ready is False
    assert any("semgrep is not installed" in item for item in snapshot.blockers)
    assert any(scanner.name == "semgrep" and scanner.status == "blocked" for scanner in snapshot.scanners)


def test_scanner_snapshot_checks_dependency_audit_tools_for_manifest_types(tmp_path: Path, monkeypatch) -> None:
    tmp_path.joinpath("apps/api").mkdir(parents=True)
    tmp_path.joinpath("apps/api/requirements.txt").write_text("fastapi\n", encoding="utf-8")
    tmp_path.joinpath("apps/web").mkdir(parents=True)
    tmp_path.joinpath("apps/web/package-lock.json").write_text("{}", encoding="utf-8")

    def fake_which(name: str) -> str | None:
        return "/usr/bin/npm" if name == "npm" else None

    monkeypatch.setattr("scripts.security_scanner_snapshot.shutil.which", fake_which)

    snapshot = collect_snapshot(root=tmp_path, env={"DEPENDENCY_AUDIT_ENABLED": "true"})

    assert any("pip-audit" in item for item in snapshot.blockers)
    assert any(scanner.name == "dependency_audit" and scanner.status == "blocked" for scanner in snapshot.scanners)


def test_scanner_snapshot_audits_declared_python_requirements_not_runner_environment(
    tmp_path: Path,
    monkeypatch,
) -> None:
    tmp_path.joinpath("requirements.txt").write_text("-r apps/api/requirements.txt\n", encoding="utf-8")
    tmp_path.joinpath("apps/api").mkdir(parents=True)
    tmp_path.joinpath("apps/api/requirements.txt").write_text(
        "-e ./packages/shared_contracts\nfastapi>=0.111,<1.0\n",
        encoding="utf-8",
    )
    tmp_path.joinpath("packages/shared_contracts").mkdir(parents=True)
    tmp_path.joinpath("packages/shared_contracts/pyproject.toml").write_text(
        """
[project]
name = "repopilot-contracts"
version = "0.1.0"
dependencies = ["pydantic>=2.7,<3.0"]

[build-system]
requires = ["setuptools>=69"]
build-backend = "setuptools.build_meta"
""".strip()
        + "\n",
        encoding="utf-8",
    )
    tmp_path.joinpath("packages/evals").mkdir(parents=True)
    tmp_path.joinpath("packages/evals/pyproject.toml").write_text(
        """
[project]
name = "repopilot-evals"
version = "0.1.0"
dependencies = ["repopilot-contracts==0.1.0"]
""".strip()
        + "\n",
        encoding="utf-8",
    )

    captured: dict[str, object] = {}

    def fake_runner(command: list[str]) -> subprocess.CompletedProcess[str]:
        if command[:3] == ["uv", "pip", "compile"]:
            requirement_path = Path(command[3])
            resolved_path = Path(command[command.index("--output-file") + 1])
            captured["requirements"] = requirement_path.read_text(encoding="utf-8")
            resolved_path.write_text(
                "fastapi==0.139.0\npydantic==2.13.4\nsetuptools==83.0.0\n",
                encoding="utf-8",
            )
        if command[0] == "pip-audit" and "--requirement" in command:
            requirement_path = Path(command[command.index("--requirement") + 1])
            captured["command"] = list(command)
            captured["resolved_requirements"] = requirement_path.read_text(encoding="utf-8")
        return subprocess.CompletedProcess(args=command, returncode=0, stdout=f"{command[0]} 1.0\n", stderr="")

    monkeypatch.setattr("scripts.security_scanner_snapshot.shutil.which", lambda name: f"/usr/bin/{name}")
    snapshot = collect_snapshot(
        root=tmp_path,
        env={"DEPENDENCY_AUDIT_ENABLED": "true"},
        runner=fake_runner,
    )

    command = captured["command"]
    assert isinstance(command, list)
    assert "--requirement" in command
    assert "--local" not in command
    assert "--no-deps" in command
    assert "--disable-pip" in command
    audit_requirements = str(captured["requirements"])
    assert "fastapi>=0.111,<1.0" in audit_requirements
    assert "pydantic>=2.7,<3.0" in audit_requirements
    assert "setuptools>=69" in audit_requirements
    assert "-e" not in audit_requirements
    assert "repopilot-contracts" not in audit_requirements
    assert str(captured["resolved_requirements"]) == (
        "fastapi==0.139.0\npydantic==2.13.4\nsetuptools==83.0.0\n"
    )
    assert any(execution.name == "python-dependency-resolve" for execution in snapshot.scan_executions)
    assert any(scanner.name == "dependency_audit" and scanner.status == "ready" for scanner in snapshot.scanners)


def test_scanner_snapshot_blocks_when_dependency_resolver_omits_locked_output(
    tmp_path: Path,
    monkeypatch,
) -> None:
    tmp_path.joinpath("requirements.txt").write_text("fastapi>=0.111,<1.0\n", encoding="utf-8")
    monkeypatch.setattr("scripts.security_scanner_snapshot.shutil.which", lambda name: f"/usr/bin/{name}")

    snapshot = collect_snapshot(
        root=tmp_path,
        env={"DEPENDENCY_AUDIT_ENABLED": "true"},
        runner=lambda command: subprocess.CompletedProcess(
            args=command,
            returncode=0,
            stdout=f"{command[0]} 1.0\n",
            stderr="",
        ),
    )

    assert any("python-dependency-resolve" in blocker for blocker in snapshot.blockers)
    assert not any(execution.name == "pip-audit" for execution in snapshot.scan_executions)


def test_scanner_snapshot_writes_markdown_and_json(tmp_path: Path, monkeypatch) -> None:
    tmp_path.joinpath(".github/workflows").mkdir(parents=True)
    tmp_path.joinpath(".github/workflows/codeql.yml").write_text("name: CodeQL\n", encoding="utf-8")
    tmp_path.joinpath("Docs/release-artifacts").mkdir(parents=True)
    tmp_path.joinpath("Docs/release-artifacts/codeql-run-evidence.json").write_text(
        '{"workflowName":"CodeQL","status":"completed","conclusion":"success","head_sha":"current-sha"}',
        encoding="utf-8",
    )
    tmp_path.joinpath("apps/web").mkdir(parents=True)
    tmp_path.joinpath("apps/web/package-lock.json").write_text("{}", encoding="utf-8")
    tmp_path.joinpath("apps/api").mkdir(parents=True)
    tmp_path.joinpath("apps/api/requirements.txt").write_text("fastapi\n", encoding="utf-8")

    def fake_which(name: str) -> str:
        return f"/usr/bin/{name}"

    monkeypatch.setattr("scripts.security_scanner_snapshot.shutil.which", fake_which)
    snapshot = collect_snapshot(
        root=tmp_path,
        env={
            "SEMGREP_ENABLED": "true",
            "DEPENDENCY_AUDIT_ENABLED": "true",
            "CODEQL_ENABLED": "true",
            "GITHUB_SHA": "current-sha",
        },
        runner=successful_scanner_runner,
    )
    json_out = tmp_path / "security-scanner-snapshot.json"
    md_out = tmp_path / "security-scanner-snapshot.md"

    write_outputs(snapshot=snapshot, json_out=json_out, md_out=md_out)

    assert snapshot.release_scanner_proof_ready is True
    assert snapshot.codeql_run_evidence_present is True
    assert "Release scanner proof ready: `True`" in md_out.read_text(encoding="utf-8")
    assert "CodeQL run evidence present: `True`" in md_out.read_text(encoding="utf-8")
    assert '"codeql_workflow_present": true' in json_out.read_text(encoding="utf-8")
    assert '"codeql_run_evidence_present": true' in json_out.read_text(encoding="utf-8")
    assert '"source_revision": "current-sha"' in json_out.read_text(encoding="utf-8")


def test_scanner_snapshot_keeps_codeql_workflow_only_proof_as_warning(tmp_path: Path, monkeypatch) -> None:
    tmp_path.joinpath(".github/workflows").mkdir(parents=True)
    tmp_path.joinpath(".github/workflows/codeql.yml").write_text("name: CodeQL\n", encoding="utf-8")

    def fake_which(name: str) -> str | None:
        if name in {"semgrep", "npm", "pip-audit"}:
            return f"/usr/bin/{name}"
        return None

    monkeypatch.setattr("scripts.security_scanner_snapshot.shutil.which", fake_which)
    snapshot = collect_snapshot(
        root=tmp_path,
        env={"SEMGREP_ENABLED": "true", "DEPENDENCY_AUDIT_ENABLED": "true", "CODEQL_ENABLED": "true"},
        runner=successful_scanner_runner,
    )

    assert snapshot.release_scanner_proof_ready is False
    assert snapshot.codeql_run_evidence_present is False
    assert any(scanner.name == "codeql" and scanner.status == "workflow_ready" for scanner in snapshot.scanners)
    assert any("clean current source revision" in warning for warning in snapshot.warnings)


def test_scanner_snapshot_rejects_local_codeql_executable_without_run_evidence(tmp_path: Path, monkeypatch) -> None:
    tmp_path.joinpath(".github/workflows").mkdir(parents=True)
    tmp_path.joinpath(".github/workflows/codeql.yml").write_text("name: CodeQL\n", encoding="utf-8")
    tmp_path.joinpath("apps/web").mkdir(parents=True)
    tmp_path.joinpath("apps/web/package-lock.json").write_text("{}", encoding="utf-8")
    tmp_path.joinpath("apps/api").mkdir(parents=True)
    tmp_path.joinpath("apps/api/requirements.txt").write_text("fastapi\n", encoding="utf-8")

    def fake_which(name: str) -> str:
        return f"/usr/bin/{name}"

    monkeypatch.setattr("scripts.security_scanner_snapshot.shutil.which", fake_which)
    snapshot = collect_snapshot(
        root=tmp_path,
        env={"SEMGREP_ENABLED": "true", "DEPENDENCY_AUDIT_ENABLED": "true", "CODEQL_ENABLED": "true"},
        runner=successful_scanner_runner,
    )

    assert snapshot.release_scanner_proof_ready is False
    assert snapshot.codeql_run_evidence_present is False
    assert any(scanner.name == "codeql" and scanner.status == "workflow_ready" for scanner in snapshot.scanners)
    assert any("clean current source revision" in warning for warning in snapshot.warnings)


def test_scanner_snapshot_rejects_malformed_codeql_run_evidence(tmp_path: Path, monkeypatch) -> None:
    tmp_path.joinpath(".github/workflows").mkdir(parents=True)
    tmp_path.joinpath(".github/workflows/codeql.yml").write_text("name: CodeQL\n", encoding="utf-8")
    tmp_path.joinpath("apps/web").mkdir(parents=True)
    tmp_path.joinpath("apps/web/package-lock.json").write_text("{}", encoding="utf-8")
    tmp_path.joinpath("apps/api").mkdir(parents=True)
    tmp_path.joinpath("apps/api/requirements.txt").write_text("fastapi\n", encoding="utf-8")
    tmp_path.joinpath("Docs/release-artifacts").mkdir(parents=True)
    tmp_path.joinpath("Docs/release-artifacts/codeql-run-evidence.json").write_text("{not-json", encoding="utf-8")

    def fake_which(name: str) -> str:
        return f"/usr/bin/{name}"

    monkeypatch.setattr("scripts.security_scanner_snapshot.shutil.which", fake_which)
    snapshot = collect_snapshot(
        root=tmp_path,
        env={"SEMGREP_ENABLED": "true", "DEPENDENCY_AUDIT_ENABLED": "true", "CODEQL_ENABLED": "true"},
        runner=successful_scanner_runner,
    )

    assert snapshot.release_scanner_proof_ready is False
    assert snapshot.codeql_run_evidence_present is False
    assert any(scanner.name == "codeql" and scanner.status == "workflow_ready" for scanner in snapshot.scanners)


def test_scanner_snapshot_rejects_codeql_evidence_from_another_revision(tmp_path: Path, monkeypatch) -> None:
    tmp_path.joinpath(".github/workflows").mkdir(parents=True)
    tmp_path.joinpath(".github/workflows/codeql.yml").write_text("name: CodeQL\n", encoding="utf-8")
    tmp_path.joinpath("Docs/release-artifacts").mkdir(parents=True)
    tmp_path.joinpath("Docs/release-artifacts/codeql-run-evidence.json").write_text(
        '{"workflow":"CodeQL","status":"completed","conclusion":"success","head_sha":"stale-sha"}',
        encoding="utf-8",
    )
    monkeypatch.setattr("scripts.security_scanner_snapshot.shutil.which", lambda name: f"/usr/bin/{name}")

    snapshot = collect_snapshot(
        root=tmp_path,
        env={"CODEQL_ENABLED": "true", "GITHUB_SHA": "current-sha"},
        runner=successful_scanner_runner,
    )

    assert snapshot.codeql_run_evidence_present is False
    assert snapshot.codeql_evidence_revision == "stale-sha"
    assert any("clean current source revision" in warning for warning in snapshot.warnings)


def test_scanner_snapshot_accepts_codeql_evidence_path_override(tmp_path: Path, monkeypatch) -> None:
    tmp_path.joinpath(".github/workflows").mkdir(parents=True)
    tmp_path.joinpath(".github/workflows/codeql.yml").write_text("name: CodeQL\n", encoding="utf-8")
    tmp_path.joinpath("apps/web").mkdir(parents=True)
    tmp_path.joinpath("apps/web/package-lock.json").write_text("{}", encoding="utf-8")
    tmp_path.joinpath("apps/api").mkdir(parents=True)
    tmp_path.joinpath("apps/api/requirements.txt").write_text("fastapi\n", encoding="utf-8")
    evidence = tmp_path / "custom-codeql-evidence.json"
    evidence.write_text(
        '{"workflow":"CodeQL","status":"completed","conclusion":"success","head_sha":"current-sha"}',
        encoding="utf-8",
    )

    def fake_which(name: str) -> str:
        return f"/usr/bin/{name}"

    monkeypatch.setattr("scripts.security_scanner_snapshot.shutil.which", fake_which)
    snapshot = collect_snapshot(
        root=tmp_path,
        env={
            "SEMGREP_ENABLED": "true",
            "DEPENDENCY_AUDIT_ENABLED": "true",
            "CODEQL_ENABLED": "true",
            "CODEQL_RUN_EVIDENCE_PATH": str(evidence),
            "GITHUB_SHA": "current-sha",
        },
        runner=successful_scanner_runner,
    )

    assert snapshot.release_scanner_proof_ready is True
    assert snapshot.codeql_run_evidence_present is True


def test_scanner_snapshot_blocks_when_an_enabled_scan_fails(tmp_path: Path, monkeypatch) -> None:
    tmp_path.joinpath("apps/api/app").mkdir(parents=True)
    tmp_path.joinpath("apps/api/app/main.py").write_text("print('demo')\n", encoding="utf-8")

    monkeypatch.setattr("scripts.security_scanner_snapshot.shutil.which", lambda name: f"/usr/bin/{name}")

    def fake_runner(command: list[str]) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(
            args=command,
            returncode=1 if command[:2] == ["semgrep", "scan"] else 0,
            stdout="finding\n" if command[:2] == ["semgrep", "scan"] else "tool 1.0\n",
            stderr="",
        )

    snapshot = collect_snapshot(root=tmp_path, env={"SEMGREP_ENABLED": "true"}, runner=fake_runner)

    assert snapshot.release_scanner_proof_ready is False
    assert any(scanner.name == "semgrep" and scanner.status == "blocked" for scanner in snapshot.scanners)
    assert any(execution.name == "semgrep" and execution.status == "failed" for execution in snapshot.scan_executions)


def test_scan_covers_connector_and_excludes_local_checkouts_and_installed_deps(tmp_path: Path, monkeypatch) -> None:
    from scripts.security_scanner_snapshot import source_fingerprint

    for project in ("apps/web", "integrations/mcp", "integrations/mcp/node_modules/demo", ".local/private", "output/clone"):
        directory = tmp_path / project
        directory.mkdir(parents=True)
        (directory / "package-lock.json").write_text("{}")
    connector = tmp_path / "integrations/mcp/server.mjs"
    connector.write_text("export const version = 1")
    before = source_fingerprint(tmp_path)
    (tmp_path / "integrations/mcp/node_modules/demo/ignore.js").write_text("ignored")
    assert before == source_fingerprint(tmp_path)
    connector.write_text("export const version = 2")
    assert before != source_fingerprint(tmp_path)

    def runner(command: list[str]) -> subprocess.CompletedProcess[str]:
        if command[:3] == ["npm", "--prefix", str(connector.parent)]:
            return subprocess.CompletedProcess(command, 1, "", "simulated audit finding")
        return successful_scanner_runner(command)

    monkeypatch.setattr("scripts.security_scanner_snapshot.shutil.which", lambda name: f"/bin/{name}")
    snapshot = collect_snapshot(root=tmp_path, env={"DEPENDENCY_AUDIT_ENABLED": "true", "SEMGREP_ENABLED": "true"}, runner=runner)
    assert snapshot.dependency_manifests == ["apps/web/package-lock.json", "integrations/mcp/package-lock.json"]
    executions = {scan.name: scan for scan in snapshot.scan_executions}
    assert str(connector.parent) in executions["semgrep"].command
    assert executions["npm-audit"].status == "passed"
    assert executions["npm-audit:integrations/mcp"].status == "failed"
    assert any("npm-audit:integrations/mcp" in blocker for blocker in snapshot.blockers)
    assert not snapshot.release_scanner_proof_ready
