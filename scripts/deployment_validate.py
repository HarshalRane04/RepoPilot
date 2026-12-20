from __future__ import annotations

import argparse
import json
import http.client
import time
from dataclasses import dataclass, field
from pathlib import Path

if __package__:
    from . import workspace_smoke
else:
    import workspace_smoke


REQUIRED_SERVICES = {"api", "web", "worker", "beat", "postgres", "redis", "storage-init", "sandbox-runner"}
REQUIRED_VOLUMES = {
    "postgres_data",
    "agent_workspaces",
    "repository_workspaces",
    "agent_artifacts",
    "sandbox_control",
}
REQUIRED_ENV_KEYS = {
    "POSTGRES_PASSWORD",
    "REDIS_PASSWORD",
    "GITHUB_WEBHOOK_SECRET",
    "SESSION_SECRET_KEY",
    "GITHUB_APP_ID",
    "GITHUB_INSTALLATION_ID",
    "GITHUB_CLIENT_ID",
    "GITHUB_CLIENT_SECRET",
    "REPOPILOT_GITHUB_OWNER_LOGIN",
    "REPOPILOT_IMAGE_TAG",
    "REPOPILOT_API_IMAGE",
    "REPOPILOT_WEB_IMAGE",
    "REPOPILOT_SANDBOX_IMAGE",
    "SANDBOX_RUNNER_SOCKET",
    "SANDBOX_RUNNER_TOKEN",
    "MODEL_PROVIDER",
    "MODEL_NAME",
    "MODEL_API_KEY",
    "EMBEDDING_SOURCE_TRANSFER_ENABLED",
    "GITHUB_WRITES_ENABLED",
    "GITHUB_WORKFLOW_LOG_MAX_BYTES",
    "WEBHOOK_DISPATCH_RETRY_INTERVAL_SECONDS",
    "WEBHOOK_DISPATCH_MAX_RETRIES",
    "REPOPILOT_RUN_ORCHESTRATION_RECONCILE_INTERVAL_SECONDS",
    "REPOPILOT_RUN_ORCHESTRATION_STALE_SECONDS",
    "REPOPILOT_REPOSITORY_ARCHIVE_MAX_BYTES",
    "REPOPILOT_REPOSITORY_ARCHIVE_MAX_UNPACKED_BYTES",
    "REPOPILOT_REPOSITORY_ARCHIVE_MAX_ENTRIES",
    "REPOPILOT_ARTIFACT_STORE_ROOT",
    "REPOPILOT_RUNTIME_SECRETS_KEY_PATH",
    "REPOPILOT_RUNTIME_SECRETS_STORE_PATH",
    "OTEL_EXPORTER_OTLP_ENDPOINT",
}
REQUIRED_GUIDE_SECTIONS = {
    "Local Docker Compose",
    "Single-VM Deployment",
    "Managed Postgres And Redis",
    "Secrets",
    "Storage And Cleanup",
    "Backups",
    "Observability",
    "Provider Data Transfer",
    "Rollback",
    "Production Readiness Gate",
}
REQUIRED_PUBLIC_DOCS = {
    "Docs/README.md",
    "Docs/ARCHITECTURE.md",
    "Docs/CREDENTIAL_HANDOFF.md",
    "Docs/DEMO_SCRIPT.md",
    "Docs/DEPLOYMENT_GUIDE.md",
    "Docs/EVALS.md",
    "Docs/GITHUB_APP_SETUP.md",
    "Docs/MODEL_TESTING.md",
    "Docs/QUICKSTART.md",
    "Docs/RELEASE_CHECKLIST.md",
    "Docs/RELEASE_NOTES.md",
    "Docs/ROADMAP.md",
    "Docs/RUNBOOK.md",
    "Docs/SECURITY.md",
    "Docs/ADRs/0001-local-platform-stack.md",
}
GENERATED_EVIDENCE_DIRECTORIES = {
    "Docs/eval-reports",
    "Docs/release-artifacts",
}


