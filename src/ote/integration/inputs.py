from __future__ import annotations

import math
import os
import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

from ote.errors import OTEError
from ote.repositories.revision import FULL_SHA_PATTERN, canonical_repository_identity


VALID_MODES = {"OPTIMAL", "EXTENDED", "FULL", "SHADOW"}
VALID_ENVIRONMENTS = {"development", "staging", "production"}
REPOSITORY_PART_PATTERN = re.compile(r"^[A-Za-z0-9_.-]+$")


@dataclass(frozen=True)
class IntegrationRequest:
    application_repository: Path
    application_repository_url: str
    application_commit: str
    automation_repository: Path
    automation_repository_url: str
    automation_commit: str
    deployment_environment: str
    baseline_commit: str | None = None
    requested_mode: str = "OPTIMAL"
    execute: bool = False
    authorize_execution: bool = False
    authorize_production: bool = False
    enable_llm: bool = False
    update_baseline: bool = False
    deployment_id: str | None = None
    deployment_url: str | None = None
    execution_id: str | None = None
    authorize_email: bool = False
    timeout_seconds: float = 1800
    report_directory: Path = Path("ote-reports")
    database: Path = Path("ote-test-inventory.sqlite3")


def parse_github_repository_url(value: str) -> tuple[str, str]:
    if not isinstance(value, str) or not value.strip():
        raise OTEError("GitHub repository URL is required.")
    try:
        parsed = urlparse(value.strip())
        port = parsed.port
    except ValueError as exc:
        raise OTEError("Repository URL is malformed.") from exc
    if (
        parsed.scheme != "https"
        or parsed.hostname != "github.com"
        or parsed.username
        or parsed.password
        or port is not None
        or parsed.query
        or parsed.fragment
    ):
        raise OTEError("Repository URL must be an HTTPS GitHub repository URL.")
    parts = parsed.path.strip("/").split("/")
    if len(parts) != 2:
        raise OTEError("Repository URL must identify exactly one GitHub owner/repository.")
    owner, repository = parts
    if repository.lower().endswith(".git"):
        repository = repository[:-4]
    if not REPOSITORY_PART_PATTERN.fullmatch(owner) or not REPOSITORY_PART_PATTERN.fullmatch(repository):
        raise OTEError("Repository URL contains an invalid owner or repository name.")
    identity = canonical_repository_identity(
        f"https://github.com/{owner}/{repository}"
    )
    return identity, f"{owner}/{repository}"


def validate_test_application_url(
    value: str, *, allow_local_http: bool = True
) -> None:
    try:
        parsed = urlparse(value)
        port = parsed.port
    except ValueError as exc:
        raise OTEError("COVERAGE_APP_URL is malformed.") from exc
    local_hosts = {"localhost", "127.0.0.1", "::1"}
    if (
        not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
        or parsed.scheme not in (
            {"https", "http"} if allow_local_http else {"https"}
        )
        or (
            parsed.scheme == "http"
            and (
                not allow_local_http
                or parsed.hostname.casefold() not in local_hosts
            )
        )
        or (port is not None and not 1 <= port <= 65535)
    ):
        raise OTEError(
            "COVERAGE_APP_URL must be HTTPS, or HTTP on localhost, without credentials."
        )


