from __future__ import annotations

import hashlib
import re
import smtplib
from email.message import EmailMessage
from typing import Callable

from ote.errors import OTEError
from ote.integration.inputs import parse_github_repository_url
from ote.repositories.revision import FULL_SHA_PATTERN


def validate_deployment_payload(payload: dict) -> dict:
    required = (
        "deployment_id",
        "application_repository_url",
        "application_commit",
        "automation_repository_url",
        "automation_commit",
        "deployment_environment",
        "requested_execution_mode",
    )
    missing = [field for field in required if not payload.get(field)]
    if missing:
        raise OTEError(
            "Deployment dispatch is missing required fields: " + ", ".join(missing)
        )
    deployment_id = str(payload["deployment_id"])
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}", deployment_id):
        raise OTEError("Deployment ID contains unsupported characters.")
    parse_github_repository_url(str(payload["application_repository_url"]))
    parse_github_repository_url(str(payload["automation_repository_url"]))
    if not FULL_SHA_PATTERN.fullmatch(str(payload["application_commit"])):
        raise OTEError("Deployment payload application commit must be a full SHA.")
    if not FULL_SHA_PATTERN.fullmatch(str(payload["automation_commit"])):
        raise OTEError("Deployment payload automation commit must be a full SHA.")
    environment = str(payload["deployment_environment"]).casefold()
    if environment not in {"development", "staging", "production"}:
        raise OTEError("Deployment payload contains an unsupported environment.")
    mode = str(payload["requested_execution_mode"]).upper()
    if mode not in {"OPTIMAL", "EXTENDED", "FULL", "SHADOW"}:
        raise OTEError("Deployment payload contains an unsupported execution mode.")
    if payload.get("baseline_commit") and not FULL_SHA_PATTERN.fullmatch(
        str(payload["baseline_commit"])
    ):
        raise OTEError("Deployment payload baseline commit must be a full SHA.")

    normalized = {
        "deployment_id": deployment_id,
        "application_repository_url": str(payload["application_repository_url"]),
        "application_commit": str(payload["application_commit"]).lower(),
        "automation_repository_url": str(payload["automation_repository_url"]),
        "automation_commit": str(payload["automation_commit"]).lower(),
        "deployment_environment": environment,
        "requested_execution_mode": mode,
    }
    if payload.get("baseline_commit"):
        normalized["baseline_commit"] = str(payload["baseline_commit"]).lower()
    if payload.get("deployment_url"):
        normalized["deployment_url"] = str(payload["deployment_url"])
    if payload.get("execution_id"):
        normalized["execution_id"] = str(payload["execution_id"])
    return normalized


def deployment_deduplication_key(payload: dict) -> str:
    normalized = validate_deployment_payload(payload)
    source = "|".join(
        (
            normalized["deployment_id"],
            normalized["application_repository_url"],
            normalized["application_commit"],
            normalized["deployment_environment"],
        )
    )
    return hashlib.sha256(source.encode("utf-8")).hexdigest()


def build_repository_dispatch_payload(payload: dict) -> dict:
    normalized = validate_deployment_payload(payload)
    normalized["ote_execution_id"] = normalized.get(
        "execution_id",
        normalized["deployment_id"],
    )
    normalized["deduplication_key"] = deployment_deduplication_key(normalized)
    return normalized


def build_email_payload(report: dict) -> dict:
    summary = report.get("summary", {})
    return {
        "application_commit": summary.get("application_commit"),
        "deployment_environment": report.get("deployment_environment"),
        "deployment_url": report.get("deployment_url"),
        "github_actions_run_url": report.get("github_actions_run_url"),
        "requested_mode": summary.get("requested_mode"),
        "effective_mode": summary.get("effective_mode"),
        "total_scenarios": summary.get("total_scenarios"),
        "selected_scenarios": summary.get("selected_scenarios"),
        "executed_scenarios": summary.get(
            "executed_scenarios",
            summary.get("passed", 0) + summary.get("failed", 0)
            + summary.get("errors", 0) + summary.get("skipped", 0),
        ),
        "passed": summary.get("passed", 0),
        "failed": summary.get("failed", 0),
        "errors": summary.get("errors", 0),
        "skipped": summary.get("skipped", 0),
        "not_selected": summary.get("not_selected", 0),
        "not_executed": summary.get("not_executed", 0),
        "execution_duration_ms": summary.get("execution_duration_ms"),
        "execution_status": summary.get("execution_status"),
        "selection_reasons": summary.get("selection_reasons", {}),
        "fallback_reasons": summary.get("fallback_reasons", []),
    }


def build_email_message(report: dict) -> EmailMessage:
    payload = build_email_payload(report)
    subject = (
        f"OTE {payload['deployment_environment']} "
        f"{payload['execution_status']} - {payload['application_commit']}"
    )
    body_lines = [
        f"{key}: {value}"
        for key, value in payload.items()
    ]
    message = EmailMessage()
    message["Subject"] = subject
    message.set_content("\n".join(body_lines))
    return message


def send_email_payload(
    report: dict,
    *,
    authorized: bool,
    smtp_host: str,
    smtp_port: int,
    smtp_username: str,
    smtp_password: str,
    sender: str,
    recipients: list[str],
    smtp_factory: Callable[..., smtplib.SMTP] = smtplib.SMTP,
) -> dict:
    if not authorized:
        return {"status": "prepared_only", "sent": False, "reason": "email not authorized"}
    if not all((smtp_host, smtp_port, smtp_username, smtp_password, sender, recipients)):
        raise OTEError("Email delivery requires complete SMTP configuration.")
    message = build_email_message(report)
    message["From"] = sender
    message["To"] = ", ".join(recipients)
    with smtp_factory(smtp_host, smtp_port, timeout=30) as smtp:
        smtp.starttls()
        smtp.login(smtp_username, smtp_password)
        smtp.send_message(message)
    return {
        "status": "sent",
        "sent": True,
        "recipients": recipients,
    }
