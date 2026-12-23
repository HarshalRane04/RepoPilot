from __future__ import annotations

import subprocess
from pathlib import Path

from scripts.release_hygiene import ReleaseHygieneScanner, render_markdown


def write_required_ignore_files(root: Path) -> None:
    root.joinpath(".gitignore").write_text(
        "\n".join(
            [
                ".DS_Store",
                ".env",
                ".env.*",
                "!.env.example",
                ".secrets/",
                "apps/api/.secrets/",
                ".local/",
                "__pycache__/",
                "*.py[cod]",
                "*.egg-info/",
                ".pytest_cache/",
                "node_modules/",
                ".next/",
                "*.tsbuildinfo",
                "celerybeat-schedule",
                "apps/api/celerybeat-schedule",
                "Docs/eval-reports/*",
                "!Docs/eval-reports/.gitkeep",
                "Docs/release-artifacts/*",
                "!Docs/release-artifacts/.gitkeep",
            ]
        ),
        encoding="utf-8",
    )
    root.joinpath(".dockerignore").write_text(
        "\n".join(
            [
                ".git",
                ".env",
                ".env.*",
                ".secrets",
                "apps/api/.secrets",
                ".local",
                ".DS_Store",
                ".pytest_cache",
                "__pycache__",
                "*.pyc",
                "*.egg-info",
                "apps/web/node_modules",
                "apps/web/.next",
                "Docs",
                "Images",
                "celerybeat-schedule",
                "apps/api/celerybeat-schedule",
            ]
        ),
        encoding="utf-8",
    )


def test_release_hygiene_scanner_reports_generated_artifacts_and_secret_patterns(tmp_path: Path) -> None:
    write_required_ignore_files(tmp_path)
    tmp_path.joinpath(".git").mkdir()
    tmp_path.joinpath("apps/api/.secrets").mkdir(parents=True)
    tmp_path.joinpath("apps/api/.secrets/config.json").write_text("{}", encoding="utf-8")
    tmp_path.joinpath("README.md").write_text("sk-or-v1-" + "abcdefghijklmnopqrstuvwxyz", encoding="utf-8")
    tmp_path.joinpath("README 2.md").write_text("duplicate", encoding="utf-8")
    tmp_path.joinpath("apps/api/celerybeat-schedule").write_bytes(b"beat")
    tmp_path.joinpath("module.pyc").write_bytes(b"cache")

    report = ReleaseHygieneScanner(root=tmp_path).scan()
    findings = [finding.as_dict() for finding in report.findings]

    assert report.failed is True
    assert any(finding["check"] == "secret_store_path" for finding in findings)
    assert any(finding["check"] == "secret_content" and finding["path"] == "README.md" for finding in findings)
    assert any(finding["check"] == "generated_artifact" and finding["path"] == "module.pyc" for finding in findings)
    assert any(finding["check"] == "generated_artifact" and finding["path"] == "apps/api/celerybeat-schedule" for finding in findings)
    assert any(finding["check"] == "manual_review" and finding["status"] == "warning" for finding in findings)
    assert "abcdefghijklmnopqrstuvwxyz" not in render_markdown(report)


def test_release_hygiene_scanner_allows_documented_web_mount_points(tmp_path: Path) -> None:
    write_required_ignore_files(tmp_path)
    tmp_path.joinpath(".git").mkdir()
    tmp_path.joinpath("apps/web/node_modules").mkdir(parents=True)
    tmp_path.joinpath("apps/web/node_modules/docs.md").write_text("-----BEGIN " + "PRIVATE KEY-----\n", encoding="utf-8")
    tmp_path.joinpath("apps/web/.next").mkdir(parents=True)

    report = ReleaseHygieneScanner(root=tmp_path).scan()

    assert any(finding.path == "apps/web/node_modules" and finding.status == "warning" for finding in report.findings)
    assert any(finding.path == "apps/web/.next" and finding.status == "warning" for finding in report.findings)
    assert not any(
        finding.path in {"apps/web/node_modules", "apps/web/.next", "apps/web/node_modules/docs.md"}
        and finding.status == "failed"
        for finding in report.findings
    )


