from __future__ import annotations

import json
from pathlib import Path

import pytest

from ote.errors import OTEError
from ote.integration import orchestrator
from ote.integration.github_reports import build_github_report_bundle
from ote.integration.inputs import IntegrationRequest, validate_request
from ote.integration.orchestrator import OTEIntegrationOrchestrator
from ote.integration.workflow import validate_workflow_environment
from ote.repositories.revision import GitRevisionValidator
from ote.selection.engine import TestSelectionEngine as SelectionEngine
from tests.git_helper import git_executable


APP_SHA = "a" * 40
AUTO_SHA = "b" * 40
APP_URL = "https://github.com/example/application"
AUTO_URL = "https://github.com/example/automation"


def workflow_environment(**overrides: str) -> dict[str, str]:
    environment = {
        "OTE_APPLICATION_REPOSITORY_URL": APP_URL,
        "OTE_APPLICATION_COMMIT": APP_SHA,
        "OTE_AUTOMATION_REPOSITORY_URL": AUTO_URL,
        "OTE_AUTOMATION_COMMIT": AUTO_SHA,
        "OTE_DEPLOYMENT_ENVIRONMENT": "staging",
        "OTE_REQUESTED_MODE": "OPTIMAL",
        "OTE_DRY_RUN": "false",
        "OTE_AUTHORIZE_EXECUTION": "true",
        "OTE_REPOSITORIES_PUBLIC": "true",
    }
    environment.update(overrides)
    return environment


def test_authorized_execution_requires_valid_test_environment_url():
    with pytest.raises(OTEError, match="COVERAGE_APP_URL"):
        validate_workflow_environment(workflow_environment())
    with pytest.raises(OTEError, match="COVERAGE_APP_URL"):
        validate_workflow_environment(
            workflow_environment(COVERAGE_APP_URL="http://remote.test/")
        )
    result = validate_workflow_environment(
        workflow_environment(COVERAGE_APP_URL="https://staging.example.test/")
    )
    assert result["coverage_app_url"] == "https://staging.example.test/"


