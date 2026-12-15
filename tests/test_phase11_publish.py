from __future__ import annotations

from pathlib import Path

import yaml


WORKSPACE = Path(__file__).resolve().parents[1]


def test_phase11_workflows_parse_and_use_no_local_windows_paths():
    workflows = [
        WORKSPACE / ".github" / "workflows" / "ote.yml",
        WORKSPACE / ".github" / "workflow-templates" / "ote-integration.yml",
        WORKSPACE / ".github" / "workflow-templates" / "application-deployment-ote.yml",
    ]
    for workflow in workflows:
        assert workflow.is_file()
        assert isinstance(
            yaml.safe_load(workflow.read_text(encoding="utf-8")),
            dict,
        )
        text = workflow.read_text(encoding="utf-8")
        assert "C:\\\\Users" not in text
        assert "mvn.CMD" not in text


def test_application_dispatch_requires_successful_deployment_status():
    text = (
        WORKSPACE
        / ".github"
        / "workflow-templates"
        / "application-deployment-ote.yml"
    ).read_text(encoding="utf-8")
    assert "deployment_status:" in text
    assert "github.event.deployment_status.state == 'success'" in text
    assert "github.event.deployment.sha" in text
    assert "github.sha" not in text


def test_active_ote_workflow_is_manual_or_dispatch_only():
    text = (
        WORKSPACE / ".github" / "workflows" / "ote.yml"
    ).read_text(encoding="utf-8")
    assert "workflow_dispatch:" in text
    assert "repository_dispatch:" in text
    assert "ote_application_push" in text
    assert "timeout-minutes: 60" in text
    assert "actions/setup-python@" in text
    assert "actions/setup-java@" in text


def test_publish_exclusions_cover_generated_and_sensitive_artifacts():
    ignore = (WORKSPACE / ".gitignore").read_text(encoding="utf-8")
    for pattern in (
        ".reference/",
        ".env",
        "*.sqlite3",
        "ote-reports/",
        "phase*-validation/",
        "test_inventory.json",
    ):
        assert pattern in ignore
    env_example = (WORKSPACE / ".env.example").read_text(encoding="utf-8")
    assert "OTE_LLM_API_KEY=" in env_example
    assert "OTE_SMTP_PASSWORD=" in env_example


def test_phase11_documentation_is_present():
    docs = [
        WORKSPACE / "docs" / "GITHUB_SETUP.md",
        WORKSPACE / "docs" / "GITHUB_SECRETS.md",
        WORKSPACE / "docs" / "GITHUB_WORKFLOW_GUIDE.md",
        WORKSPACE / "docs" / "PRODUCTION_READINESS.md",
    ]
    assert all(path.is_file() for path in docs)