def test_release_hygiene_scanner_reports_missing_ignore_patterns(tmp_path: Path) -> None:
    tmp_path.joinpath(".gitignore").write_text(".DS_Store\n", encoding="utf-8")
    tmp_path.joinpath(".dockerignore").write_text(".git\n", encoding="utf-8")

    report = ReleaseHygieneScanner(root=tmp_path).scan()

    assert any(finding.check == "gitignore_pattern" and "Missing required pattern" in finding.detail for finding in report.findings)
    assert any(finding.check == "dockerignore_pattern" and "Missing required pattern" in finding.detail for finding in report.findings)


def test_release_hygiene_scanner_warns_for_ignored_local_env_file(tmp_path: Path) -> None:
    subprocess.run(["git", "init"], cwd=tmp_path, check=True, capture_output=True)
    write_required_ignore_files(tmp_path)
    tmp_path.joinpath(".env").write_text("SESSION_SECRET_KEY=local-only\n", encoding="utf-8")

    report = ReleaseHygieneScanner(root=tmp_path).scan()

    assert any(finding.check == "env_file" and finding.path == ".env" and finding.status == "warning" for finding in report.findings)
    assert not any(finding.check == "env_file" and finding.path == ".env" and finding.status == "failed" for finding in report.findings)


def test_release_hygiene_scanner_warns_for_ignored_local_runtime_secret_store(tmp_path: Path) -> None:
    subprocess.run(["git", "init"], cwd=tmp_path, check=True, capture_output=True)
    write_required_ignore_files(tmp_path)
    secret_store = tmp_path / ".local" / "repopilot-secrets"
    secret_store.mkdir(parents=True)
    secret_store.joinpath("runtime-secrets.key").write_text("local-key-material\n", encoding="utf-8")

    report = ReleaseHygieneScanner(root=tmp_path).scan()

    assert any(finding.check == "local_runtime_secret_store" and finding.path == ".local" and finding.status == "warning" for finding in report.findings)
    assert not any(finding.check == "local_runtime_secret_store" and finding.status == "failed" for finding in report.findings)


def test_release_hygiene_scanner_warns_for_duplicate_readme(tmp_path: Path) -> None:
    write_required_ignore_files(tmp_path)
    tmp_path.joinpath(".git").mkdir()
    tmp_path.joinpath("README 2.md").write_text("duplicate", encoding="utf-8")

    report = ReleaseHygieneScanner(root=tmp_path).scan()

    assert any(
        finding.check == "manual_review"
        and finding.path == "README 2.md"
        and "Duplicate README" in finding.detail
        for finding in report.findings
    )


def test_release_hygiene_rejects_connector_and_provider_tokens_without_echoing_them(tmp_path: Path) -> None:
    write_required_ignore_files(tmp_path)
    examples = {
        "README.md": "sk-svcacct-",
        "setup.sh": "sk-proj-",
        "client.mjs": "sk-ant-api03-",
        ".npmrc": "github_pat_",
        "config.yml": "ghp_",
        "example.ts": "xoxb-",
        "settings.json": "lin_api_",
    }
    for name, prefix in examples.items():
        tmp_path.joinpath(name).write_text(prefix + "a" * 48, encoding="utf-8")
    tmp_path.joinpath("installation.pem").write_text("fixture", encoding="utf-8")

    report = ReleaseHygieneScanner(root=tmp_path).scan()

    assert {f.path for f in report.findings if f.check == "secret_content" and f.status == "failed"} == set(examples)
    assert any(f.path == "installation.pem" and f.status == "failed" for f in report.findings)
    assert "a" * 48 not in render_markdown(report)
    assert "a" * 48 not in str(report.as_dict())
