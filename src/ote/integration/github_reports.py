from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path

from ote.errors import OTEError


def _read_report(path: Path) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise OTEError(f"OTE report is unavailable or invalid: {path.name}.") from exc
    if not isinstance(value, dict):
        raise OTEError(f"OTE report must contain a JSON object: {path.name}.")
    return value


def build_github_report_bundle(
    report_directory: str | Path,
    *,
    github_run_url: str = "",
    pipeline_status: str = "unknown",
) -> dict:
    directory = Path(report_directory).expanduser().resolve()
    directory.mkdir(parents=True, exist_ok=True)
    integration_reports = sorted(
        directory.glob("ote-integration-report-*.json"),
        key=lambda item: item.stat().st_mtime_ns,
        reverse=True,
    )
    summary_path = directory / "test_results_summary.json"
    if not integration_reports:
        summary = {
            "schema_version": "1.0",
            "report_status": "REPORT_MISSING",
            "pipeline_status": pipeline_status,
            "github_actions_run_url": github_run_url or None,
            "errors": ["OTE integration report was not generated."],
        }
        summary_path.write_text(
            json.dumps(summary, indent=2) + "\n", encoding="utf-8"
        )
        return summary

    integration = _read_report(integration_reports[0])
    reports = integration.get("reports")
    if not isinstance(reports, dict):
        raise OTEError("OTE integration report does not include report paths.")
    copied: dict[str, dict] = {}
    errors = []
    for key, filename in (
        ("execution_manifest", "execution_manifest.json"),
        ("execution_report", "execution_report.json"),
    ):
        raw_path = reports.get(key)
        if not isinstance(raw_path, str) or not raw_path:
            errors.append(f"{key} path is missing from the integration report.")
            continue
        source = Path(raw_path).expanduser().resolve()
        if not source.is_relative_to(directory) or not source.is_file():
            errors.append(f"{key} is missing or outside the report directory.")
            continue
        payload = _read_report(source)
        destination = directory / filename
        shutil.copyfile(source, destination)
        copied[key] = payload

    execution = copied.get("execution_report", {})
    manifest = copied.get("execution_manifest", {})
    execution_errors = execution.get("errors")
    summary = {
        "schema_version": "1.0",
        "report_status": "COMPLETE" if not errors else "REPORT_INCOMPLETE",
        "pipeline_status": pipeline_status,
        "github_actions_run_url": github_run_url or None,
        "integration_id": integration.get("integration_id"),
        "deployment_environment": integration.get("deployment_environment"),
        "deployment_id": integration.get("deployment_id"),
        "application_commit": execution.get(
            "application_commit",
            (integration.get("application_revision") or {}).get("head"),
        ),
        "application_revision": integration.get("application_revision"),
        "automation_revision": integration.get("automation_revision"),
        "requested_mode": manifest.get("requested_mode"),
        "effective_mode": execution.get(
            "effective_mode", manifest.get("effective_mode")
        ),
        "total_scenarios": execution.get("total_scenarios"),
        "selected_scenarios": len(manifest.get("selected_scenarios", [])),
        "excluded_scenarios": len(manifest.get("excluded_scenarios", [])),
        "execution_selected_scenarios": execution.get("selected_scenarios"),
        "executed_scenarios": execution.get("executed_scenarios"),
        "passed": execution.get("passed"),
        "failed": execution.get("failed"),
        "errors": execution_errors,
        "skipped": execution.get("skipped"),
        "not_executed": execution.get("not_executed"),
        "not_selected": execution.get("not_selected"),
        "execution_duration_ms": execution.get("duration_ms"),
        "execution_status": execution.get("execution_status"),
        "selection_reasons": manifest.get("selection_reasons", {}),
        "fallback_reasons": manifest.get("fallback_reasons", []),
        "baseline_update": integration.get("baseline_update"),
        "email_notification": integration.get("email_notification"),
        "report_errors": errors,
    }
    summary_path.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    return summary


def main() -> int:
    parser = argparse.ArgumentParser(description="Bundle OTE GitHub Actions reports.")
    parser.add_argument("--report-dir", required=True)
    parser.add_argument("--github-run-url", default="")
    parser.add_argument("--pipeline-status", default="unknown")
    args = parser.parse_args()
    try:
        summary = build_github_report_bundle(
            args.report_dir,
            github_run_url=args.github_run_url,
            pipeline_status=args.pipeline_status,
        )
    except OTEError as exc:
        print(f"::error::{exc}", file=sys.stderr)
        return 2
    print(f"OTE report bundle status: {summary['report_status']}")
    if summary["report_status"] != "COMPLETE":
        for error in summary.get("report_errors", summary.get("errors", [])):
            print(f"::error::{error}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
