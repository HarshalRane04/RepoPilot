from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

from scripts.check_codeql_output import codeql_counts


ROOT = Path(__file__).resolve().parents[3]


def test_ci_workflow_runs_feature_branch_matrix_once_and_cancels_stale_runs() -> None:
    workflow = ROOT.joinpath(".github/workflows/ci.yml").read_text(encoding="utf-8")

    assert "on:\n  push:\n    branches:\n      - main\n  pull_request:" in workflow
    assert "concurrency:" in workflow
    assert "github.event.pull_request.number || github.ref" in workflow
    assert "cancel-in-progress: true" in workflow
    assert workflow.count("timeout-minutes:") == 6


def test_dependabot_covers_runtime_dockerfiles_and_node_lockfiles() -> None:
    updates = yaml.safe_load(ROOT.joinpath(".github/dependabot.yml").read_text(encoding="utf-8"))["updates"]
    for ecosystem, filename in (("docker", "Dockerfile"), ("npm", "package-lock.json")):
        directories = [
            directory
            for update in updates
            if update["package-ecosystem"] == ecosystem
            for directory in (update["directories"] if "directories" in update else [update["directory"]])
        ]
        # Limit discovery to source roots. A local checkout can also contain
        # imported repositories, test fixtures and dependency trees.
        manifests = {
            "/" + path.parent.relative_to(ROOT).as_posix()
            for base in ("apps", "integrations", "services")
            for path in ROOT.joinpath(base).glob(f"*/{filename}")
        }
        assert manifests
        assert sorted(directories) == sorted(manifests)


def test_codeql_distinguishes_clean_results_from_an_empty_or_failed_analysis(tmp_path):
    with pytest.raises(ValueError, match="No CodeQL"):
        codeql_counts(tmp_path)
    tool = {"driver": {"name": "CodeQL"}, "extensions": [{"rules": [{"id": "first"}, {"id": "second"}]}]}
    run = {"tool": tool, "results": []}

    def report(name, **updates):
        payload = {"version": "2.1.0", "runs": [{**run, **updates}]}
        (tmp_path / name).write_text(json.dumps(payload))

    report("javascript.sarif")
    assert codeql_counts(tmp_path) == (2, 0)
    report("python.sarif", results=[{"ruleId": "second"}])
    assert codeql_counts(tmp_path) == (4, 1)
    report("python.sarif", tool={"driver": tool["driver"]})
    with pytest.raises(ValueError, match="any rules"):
        codeql_counts(tmp_path)
    report("python.sarif", invocations=[{"executionSuccessful": False}])
    with pytest.raises(ValueError, match="unsuccessful"):
        codeql_counts(tmp_path)


def test_ci_workflow_uploads_scanner_posture_evidence() -> None:
    workflow = ROOT.joinpath(".github/workflows/ci.yml").read_text(encoding="utf-8")

    assert "scanner-posture:" in workflow
    assert 'SEMGREP_ENABLED: "true"' in workflow
    assert 'DEPENDENCY_AUDIT_ENABLED: "true"' in workflow
    assert 'CODEQL_ENABLED: "false"' in workflow
    assert "scripts/security_scanner_snapshot.py" in workflow
    assert "--allow-warnings" in workflow
    assert "actions/upload-artifact@" in workflow
    assert "security-scanner-posture-${{ github.run_id }}" in workflow


def test_ci_workflow_guards_ui_truth_and_privacy_copy() -> None:
    workflow = ROOT.joinpath(".github/workflows/ci.yml").read_text(encoding="utf-8")

    assert "Guard UI truth and privacy copy" in workflow
    assert "scripts/ui_truth_guard.py" in workflow


def test_ci_workflow_uses_node24_backed_github_actions() -> None:
    # Enforce a tested minimum on every use, including repeated release steps.
    # A newer major still has to pass the jobs that exercise the action.
    minimum_versions = {
        "actions/checkout": 7,
        "actions/setup-node": 6,
        "actions/setup-python": 6,
        "actions/upload-artifact": 7,
        "docker/setup-buildx-action": 4,
        "docker/login-action": 4,
        "docker/metadata-action": 6,
        "docker/build-push-action": 7,
    }
    seen = set()
    for path in ROOT.joinpath(".github/workflows").glob("*.yml"):
        workflow = yaml.safe_load(path.read_text(encoding="utf-8"))
        for job in workflow["jobs"].values():
            for step in job.get("steps", []):
                name, _, version = step.get("uses", "").partition("@")
                if name in minimum_versions:
                    seen.add(name)
                    major = version.split(".")[0].removeprefix("v")
                    assert major.isdigit() and int(major) >= minimum_versions[name], (path.name, step["uses"])
    assert seen == minimum_versions.keys()