def test_direct_execution_validation_requires_real_test_url(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    request = IntegrationRequest(
        application_repository=tmp_path,
        application_repository_url=APP_URL,
        application_commit=APP_SHA,
        automation_repository=tmp_path,
        automation_repository_url=AUTO_URL,
        automation_commit=AUTO_SHA,
        deployment_environment="staging",
        execute=True,
        authorize_execution=True,
    )
    monkeypatch.delenv("COVERAGE_APP_URL", raising=False)
    with pytest.raises(OTEError, match="COVERAGE_APP_URL"):
        validate_request(request)
    monkeypatch.setenv("COVERAGE_APP_URL", "https://staging.example.test/")
    validate_request(request)
    monkeypatch.setenv("COVERAGE_APP_URL", "http://localhost:3000/")
    validate_request(request)


def test_integration_request_accepts_shadow_mode(tmp_path: Path):
    request = IntegrationRequest(
        application_repository=tmp_path,
        application_repository_url=APP_URL,
        application_commit=APP_SHA,
        automation_repository=tmp_path,
        automation_repository_url=AUTO_URL,
        automation_commit=AUTO_SHA,
        deployment_environment="development",
        requested_mode="SHADOW",
    )
    validate_request(request)


def test_workflow_execution_rejects_runner_localhost_target():
    with pytest.raises(OTEError, match="COVERAGE_APP_URL"):
        validate_workflow_environment(
            workflow_environment(COVERAGE_APP_URL="http://localhost:3000/")
        )


def test_report_bundle_writes_stable_files_and_preserves_execution_results(
    tmp_path: Path,
):
    directory = tmp_path / "reports"
    directory.mkdir()
    manifest = {
        "requested_mode": "OPTIMAL",
        "effective_mode": "FULL",
        "total_scenarios": 8,
        "selected_scenarios": ["scenario-1", "scenario-2"],
        "excluded_scenarios": [
            "scenario-3",
            "scenario-4",
            "scenario-5",
            "scenario-6",
            "scenario-7",
            "scenario-8",
        ],
        "fallback_reasons": ["shared configuration"],
    }
    execution = {
        "execution_status": "NOT_EXECUTED",
        "effective_mode": "SHADOW",
        "total_scenarios": 8,
        "selected_scenarios": 8,
        "executed_scenarios": 0,
        "passed": 0,
        "failed": 0,
        "errors": 0,
        "skipped": 0,
        "not_executed": 8,
        "not_selected": 6,
        "duration_ms": 125,
    }
    manifest_path = directory / "manifest-source.json"
    execution_path = directory / "execution-source.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    execution_path.write_text(json.dumps(execution), encoding="utf-8")
    integration_path = directory / "ote-integration-report-test.json"
    integration_path.write_text(
        json.dumps(
            {
                "integration_id": "integration-test",
                "deployment_environment": "staging",
                "reports": {
                    "execution_manifest": str(manifest_path),
                    "execution_report": str(execution_path),
                },
                "baseline_update": {"status": "not_advanced"},
                "email_notification": {"status": "prepared_only", "sent": False},
            }
        ),
        encoding="utf-8",
    )

    summary = build_github_report_bundle(
        directory,
        github_run_url="https://github.com/example/ote/actions/runs/123",
        pipeline_status="success",
    )

    assert summary["report_status"] == "COMPLETE"
    assert summary["effective_mode"] == "SHADOW"
    assert summary["selected_scenarios"] == 2
    assert summary["execution_selected_scenarios"] == 8
    assert summary["excluded_scenarios"] == 6
    assert summary["not_selected"] == 6
    assert summary["execution_duration_ms"] == 125
    assert summary["fallback_reasons"] == ["shared configuration"]
    assert summary["execution_status"] == "NOT_EXECUTED"
    assert summary["executed_scenarios"] == 0
    assert summary["github_actions_run_url"].endswith("/123")
    assert (directory / "execution_manifest.json").is_file()
    assert (directory / "execution_report.json").is_file()
    assert (directory / "test_results_summary.json").is_file()


def test_missing_integration_report_is_explicit_not_success(tmp_path: Path):
    summary = build_github_report_bundle(tmp_path, pipeline_status="failure")
    assert summary["report_status"] == "REPORT_MISSING"
    assert summary["pipeline_status"] == "failure"
    assert summary["errors"]


def test_report_bundle_rejects_referenced_files_outside_report_directory(
    tmp_path: Path,
):
    report_dir = tmp_path / "reports"
    report_dir.mkdir()
    outside = tmp_path / "outside.json"
    outside.write_text("{}", encoding="utf-8")
    (report_dir / "ote-integration-report-x.json").write_text(
        json.dumps(
            {
                "reports": {
                    "execution_manifest": str(outside),
                    "execution_report": str(outside),
                }
            }
        ),
        encoding="utf-8",
    )

    summary = build_github_report_bundle(report_dir)
    assert summary["report_status"] == "REPORT_INCOMPLETE"
    assert len(summary["report_errors"]) == 2


def test_email_failure_is_explicit_and_never_reported_as_sent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    request = IntegrationRequest(
        application_repository=tmp_path,
        application_repository_url=APP_URL,
        application_commit=APP_SHA,
        automation_repository=tmp_path,
        automation_repository_url=AUTO_URL,
        automation_commit=AUTO_SHA,
        deployment_environment="staging",
        authorize_email=True,
    )
    monkeypatch.setenv("OTE_AUTHORIZE_EMAIL", "1")
    monkeypatch.setenv("OTE_SMTP_PORT", "587")

    def fail_delivery(*args, **kwargs):
        raise OTEError("smtp not configured")

    monkeypatch.setattr(orchestrator, "send_email_payload", fail_delivery)
    result = OTEIntegrationOrchestrator(request)._email_notification(
        {"execution_status": "COMPLETED"}, {"summary": {}}
    )
    assert result["status"] == "failed"
    assert result["sent"] is False
    assert "OTEError" in result["reason"]


def test_revision_validator_reports_baseline_ancestry(tmp_path: Path):
    git = git_executable()
    repository = tmp_path / "application"
    repository.mkdir()

    def run(*args: str) -> str:
        import subprocess

        result = subprocess.run(
            [git, *args],
            cwd=repository,
            capture_output=True,
            text=True,
            check=True,
            shell=False,
        )
        return result.stdout.strip()

    run("init")
    run("config", "user.name", "OTE Test")
    run("config", "user.email", "ote@example.invalid")
    (repository / "app.txt").write_text("baseline\n", encoding="utf-8")
    run("add", "app.txt")
    run("commit", "-m", "baseline")
    baseline = run("rev-parse", "HEAD")
    run("remote", "add", "origin", "https://github.com/example/application.git")
    (repository / "app.txt").write_text("head\n", encoding="utf-8")
    run("commit", "-am", "head")
    head = run("rev-parse", "HEAD")

    result = GitRevisionValidator(git).validate(
        repository,
        head,
        expected_identity=APP_URL,
        baseline_commit=baseline,
    )
    assert result["baseline_available"] is True
    assert result["baseline_is_ancestor"] is True


def test_revision_validator_marks_rollback_baseline_as_non_ancestor(
    tmp_path: Path,
):
    import subprocess

    git = git_executable()
    repository = tmp_path / "application"
    repository.mkdir()

    def run(*args: str) -> str:
        result = subprocess.run(
            [git, *args],
            cwd=repository,
            capture_output=True,
            text=True,
            check=True,
            shell=False,
        )
        return result.stdout.strip()

    run("init")
    run("config", "user.name", "OTE Test")
    run("config", "user.email", "ote@example.invalid")
    (repository / "app.txt").write_text("baseline\n", encoding="utf-8")
    run("add", "app.txt")
    run("commit", "-m", "baseline")
    baseline = run("rev-parse", "HEAD")
    run("remote", "add", "origin", "https://github.com/example/application.git")
    (repository / "app.txt").write_text("forward\n", encoding="utf-8")
    run("commit", "-am", "forward")
    previous_head = run("rev-parse", "HEAD")
    run("checkout", "-b", "rollback", baseline)
    (repository / "other.txt").write_text("divergent\n", encoding="utf-8")
    run("add", "other.txt")
    run("commit", "-m", "divergent rollback")
    rollback_head = run("rev-parse", "HEAD")

    result = GitRevisionValidator(git).validate(
        repository,
        rollback_head,
        expected_identity=APP_URL,
        baseline_commit=previous_head,
    )
    assert result["baseline_is_ancestor"] is False


def test_selection_forces_full_when_baseline_is_divergent():
    inventory = {
        "repository_commit": AUTO_SHA,
        "tests": [
            {
                "test_name": "scenario",
                "test_file": "features/suite.feature",
                "execution_identifier": "features/suite.feature::scenario (line 1)",
                "source_line": 1,
                "tags": [],
            }
        ],
    }
    manifest = SelectionEngine("app", "automation").select(
        {
            "baseline_commit": "c" * 40,
            "target_commit": APP_SHA,
            "changed_files": [
                {"path": "src/app.py", "change_type": "modified"}
            ],
            "analysis_status": "completed",
        },
        inventory,
        {
            "application_commit": APP_SHA,
            "automation_commit": AUTO_SHA,
            "scenario_mappings": [],
            "impact_analysis_status": "completed",
            "unresolved_dependencies": [],
        },
        safety_fallback_reasons=[
            "Baseline is not an ancestor of the pinned application revision."
        ],
    )
    assert manifest["effective_mode"] == "FULL"
    assert manifest["selected_scenarios"] == [
        "features/suite.feature::scenario (line 1)"
    ]
    assert any("not an ancestor" in item for item in manifest["fallback_reasons"])