@dataclass
class DeploymentFinding:
    check: str
    status: str
    detail: str
    target: str | None = None

    def as_dict(self) -> dict[str, str | None]:
        return {"check": self.check, "status": self.status, "target": self.target, "detail": self.detail}


@dataclass
class DeploymentValidationReport:
    root: str
    findings: list[DeploymentFinding] = field(default_factory=list)

    @property
    def failed(self) -> bool:
        return any(finding.status == "failed" for finding in self.findings)

    @property
    def failed_count(self) -> int:
        return sum(1 for finding in self.findings if finding.status == "failed")

    @property
    def warning_count(self) -> int:
        return sum(1 for finding in self.findings if finding.status == "warning")

    def as_dict(self) -> dict[str, object]:
        return {
            "root": self.root,
            "failed": self.failed,
            "failed_count": self.failed_count,
            "warning_count": self.warning_count,
            "findings": [finding.as_dict() for finding in self.findings],
        }


class DeploymentValidator:
    def __init__(self, *, root: Path, api: int = 8000, web: int = 3001) -> None:
        self.root = root.resolve()
        self.api = api
        self.web = web

    def validate(self, *, check_runtime: bool = False) -> DeploymentValidationReport:
        report = DeploymentValidationReport(root=str(self.root))
        self.validate_compose(report)
        self.validate_ghcr_compose(report)
        self.validate_env_example(report)
        self.validate_deployment_guide(report)
        self.validate_public_docs(report)
        if check_runtime:
            self.validate_runtime(report)
        if not report.findings:
            report.findings.append(DeploymentFinding(check="deployment_validation", status="passed", detail="All deployment checks passed."))
        return report

    def validate_compose(self, report: DeploymentValidationReport) -> None:
        compose = self.read_file("docker-compose.yml", report, check="compose_file")
        if compose is None:
            return
        services = self.extract_mapping_keys(compose, section="services")
        volumes = self.extract_mapping_keys(compose, section="volumes")
        for service in sorted(REQUIRED_SERVICES.difference(services)):
            report.findings.append(DeploymentFinding(check="compose_service", status="failed", target=service, detail="Required Compose service is missing."))
        for volume in sorted(REQUIRED_VOLUMES.difference(volumes)):
            report.findings.append(DeploymentFinding(check="compose_volume", status="failed", target=volume, detail="Required Compose volume is missing."))
        for service in ["postgres", "redis", "api"]:
            if not self.service_block(compose, service) or "healthcheck:" not in self.service_block(compose, service):
                report.findings.append(DeploymentFinding(check="compose_healthcheck", status="failed", target=service, detail="Service needs a healthcheck."))
        for service in ["api", "worker", "beat"]:
            block = self.service_block(compose, service)
            if "agent_workspaces:" not in block:
                report.findings.append(DeploymentFinding(check="compose_workspace_volume", status="failed", target=service, detail="Service must mount agent_workspaces."))
            if service in {"api", "worker", "beat"} and "agent_artifacts:" not in block:
                report.findings.append(DeploymentFinding(check="compose_artifact_volume", status="failed", target=service, detail="Service must mount agent_artifacts."))
            if "./.local/repopilot-secrets:/home/appuser/.repopilot" not in block:
                report.findings.append(
                    DeploymentFinding(
                        check="compose_runtime_secret_volume",
                        status="failed",
                        target=service,
                        detail="Service must mount the repo-local encrypted runtime secret store.",
                    )
                )
            if service in {"api", "worker"}:
                if "repository_workspaces:" not in block:
                    report.findings.append(DeploymentFinding(check="compose_repository_volume", status="failed", target=service, detail="Service must mount canonical repository workspaces."))
                if "sandbox_control:" not in block:
                    report.findings.append(DeploymentFinding(check="compose_sandbox_control", status="failed", target=service, detail="Service must mount the sandbox Unix-socket control volume."))
            for env_key in ["REPOPILOT_RUNTIME_SECRETS_KEY_PATH", "REPOPILOT_RUNTIME_SECRETS_STORE_PATH"]:
                if env_key not in block:
                    report.findings.append(
                        DeploymentFinding(
                            check="compose_runtime_secret_env",
                            status="failed",
                            target=f"{service}:{env_key}",
                            detail="Service must use the mounted runtime secret store path.",
                        )
                    )

        sandbox = self.service_block(compose, "sandbox-runner")
        sandbox_requirements = {
            "network_mode: none": "Sandbox runner must have no network namespace access.",
            "read_only: true": "Sandbox runner root filesystem must be read-only.",
            "cap_drop:": "Sandbox runner must drop Linux capabilities.",
            "no-new-privileges:true": "Sandbox runner must disable privilege escalation.",
            "pids_limit:": "Sandbox runner must enforce a process limit.",
            "agent_workspaces:/tmp/repopilot-agent-workspaces:ro": "Runner input workspaces must be mounted read-only.",
            "sandbox_control:": "Sandbox runner must expose its Unix socket through the control volume.",
        }
        for phrase, detail in sandbox_requirements.items():
            if phrase not in sandbox:
                report.findings.append(DeploymentFinding(check="compose_sandbox_boundary", status="failed", target=phrase, detail=detail))
        storage_init = self.service_block(compose, "storage-init")
        for phrase in [
            'user: "0:0"',
            "network_mode: none",
            "chown -R 10001:10001",
            "repository_workspaces:",
            "agent_artifacts:",
            "sandbox_control:",
        ]:
            if phrase not in storage_init:
                report.findings.append(
                    DeploymentFinding(
                        check="compose_storage_init",
                        status="failed",
                        target=phrase,
                        detail="Storage initializer must prepare named volumes for the non-root runtime.",
                    )
                )

    def validate_ghcr_compose(self, report: DeploymentValidationReport) -> None:
        compose = self.read_file("docker-compose.ghcr.yml", report, check="ghcr_compose_file")
        if compose is None:
            return
        services = self.extract_mapping_keys(compose, section="services")
        for service in sorted(REQUIRED_SERVICES.difference(services)):
            report.findings.append(DeploymentFinding(check="ghcr_compose_service", status="failed", target=service, detail="Required released-image Compose service is missing."))
        for image in ["repopilot-api", "repopilot-web", "repopilot-sandbox"]:
            if f"ghcr.io/harshalrane04/{image}" not in compose:
                report.findings.append(DeploymentFinding(check="ghcr_compose_image", status="failed", target=image, detail="Released-image Compose file must reference the documented GHCR image."))
        forbidden_phrases = {
            "build:": "Released-image Compose file must not build local source.",
            "--reload": "Released-image Compose file must not run a reload development server.",
            "npm run dev": "Released-image Compose file must not run the Next.js dev server.",
            "./apps/api:/app/apps/api": "Released-image Compose file must not bind-mount API source.",
            "./packages:/app/packages": "Released-image Compose file must not bind-mount package source.",
            "./apps/web:/app/apps/web": "Released-image Compose file must not bind-mount web source.",
            "web_node_modules": "Released-image Compose file must not use development web dependency volumes.",
            "web_next": "Released-image Compose file must not use development web build volumes.",
            "EMBEDDING_SOURCE_TRANSFER_ENABLED: true": "Released-image Compose file must not enable source transfer by default.",
            "EMBEDDING_SOURCE_TRANSFER_ENABLED=true": "Released-image Compose file must not enable source transfer by default.",
        }
        for phrase, detail in forbidden_phrases.items():
            if phrase in compose:
                report.findings.append(DeploymentFinding(check="ghcr_compose_release_boundary", status="failed", target=phrase, detail=detail))
        sandbox = self.service_block(compose, "sandbox-runner")
        for phrase in [
            "network_mode: none", "read_only: true", "cap_drop:", "no-new-privileges:true",
            "sandbox_control:", "agent_workspaces:/tmp/repopilot-agent-workspaces:ro",
        ]:
            if phrase not in sandbox:
                report.findings.append(
                    DeploymentFinding(
                        check="ghcr_sandbox_boundary",
                        status="failed",
                        target=phrase,
                        detail="Released-image sandbox runner is missing a required isolation control.",
                    )
                )
        storage_init = self.service_block(compose, "storage-init")
        for phrase in ['user: "0:0"', "network_mode: none", "chown -R 10001:10001", "repository_workspaces:"]:
            if phrase not in storage_init:
                report.findings.append(
                    DeploymentFinding(
                        check="ghcr_storage_init",
                        status="failed",
                        target=phrase,
                        detail="Released-image storage initializer must prepare non-root named volumes.",
                    )
                )

    def validate_env_example(self, report: DeploymentValidationReport) -> None:
        env_text = self.read_file(".env.example", report, check="env_example")
        if env_text is None:
            return
        keys = {
            line.split("=", 1)[0].strip()
            for line in env_text.splitlines()
            if line.strip() and not line.strip().startswith("#") and "=" in line
        }
        for key in sorted(REQUIRED_ENV_KEYS.difference(keys)):
            report.findings.append(DeploymentFinding(check="env_example_key", status="failed", target=key, detail="Required env placeholder is missing."))
        values = {
            line.split("=", 1)[0].strip(): line.split("=", 1)[1].strip()
            for line in env_text.splitlines()
            if line.strip() and not line.strip().startswith("#") and "=" in line
        }
        if values.get("EMBEDDING_SOURCE_TRANSFER_ENABLED", "").lower() != "false":
            report.findings.append(
                DeploymentFinding(
                    check="env_example_safe_default",
                    status="failed",
                    target="EMBEDDING_SOURCE_TRANSFER_ENABLED",
                    detail="Live embedding source transfer must default to false in .env.example.",
                )
            )

    def validate_deployment_guide(self, report: DeploymentValidationReport) -> None:
        guide = self.read_file("Docs/DEPLOYMENT_GUIDE.md", report, check="deployment_guide")
        if guide is None:
            return
        headings = {line.removeprefix("## ").strip() for line in guide.splitlines() if line.startswith("## ")}
        for section in sorted(REQUIRED_GUIDE_SECTIONS.difference(headings)):
            report.findings.append(DeploymentFinding(check="deployment_guide_section", status="failed", target=section, detail="Required deployment guide section is missing."))
        for phrase in ["docker compose up -d --build", "docker compose -f docker-compose.ghcr.yml pull", "alembic upgrade head", "GITHUB_WRITES_ENABLED=false", "EMBEDDING_SOURCE_TRANSFER_ENABLED=false", "OTEL_EXPORTER_OTLP_ENDPOINT"]:
            if phrase not in guide:
                report.findings.append(DeploymentFinding(check="deployment_guide_content", status="failed", target=phrase, detail="Required deployment instruction is missing."))

    def validate_public_docs(self, report: DeploymentValidationReport) -> None:
        for artifact in sorted(REQUIRED_PUBLIC_DOCS):
            path = self.root / artifact
            if not path.is_file():
                report.findings.append(DeploymentFinding(check="public_doc", status="failed", target=artifact, detail="Required public documentation is missing."))
        for directory in sorted(GENERATED_EVIDENCE_DIRECTORIES):
            path = self.root / directory
            if not path.is_dir():
                report.findings.append(
                    DeploymentFinding(
                        check="generated_evidence_dir",
                        status="failed",
                        target=directory,
                        detail="Generated evidence output directory is missing; keep a placeholder directory but do not check in generated evidence.",
                    )
                )

    def validate_runtime(self, report: DeploymentValidationReport) -> None:
        # Reuse the startup contract. A disconnected page can still return HTTP 200.
        for name, port in (("api_ready", self.api), ("web", self.web)):
            for attempt in range(3):
                try:
                    if name == "api_ready":
                        count = workspace_smoke.verify_services(self.api)
                        detail = f"{count} service checks passed."
                    else:
                        loaded = workspace_smoke.verify_page(self.api, workspace_smoke.call(port, "/", raw=True))
                        detail = "Workspace loaded." if loaded else "Sign-in is configured."
                    status = "passed"
                    break
                except (RuntimeError, OSError, http.client.HTTPException, ValueError) as exc:
                    status = "failed"
                    detail = type(exc).__name__ if isinstance(exc, (OSError, http.client.HTTPException, json.JSONDecodeError)) else str(exc)
                    if isinstance(exc, ValueError) and not isinstance(exc, json.JSONDecodeError):
                        break
                    if attempt < 2:
                        time.sleep(2)
            report.findings.append(DeploymentFinding(
                check="runtime_http", status=status, target=name, detail=f"Loopback port {port}. {detail}",
            ))

    def read_file(self, relative_path: str, report: DeploymentValidationReport, *, check: str) -> str | None:
        path = self.root / relative_path
        if not path.is_file():
            report.findings.append(DeploymentFinding(check=check, status="failed", target=relative_path, detail="Required file is missing."))
            return None
        return path.read_text(encoding="utf-8")

    def extract_mapping_keys(self, text: str, *, section: str) -> set[str]:
        body = self.section_body(text, section=section)
        return {
            line.split(":", 1)[0].strip()
            for line in body
            if line.startswith("  ") and not line.startswith("    ") and ":" in line
        }

    def service_block(self, compose: str, service: str) -> str:
        services_body = self.section_body(compose, section="services")
        block: list[str] = []
        collecting = False
        for line in services_body:
            if line.startswith("  ") and not line.startswith("    "):
                current = line.split(":", 1)[0].strip()
                collecting = current == service
                if collecting:
                    block.append(line)
                continue
            if collecting:
                block.append(line)
        return "\n".join(block)

    def section_body(self, text: str, *, section: str) -> list[str]:
        lines = text.splitlines()
        body: list[str] = []
        collecting = False
        for line in lines:
            if line == f"{section}:":
                collecting = True
                continue
            if collecting and line and not line.startswith(" "):
                break
            if collecting:
                body.append(line)
        return body


