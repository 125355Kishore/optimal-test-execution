from __future__ import annotations

import os
from pathlib import Path

from ote.errors import OTEError
from ote.integration.inputs import (
    VALID_ENVIRONMENTS,
    VALID_MODES,
    parse_github_repository_url,
    validate_github_credentials,
    validate_test_application_url,
)
from ote.repositories.revision import FULL_SHA_PATTERN


def _parse_boolean(environment: dict[str, str], key: str, default: str) -> bool:
    value = environment.get(key, default).casefold()
    if value not in {"true", "false"}:
        raise OTEError(f"Workflow input {key} must be true or false.")
    return value == "true"


def validate_workflow_environment(environment: dict[str, str]) -> dict[str, str]:
    app_identity, app_slug = parse_github_repository_url(
        environment.get("OTE_APPLICATION_REPOSITORY_URL", "")
    )
    automation_identity, automation_slug = parse_github_repository_url(
        environment.get("OTE_AUTOMATION_REPOSITORY_URL", "")
    )
    app_commit = environment.get("OTE_APPLICATION_COMMIT", "")
    automation_commit = environment.get("OTE_AUTOMATION_COMMIT", "")
    baseline_commit = environment.get("OTE_BASELINE_COMMIT", "")
    if not FULL_SHA_PATTERN.fullmatch(app_commit):
        raise OTEError("Application commit must be a full Git commit SHA.")
    if not FULL_SHA_PATTERN.fullmatch(automation_commit):
        raise OTEError("Automation commit must be a full Git commit SHA.")
    if baseline_commit and not FULL_SHA_PATTERN.fullmatch(baseline_commit):
        raise OTEError("Baseline commit must be a full Git SHA.")
    if not baseline_commit:
        baseline_commit = app_commit
    deployment_environment = environment.get(
        "OTE_DEPLOYMENT_ENVIRONMENT", ""
    ).casefold()
    if deployment_environment not in VALID_ENVIRONMENTS:
        raise OTEError("Unsupported deployment environment.")
    requested_mode = environment.get("OTE_REQUESTED_MODE", "").upper()
    if requested_mode not in VALID_MODES:
        raise OTEError("Unsupported requested execution mode.")

    dry_run = _parse_boolean(environment, "OTE_DRY_RUN", "true")
    authorize_execution = _parse_boolean(
        environment, "OTE_AUTHORIZE_EXECUTION", "false"
    )
    update_baseline = _parse_boolean(
        environment, "OTE_UPDATE_BASELINE", "false"
    )
    enable_llm = _parse_boolean(environment, "OTE_ENABLE_LLM", "false")
    if not dry_run and not authorize_execution:
        raise OTEError("Workflow execution requires explicit authorization.")
    coverage_app_url = environment.get("COVERAGE_APP_URL", "").strip()
    if not dry_run:
        if not coverage_app_url:
            raise OTEError(
                "Authorized execution requires COVERAGE_APP_URL for the test environment."
            )
        validate_test_application_url(coverage_app_url, allow_local_http=False)
    elif coverage_app_url:
        validate_test_application_url(coverage_app_url)
    if (
        not dry_run
        and deployment_environment == "production"
        and environment.get("OTE_PRODUCTION_EXECUTION_APPROVED") != "1"
    ):
        raise OTEError("Production execution requires protected-environment approval.")
    validate_github_credentials(
        private_repositories=environment.get(
            "OTE_REPOSITORIES_PUBLIC", "false"
        ).casefold() != "true",
        cross_repository_read_token=environment.get(
            "OTE_CROSS_REPO_READ_TOKEN"
        ),
        update_baseline=update_baseline and not dry_run,
        baseline_write_token=environment.get("OTE_BASELINE_WRITE_TOKEN"),
    )
    if enable_llm:
        if environment.get("OTE_ALLOW_LLM_CALLS") != "1":
            raise OTEError("LLM use requires OTE_ALLOW_LLM_CALLS=1.")
        provider = environment.get("OTE_LLM_PROVIDER", "").strip().lower()
        if provider not in {"azure-openai", "openai-compatible"}:
            raise OTEError("LLM use requires a configured supported provider.")
        if not all(
            environment.get(name, "").strip()
            for name in (
                "OTE_LLM_API_KEY",
                "OTE_LLM_ENDPOINT",
                "OTE_LLM_MODEL",
            )
        ):
            raise OTEError("LLM use requires the configured endpoint, model, and API key.")
        if (
            provider == "azure-openai"
            and not environment.get("OTE_LLM_API_VERSION", "").strip()
        ):
            raise OTEError("Azure OpenAI requires OTE_LLM_API_VERSION.")

    return {
        "application_identity": app_identity,
        "application_repository": app_slug,
        "application_commit": app_commit.lower(),
        "baseline_commit": baseline_commit.lower(),
        "automation_identity": automation_identity,
        "automation_repository": automation_slug,
        "automation_commit": automation_commit.lower(),
        "deployment_environment": deployment_environment,
        "requested_mode": requested_mode,
        "dry_run": str(dry_run).lower(),
        "authorize_execution": str(authorize_execution).lower(),
        "update_baseline": str(update_baseline).lower(),
        "coverage_app_url": coverage_app_url,
    }


def write_github_outputs(outputs: dict[str, str], destination: str | None) -> None:
    if not destination:
        raise OTEError("GITHUB_OUTPUT is unavailable; workflow outputs cannot be written.")
    path = Path(destination)
    with path.open("a", encoding="utf-8", newline="\n") as output:
        for key, value in outputs.items():
            if "\n" in key or "\n" in value or "\r" in value:
                raise OTEError("Invalid multiline value in validated workflow output.")
            output.write(f"{key}={value}\n")


def main() -> int:
    try:
        outputs = validate_workflow_environment(dict(os.environ))
        write_github_outputs(outputs, os.environ.get("GITHUB_OUTPUT"))
    except OTEError as exc:
        print(f"::error::{exc}")
        return 2
    print("Workflow inputs and required credentials validated.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