def validate_request(request: IntegrationRequest) -> tuple[str, str]:
    app_identity, _ = parse_github_repository_url(
        request.application_repository_url
    )
    automation_identity, _ = parse_github_repository_url(
        request.automation_repository_url
    )
    if not FULL_SHA_PATTERN.fullmatch(request.application_commit or ""):
        raise OTEError("Application commit must be a full Git commit SHA.")
    if not FULL_SHA_PATTERN.fullmatch(request.automation_commit or ""):
        raise OTEError("Automation commit must be a full Git commit SHA.")
    if request.baseline_commit and not FULL_SHA_PATTERN.fullmatch(
        request.baseline_commit
    ):
        raise OTEError("Baseline commit must be a full Git commit SHA.")
    if request.deployment_id is not None:
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}", request.deployment_id):
            raise OTEError("Deployment ID contains unsupported characters.")
    if request.deployment_url:
        parsed_url = urlparse(request.deployment_url)
        if (
            parsed_url.scheme != "https"
            or not parsed_url.hostname
            or parsed_url.username
            or parsed_url.password
            or parsed_url.query
            or parsed_url.fragment
        ):
            raise OTEError("Deployment URL must be an HTTPS URL without credentials.")
    mode = request.requested_mode.upper()
    if mode not in VALID_MODES:
        raise OTEError(
            "Requested execution mode must be OPTIMAL, EXTENDED, FULL, or SHADOW."
        )
    environment = request.deployment_environment.casefold()
    if environment not in VALID_ENVIRONMENTS:
        raise OTEError(
            "Deployment environment must be development, staging, or production."
        )
    if (
        not math.isfinite(request.timeout_seconds)
        or request.timeout_seconds <= 0
        or request.timeout_seconds > 86400
    ):
        raise OTEError("Execution timeout must be greater than 0 and at most 86400 seconds.")
    if request.execute and not request.authorize_execution:
        raise OTEError("Execution requires the explicit execution authorization flag.")
    if request.execute and environment == "production":
        if not request.authorize_production or os.environ.get(
            "OTE_PRODUCTION_EXECUTION_APPROVED"
        ) != "1":
            raise OTEError(
                "Production execution requires protected-environment approval."
            )
    coverage_app_url = os.environ.get("COVERAGE_APP_URL", "").strip()
    if request.execute and not coverage_app_url:
        raise OTEError(
            "Authorized execution requires COVERAGE_APP_URL for the test environment."
        )
    if coverage_app_url:
        validate_test_application_url(coverage_app_url)
    if request.update_baseline and not request.execute:
        raise OTEError("Baseline updates are permitted only after explicit execution.")
    if request.enable_llm and os.environ.get("OTE_ALLOW_LLM_CALLS") != "1":
        raise OTEError(
            "LLM analysis requires explicit OTE_ALLOW_LLM_CALLS=1 authorization."
        )
    if request.enable_llm:
        llm_provider = os.environ.get("OTE_LLM_PROVIDER", "").strip().lower()
        required_llm_values = (
            os.environ.get("OTE_LLM_API_KEY", "").strip(),
            os.environ.get("OTE_LLM_ENDPOINT", "").strip(),
            os.environ.get("OTE_LLM_MODEL", "").strip(),
        )
        if llm_provider not in {"azure-openai", "openai-compatible"} or not all(
            required_llm_values
        ):
            raise OTEError(
                "LLM analysis requires a supported provider, endpoint, model, "
                "and OTE_LLM_API_KEY configuration."
            )
        if (
            llm_provider == "azure-openai"
            and not os.environ.get("OTE_LLM_API_VERSION", "").strip()
        ):
            raise OTEError("Azure OpenAI requires OTE_LLM_API_VERSION.")
    if request.authorize_email:
        if os.environ.get("OTE_AUTHORIZE_EMAIL") != "1":
            raise OTEError("Email delivery requires OTE_AUTHORIZE_EMAIL=1.")
    return app_identity, automation_identity


def validate_github_credentials(
    *,
    private_repositories: bool,
    cross_repository_read_token: str | None,
    update_baseline: bool,
    baseline_write_token: str | None,
) -> None:
    if private_repositories and not cross_repository_read_token:
        raise OTEError(
            "Private application/automation checkouts require the read-only "
            "OTE_CROSS_REPO_READ_TOKEN secret."
        )
    if update_baseline and not baseline_write_token:
        raise OTEError(
            "Persistent GitHub baseline updates require the scoped "
            "OTE_BASELINE_WRITE_TOKEN secret."
        )