def test_ci_workflow_checks_provider_retrieval_package_boundary() -> None:
    workflow = ROOT.joinpath(".github/workflows/ci.yml").read_text(encoding="utf-8")

    assert "ProviderRetrievalEvalRunner" in workflow


def test_provider_patch_eval_workflow_uploads_report_artifacts() -> None:
    workflow = ROOT.joinpath(".github/workflows/provider-patch-eval.yml").read_text(encoding="utf-8")

    assert "Provider Patch Eval" in workflow
    assert "api_key_secret_name" in workflow
    assert "make provider-patch-eval" in workflow
    assert "REPOPILOT_PROVIDER_API_KEY" in workflow
    assert "provider-patch-eval-${{ github.run_id }}" in workflow
    assert "v1-provider-patch.observed-evidence.json" in workflow


def test_provider_retrieval_eval_workflow_uploads_report_artifacts() -> None:
    workflow = ROOT.joinpath(".github/workflows/provider-retrieval-eval.yml").read_text(encoding="utf-8")

    assert "Provider Retrieval Eval" in workflow
    assert "api_key_secret" in workflow
    assert "make provider-retrieval-eval" in workflow
    assert "REPOPILOT_PROVIDER_API_KEY" in workflow
    assert "provider-retrieval-eval-${{ github.run_id }}" in workflow
    assert "v1-provider-retrieval.observed-evidence.json" in workflow


def test_provider_applied_patch_eval_workflow_uploads_report_artifacts() -> None:
    workflow = ROOT.joinpath(".github/workflows/provider-applied-patch-eval.yml").read_text(encoding="utf-8")

    assert "Provider Applied Patch Eval" in workflow
    assert "api_key_secret_name" in workflow
    assert "make provider-applied-patch-eval" in workflow
    assert "REPOPILOT_PROVIDER_API_KEY" in workflow
    assert "provider-applied-patch-eval-${{ github.run_id }}" in workflow
    assert "v1-provider-applied-patch.observed-evidence.json" in workflow


def test_release_workflow_uploads_local_evidence_bundle_before_images() -> None:
    workflow = ROOT.joinpath(".github/workflows/release.yml").read_text(encoding="utf-8")

    assert "workflow_dispatch:" in workflow
    assert "publish_images:" in workflow
    assert "release-evidence:" in workflow
    assert "python -m repopilot_evals.report" in workflow
    assert 'strict_release=false' in workflow
    assert '[[ "${GITHUB_REF}" == refs/tags/* ]]' in workflow
    assert '"${{ inputs.publish_images }}" == "true"' in workflow
    assert "scripts/source_boundary_manifest.py" in workflow
    assert "Build credential smoke summary" in workflow
    assert "scripts/credential_smoke.py" in workflow
    assert "args+=(--allow-blocked)" in workflow
    assert "args+=(--allow-failed-gates)" in workflow
    assert "Build security scanner snapshot" in workflow
    assert "scripts/security_scanner_snapshot.py" in workflow
    assert "scripts/deployment_validate.py" in workflow
    assert "release-evidence-${{ github.run_id }}" in workflow
    assert "needs: release-evidence" in workflow
    assert "docker/setup-buildx-action@" in workflow
    assert "docker/login-action@" in workflow
    assert "docker/metadata-action@" in workflow
    assert "docker/build-push-action@" in workflow
    assert "ghcr.io/${owner_lc}/repopilot-api" in workflow
    assert "ghcr.io/${owner_lc}/repopilot-web" in workflow
    assert "ghcr.io/${owner_lc}/repopilot-sandbox" in workflow
    assert "push: ${{ startsWith(github.ref, 'refs/tags/') || (github.event_name == 'workflow_dispatch' && inputs.publish_images == true) }}" in workflow
    assert "release-images-${{ github.run_id }}" in workflow
    assert "steps.api-build.outputs.digest" in workflow