def render_markdown(report: DeploymentValidationReport) -> str:
    lines = [
        "# RepoPilot Deployment Validation Report",
        "",
        f"- Root: `{report.root}`",
        f"- Failed findings: `{report.failed_count}`",
        f"- Warnings: `{report.warning_count}`",
        "",
        "| Check | Status | Target | Detail |",
        "|---|---|---|---|",
    ]
    for finding in report.findings:
        lines.append(
            "| "
            + " | ".join(
                [
                    finding.check,
                    finding.status,
                    finding.target or "",
                    finding.detail.replace("|", "/"),
                ]
            )
            + " |"
        )
    lines.append("")
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Validate RepoPilot deployment documentation and local topology.")
    parser.add_argument("--root", type=Path, default=Path.cwd())
    parser.add_argument("--json-out", type=Path, default=None)
    parser.add_argument("--md-out", type=Path, default=None)
    parser.add_argument("--check-runtime", action="store_true")
    parser.add_argument("--api", type=workspace_smoke.port, default=8000)
    parser.add_argument("--web", type=workspace_smoke.port, default=3001)
    parser.add_argument("--allow-warnings", action="store_true")
    parser.add_argument("--allow-failures", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    report = DeploymentValidator(root=args.root, api=args.api, web=args.web).validate(check_runtime=args.check_runtime)
    if args.json_out:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(json.dumps(report.as_dict(), indent=2, sort_keys=True) + "\n", encoding="utf-8")
    if args.md_out:
        args.md_out.parent.mkdir(parents=True, exist_ok=True)
        args.md_out.write_text(render_markdown(report), encoding="utf-8")
    print(json.dumps(report.as_dict(), indent=2, sort_keys=True))
    if report.failed and not args.allow_failures:
        return 2
    if report.warning_count and not args.allow_warnings:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
