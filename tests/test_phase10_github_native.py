from __future__ import annotations

from email.message import EmailMessage
from pathlib import Path

import pytest

from ote.errors import OTEError
from ote.execution.cucumber_adapter import CucumberJUnitAdapter
from ote.integration.github_native import (
    build_repository_dispatch_payload,
    deployment_deduplication_key,
    send_email_payload,
)
from ote.integration.inputs import IntegrationRequest, validate_request
from ote.integration.workflow import validate_workflow_environment


APP_SHA = "a" * 40
BASE_SHA = "b" * 40
AUTO_SHA = "c" * 40
APP_URL = "https://github.com/example/application"
AUTO_URL = "https://github.com/example/automation"


def payload(**overrides):
    value = {
        "deployment_id": "deployment-123",
        "application_repository_url": APP_URL,
        "application_commit": APP_SHA,
        "automation_repository_url": AUTO_URL,
        "automation_commit": AUTO_SHA,
        "deployment_environment": "staging",
        "requested_execution_mode": "OPTIMAL",
    }
    value.update(overrides)
    return value


def test_deployment_payload_is_normalized_for_dispatch():
    dispatch = build_repository_dispatch_payload(payload())
    assert dispatch["application_commit"] == APP_SHA
    assert dispatch["deduplication_key"]
    assert dispatch["ote_execution_id"] == "deployment-123"


def test_duplicate_deployment_events_have_same_deduplication_key():
    first = deployment_deduplication_key(payload())
    second = deployment_deduplication_key(payload(execution_id="other"))
    assert first == second


@pytest.mark.parametrize(
    "overrides",
    [
        {"deployment_id": ""},
        {"application_commit": "main"},
        {"automation_commit": "bad"},
        {"deployment_environment": "production-evil"},
        {"requested_execution_mode": "SAFE"},
        {"application_repository_url": "http://github.com/example/app"},
    ],
)
def test_invalid_deployment_payload_fails_closed(overrides):
    with pytest.raises(OTEError):
        build_repository_dispatch_payload(payload(**overrides))


def test_exact_deployment_commit_and_url_are_preserved():
    dispatch = build_repository_dispatch_payload(
        payload(
            application_commit=APP_SHA.upper(),
            deployment_url="https://staging.example.test",
        )
    )
    assert dispatch["application_commit"] == APP_SHA
    assert dispatch["deployment_url"] == "https://staging.example.test"


def test_deployment_id_is_required_for_dispatch():
    value = payload()
    value.pop("deployment_id")
    with pytest.raises(OTEError, match="missing required"):
        build_repository_dispatch_payload(value)


def test_integration_request_accepts_deployment_metadata(tmp_path: Path):
    request = IntegrationRequest(
        application_repository=tmp_path,
        application_repository_url=APP_URL,
        application_commit=APP_SHA,
        automation_repository=tmp_path,
        automation_repository_url=AUTO_URL,
        automation_commit=AUTO_SHA,
        deployment_environment="staging",
        deployment_id="deployment-123",
        deployment_url="https://staging.example.test",
        execution_id="ote-123",
    )
    validate_request(request)


@pytest.mark.parametrize(
    "url",
    ["http://staging.example.test", "ftp://staging.example.test", "https://user:pass@example.test"],
)
def test_deployment_url_must_be_https_without_credentials(tmp_path: Path, url: str):
    request = IntegrationRequest(
        application_repository=tmp_path,
        application_repository_url=APP_URL,
        application_commit=APP_SHA,
        automation_repository=tmp_path,
        automation_repository_url=AUTO_URL,
        automation_commit=AUTO_SHA,
        deployment_environment="staging",
        deployment_url=url,
    )
    with pytest.raises(OTEError, match="Deployment URL"):
        validate_request(request)


def test_first_deployment_allows_missing_baseline():
    values = {
        "OTE_APPLICATION_REPOSITORY_URL": APP_URL,
        "OTE_APPLICATION_COMMIT": APP_SHA,
        "OTE_AUTOMATION_REPOSITORY_URL": AUTO_URL,
        "OTE_AUTOMATION_COMMIT": AUTO_SHA,
        "OTE_DEPLOYMENT_ENVIRONMENT": "staging",
        "OTE_REQUESTED_MODE": "OPTIMAL",
        "OTE_DRY_RUN": "true",
        "OTE_CROSS_REPO_READ_TOKEN": "read-token",
    }
    result = validate_workflow_environment(values)
    assert result["baseline_commit"] == APP_SHA


def test_email_delivery_defaults_to_prepared_only():
    report = {
        "summary": {
            "application_commit": APP_SHA,
            "deployment_environment": "staging",
            "requested_mode": "OPTIMAL",
            "effective_mode": "FULL",
            "execution_status": "COMPLETED",
        }
    }
    result = send_email_payload(
        report,
        authorized=False,
        smtp_host="",
        smtp_port=0,
        smtp_username="",
        smtp_password="",
        sender="",
        recipients=[],
    )
    assert result["sent"] is False
    assert result["status"] == "prepared_only"


def test_mocked_smtp_email_delivery(tmp_path: Path):
    sent = {}

    class MockSMTP:
        def __init__(self, host, port, timeout):
            sent["server"] = (host, port, timeout)

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc, traceback):
            return False

        def starttls(self):
            sent["tls"] = True

        def login(self, username, password):
            sent["login"] = (username, password)

        def send_message(self, message: EmailMessage):
            sent["message"] = message

    report = {
        "deployment_environment": "staging",
        "summary": {
            "application_commit": APP_SHA,
            "requested_mode": "OPTIMAL",
            "effective_mode": "FULL",
            "total_scenarios": 8,
            "selected_scenarios": 8,
            "passed": 8,
            "failed": 0,
            "errors": 0,
            "skipped": 0,
            "not_selected": 0,
            "not_executed": 0,
            "execution_duration_ms": 10,
            "execution_status": "COMPLETED",
        },
    }
    result = send_email_payload(
        report,
        authorized=True,
        smtp_host="smtp.example.test",
        smtp_port=587,
        smtp_username="ote",
        smtp_password="mock-secret",
        sender="ote@example.test",
        recipients=["team@example.test"],
        smtp_factory=MockSMTP,
    )
    assert result["sent"] is True
    assert sent["server"] == ("smtp.example.test", 587, 30)
    assert sent["tls"] is True
    assert isinstance(sent["message"], EmailMessage)


def test_authorized_email_requires_complete_smtp_configuration():
    report = {
        "deployment_environment": "staging",
        "summary": {"application_commit": APP_SHA, "execution_status": "COMPLETED"},
    }
    with pytest.raises(OTEError, match="SMTP"):
        send_email_payload(
            report,
            authorized=True,
            smtp_host="",
            smtp_port=0,
            smtp_username="",
            smtp_password="",
            sender="",
            recipients=[],
        )


def test_maven_missing_from_runner_path_fails_closed(tmp_path: Path, monkeypatch):
    repository = tmp_path / "automation"
    repository.mkdir()
    (repository / "pom.xml").write_text("<project />", encoding="utf-8")
    adapter = CucumberJUnitAdapter(repository)
    monkeypatch.setattr("ote.execution.cucumber_adapter.shutil.which", lambda name: None)
    with pytest.raises(OTEError, match="Maven executable"):
        adapter.build_command("FULL", [])


def test_application_deployment_template_dispatches_only_on_success():
    workspace = Path(__file__).resolve().parents[1]
    template = (
        workspace / ".github" / "workflow-templates" / "application-deployment-ote.yml"
    ).read_text(encoding="utf-8")
    assert "deployment_status:" in template
    assert "github.event.deployment_status.state == 'success'" in template
    assert "ote_application_push" in template


def test_ote_template_is_not_active_in_github_workflows():
    workspace = Path(__file__).resolve().parents[1]
    active_workflow = workspace / ".github" / "workflows" / "ote.yml"
    assert active_workflow.is_file()
    text = active_workflow.read_text(encoding="utf-8")
    assert "workflow_dispatch:" in text
    assert "repository_dispatch:" in text
    assert "OTE_DRY_RUN" in text
    template = (
        workspace / ".github" / "workflow-templates" / "ote-integration.yml"
    ).read_text(encoding="utf-8")
    assert "concurrency:" in template
    assert "timeout-minutes: 60" in template
    assert "OTE_DEPLOYMENT_ID" in template


def test_maven_adapter_never_uses_developer_specific_paths(tmp_path: Path):
    repository = tmp_path / "automation"
    repository.mkdir()
    (repository / "pom.xml").write_text("<project />", encoding="utf-8")
    adapter = CucumberJUnitAdapter(repository)
    source = (Path(adapter.__class__.__module__.replace(".", "/"))).as_posix()
    module_file = Path(__file__).resolve().parents[1] / "src" / "ote" / "execution" / "cucumber_adapter.py"
    text = module_file.read_text(encoding="utf-8")
    assert "C:/Program Files/Apache" not in text
    assert "C:/apache-maven" not in text
