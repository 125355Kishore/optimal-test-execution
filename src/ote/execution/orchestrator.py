from __future__ import annotations

import json
import math
import re
import subprocess
import uuid
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Callable

from ote.errors import OTEError
from ote.execution.cucumber_adapter import (
    COMMIT_PATTERN,
    CucumberJUnitAdapter,
)
from ote.execution.report_parsers import parse_cucumber_json, parse_junit_xml
from ote.execution.scenario_resolver import CucumberScenarioResolver, ResolvedScenario
from ote.repositories.revision import GitRevisionValidator
from ote.validation.accuracy import compare_shadow_outcomes


MODES = {"OPTIMAL", "EXTENDED", "FULL", "SHADOW"}
MANIFEST_FIELDS = {
    "schema_version",
    "selection_id",
    "requested_mode",
    "effective_mode",
    "application_commit",
    "automation_commit",
    "baseline_commit",
    "total_scenarios",
    "selected_scenarios",
    "excluded_scenarios",
    "selection_reasons",
    "fallback_reasons",
    "analysis_status",
}


class ExecutionOrchestrator:
    def __init__(
        self,
        automation_repository: str | Path,
        application_repository: str | Path | None = None,
        runner: Callable[..., subprocess.CompletedProcess] = subprocess.run,
        application_identity: str | None = None,
    ) -> None:
        self.application_repository = (
            Path(application_repository).expanduser().resolve()
            if application_repository
            else None
        )
        self.adapter = CucumberJUnitAdapter(automation_repository)
        self.runner = runner
        self.application_identity = application_identity

    def load_manifest(self, manifest_path: str | Path) -> dict:
        path = Path(manifest_path).expanduser().resolve()
        if not path.is_file():
            raise OTEError(f"Execution manifest does not exist: {path}")
        try:
            manifest = json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise OTEError(f"Execution manifest is not valid JSON: {exc}") from exc
        if not isinstance(manifest, dict):
            raise OTEError("Execution manifest must be a JSON object.")
        missing = MANIFEST_FIELDS.difference(manifest)
        if missing:
            raise OTEError(
                "Execution manifest is missing required fields: "
                + ", ".join(sorted(missing))
            )
        if manifest["schema_version"] != "1.0":
            raise OTEError(
                f"Unsupported execution manifest schema: {manifest['schema_version']}"
            )
        if manifest["requested_mode"] not in MODES:
            raise OTEError(f"Unsupported requested mode: {manifest['requested_mode']}")
        if manifest["effective_mode"] not in MODES:
            raise OTEError(f"Unsupported effective mode: {manifest['effective_mode']}")
        if not isinstance(manifest["selection_id"], str) or not manifest["selection_id"]:
            raise OTEError("selection_id must be a non-empty string.")
        for field in ("application_commit", "automation_commit", "baseline_commit"):
            value = manifest[field]
            if not isinstance(value, str) or not COMMIT_PATTERN.fullmatch(value):
                raise OTEError(f"Manifest {field} must be a full Git commit SHA.")
        if (
            isinstance(manifest["total_scenarios"], bool)
            or not isinstance(manifest["total_scenarios"], int)
            or manifest["total_scenarios"] < 0
        ):
            raise OTEError("total_scenarios must be a non-negative integer.")
        for field in ("selected_scenarios", "excluded_scenarios"):
            values = manifest[field]
            if not isinstance(values, list) or not all(
                isinstance(item, str)
                or (
                    isinstance(item, dict)
                    and (
                        item.get("stable_id")
                        or (
                            (
                                item.get("feature_file")
                                or item.get("scenario_file")
                                or (
                                    item.get("source_location") or {}
                                ).get("feature_file")
                            )
                            and (item.get("scenario_name") or item.get("name"))
                        )
                    )
                )
                for item in values
            ):
                raise OTEError(
                    f"{field} must contain scenario identifier strings or structured references."
                )
            keys = [self._reference_key(item) for item in values]
            if len(keys) != len(set(keys)):
                raise OTEError(f"Execution manifest contains duplicate {field}.")
        if set(map(self._reference_key, manifest["selected_scenarios"])).intersection(
            map(self._reference_key, manifest["excluded_scenarios"])
        ):
            raise OTEError("A scenario cannot be both selected and excluded.")
        if not isinstance(manifest["selection_reasons"], dict):
            raise OTEError("selection_reasons must be an object.")
        if not isinstance(manifest["fallback_reasons"], list):
            raise OTEError("fallback_reasons must be a list.")
        if manifest["effective_mode"] == "FULL":
            if manifest["excluded_scenarios"]:
                raise OTEError("FULL effective mode cannot contain excluded scenarios.")
            if len(manifest["selected_scenarios"]) != manifest["total_scenarios"]:
                raise OTEError("FULL effective mode must select every discovered scenario.")
        return manifest

    @staticmethod
    def _reference_key(reference: str | dict) -> str:
        return (
            reference
            if isinstance(reference, str)
            else json.dumps(reference, sort_keys=True, separators=(",", ":"))
        )

    def validate(self, manifest: dict) -> dict:
        actual_auto_commit = self.adapter.validate_automation_commit(
            manifest["automation_commit"]
        )
        if self.application_repository is None:
            raise OTEError(
                "Application repository path is required for revision validation."
            )
        expected_app_identity = (
            manifest.get("application_repository_identity")
            or self.application_identity
        )
        if not expected_app_identity:
            raise OTEError(
                "Application repository identity is missing from the manifest; "
                "supply --application-identity."
            )
        app_revision = GitRevisionValidator().validate(
            self.application_repository,
            manifest["application_commit"],
            expected_identity=expected_app_identity,
            baseline_commit=manifest["baseline_commit"],
            require_clean=True,
        )
        actual_app_commit = app_revision["head"]
        self.adapter.validate_environment()

        resolver = CucumberScenarioResolver(
            self.adapter.repository, manifest["automation_commit"]
        )
        discovered = resolver.scenarios
        if len({item.stable_id for item in discovered}) != len(discovered):
            raise OTEError("Automation repository contains duplicate scenario identifiers.")
        if len(discovered) != manifest["total_scenarios"]:
            raise OTEError(
                "Manifest is stale: scenario count differs from the current automation "
                f"repository ({manifest['total_scenarios']} != {len(discovered)})."
            )

        selected = resolver.resolve_many(manifest["selected_scenarios"])
        excluded = resolver.resolve_many(manifest["excluded_scenarios"])
        all_resolved_ids = {item.stable_id for item in [*selected, *excluded]}
        discovered_ids = {item.stable_id for item in discovered}
        if all_resolved_ids != discovered_ids or len(all_resolved_ids) != len(
            manifest["selected_scenarios"] + manifest["excluded_scenarios"]
        ):
            raise OTEError(
                "Manifest scenario identifiers do not match or cover the current "
                "automation suite."
            )

        effective = manifest["effective_mode"]
        execution_mode = "FULL" if effective == "SHADOW" else effective
        current_selected_ids = [item.scenario_id for item in selected]
        command = (
            self.adapter.build_command("FULL", [])
            if execution_mode == "FULL"
            else self.adapter.build_command(
                execution_mode, current_selected_ids
            )
        )
        validation_warnings = [
            "Scenario source locations were refreshed from the verified automation "
            "revision; legacy identifiers with stale lines were resolved only when "
            "feature path/name produced one unambiguous scenario."
            for item in [*selected, *excluded]
            if item.resolution == "unique_feature_name_reconciled"
        ]
        return {
            "automation_commit": actual_auto_commit,
            "application_commit": actual_app_commit,
            "application_revision": app_revision,
            "command": command,
            "cwd": str(self.adapter.project_directory),
            "execution_mode": execution_mode,
            "discovered_scenarios": discovered,
            "selected_scenarios": selected,
            "excluded_scenarios": excluded,
            "resolver": resolver,
            "validation_warnings": validation_warnings,
            "safety_checks": {
                "automation_repository": "passed",
                "automation_revision": "passed",
                "application_repository_identity": "passed",
                "application_revision": "passed",
                "application_baseline": "passed",
                "application_worktree": "clean",
                "manifest_freshness": "passed",
                "scenario_identifiers": (
                    "passed_with_full_mode_line_reconciliation"
                    if execution_mode == "FULL" and validation_warnings
                    else "passed"
                ),
                "execution_command": "passed",
                "environment_configuration": "passed",
            },
        }

    def plan(self, manifest_path: str | Path, shadow: bool = False) -> dict:
        manifest = self.load_manifest(manifest_path)
        validation = self.validate(manifest)
        effective_mode = "SHADOW" if shadow else manifest["effective_mode"]
        command = validation["command"]
        if shadow:
            command = self.adapter.build_command("FULL", [])
        return self._base_report(
            manifest,
            validation,
            effective_mode,
            command,
            execution_status="NOT_EXECUTED",
        )

    def execute(
        self,
        manifest_path: str | Path,
        timeout_seconds: float = 1800,
        report_dir: str | Path | None = None,
        shadow: bool = False,
        runner: Callable[..., subprocess.CompletedProcess] | None = None,
    ) -> dict:
        if (
            isinstance(timeout_seconds, bool)
            or not isinstance(timeout_seconds, (int, float))
            or not math.isfinite(timeout_seconds)
            or timeout_seconds <= 0
        ):
            raise OTEError("Execution timeout must be a positive finite number.")
        manifest = self.load_manifest(manifest_path)
        validation = self.validate(manifest)
        effective_mode = "SHADOW" if shadow else manifest["effective_mode"]
        command = validation["command"]
        if shadow:
            command = self.adapter.build_command("FULL", [])

        start = datetime.now(timezone.utc)
        report_directory = (
            Path(report_dir).expanduser().resolve()
            if report_dir
            else self.adapter.repository / "ote-reports"
        )
        report_directory.mkdir(parents=True, exist_ok=True)

        if not command:
            end = datetime.now(timezone.utc)
            report = self._base_report(
                manifest,
                validation,
                effective_mode,
                command,
                execution_status="NO_TESTS_SELECTED",
            )
            report.update(
                execution_id=str(uuid.uuid4()),
                start_time=start.isoformat(),
                end_time=end.isoformat(),
                duration_ms=int((end - start).total_seconds() * 1000),
                report_directory=str(report_directory),
            )
            return report

        report_candidates = self._report_candidates()
        before = {
            path: (path.stat().st_mtime_ns, path.stat().st_size)
            for path in report_candidates
            if path.is_file()
        }
        exit_code: int | None = None
        stdout = ""
        stderr = ""
        failure_detail: str | None = None
        timed_out = False
        interrupted = False
        try:
            completed = (runner or self.runner)(
                command,
                cwd=validation["cwd"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout_seconds,
                check=False,
                shell=False,
            )
            exit_code = completed.returncode
            stdout = completed.stdout or ""
            stderr = completed.stderr or ""
        except subprocess.TimeoutExpired as exc:
            stdout = self._decode_output(exc.stdout)
            stderr = self._decode_output(exc.stderr)
            timed_out = True
            failure_detail = f"Execution timed out after {timeout_seconds} seconds."
        except KeyboardInterrupt:
            interrupted = True
            failure_detail = "Execution interrupted."
        except OSError as exc:
            failure_detail = f"Unable to start Maven: {exc}"

        end = datetime.now(timezone.utc)
        fresh_reports = [
            path
            for path in report_candidates
            if path.is_file()
            and (
                path not in before
                or (path.stat().st_mtime_ns, path.stat().st_size) != before[path]
            )
        ]
        result, parser_error = self._collect_results(
            fresh_reports,
            validation["discovered_scenarios"]
            if effective_mode == "SHADOW"
            else validation["selected_scenarios"],
        )
        if parser_error:
            failure_detail = failure_detail or parser_error

        if timed_out:
            execution_status = "TIMEOUT"
        elif interrupted:
            execution_status = "INTERRUPTED"
        elif failure_detail and exit_code is None:
            execution_status = "START_FAILED"
        elif exit_code != 0:
            execution_status = "FAILED"
        elif parser_error:
            execution_status = "REPORT_ERROR"
        elif not fresh_reports:
            execution_status = "COMPLETED_WITHOUT_REPORTS"
        elif result["unexpected_scenarios"]:
            execution_status = "SAFETY_VIOLATION"
        elif result["not_executed"] > 0:
            execution_status = "PARTIAL"
        elif result["failed"] or result["errors"]:
            execution_status = "FAILED"
        else:
            execution_status = "COMPLETED"

        report = self._base_report(
            manifest,
            validation,
            effective_mode,
            command,
            execution_status=execution_status,
        )
        report.update(result)
        report.update(
            execution_id=str(uuid.uuid4()),
            exit_code=exit_code,
            start_time=start.isoformat(),
            end_time=end.isoformat(),
            duration_ms=int((end - start).total_seconds() * 1000),
            report_duration_ms=result.pop("report_duration_ms", 0),
            report_directory=str(report_directory),
            report_paths=[str(path) for path in fresh_reports],
            failure_detail=self._redact(failure_detail) if failure_detail else None,
            stdout=self._redact(stdout),
            stderr=self._redact(stderr),
        )
        if effective_mode == "SHADOW":
            report["shadow_validation"] = compare_shadow_outcomes(
                scenario_ids=[
                    item.scenario_id for item in validation["discovered_scenarios"]
                ],
                predicted_selected_ids=manifest["selected_scenarios"],
                failed_ids=report.get("failed_scenario_ids", []),
                error_ids=report.get("error_scenario_ids", []),
                execution_status=execution_status,
                not_executed=report.get("not_executed", 0),
                unexpected_scenarios=report.get("unexpected_scenarios", []),
                observed_scenario_ids=report.get("executed_scenario_ids", []),
            )
        return report

    def _base_report(
        self,
        manifest: dict,
        validation: dict,
        effective_mode: str,
        command: list[str],
        execution_status: str,
    ) -> dict:
        excluded = manifest["excluded_scenarios"]
        shadow = effective_mode == "SHADOW"
        selected_resolutions = (
            validation["discovered_scenarios"]
            if shadow
            else validation["selected_scenarios"]
        )
        selected_ids = [item.scenario_id for item in selected_resolutions]
        excluded_ids = [
            item.scenario_id for item in validation["excluded_scenarios"]
        ]
        not_selected_ids = [] if shadow else excluded_ids
        report = {
            "schema_version": "1.0",
            "execution_id": str(uuid.uuid4()),
            "selection_id": manifest["selection_id"],
            "requested_mode": manifest["requested_mode"],
            "effective_mode": effective_mode,
            "application_commit": manifest["application_commit"],
            "automation_commit": manifest["automation_commit"],
            "baseline_commit": manifest["baseline_commit"],
            "total_scenarios": manifest["total_scenarios"],
            "selected_scenarios": len(selected_ids),
            "selected_scenario_ids": selected_ids,
            "optimal_selected_scenarios": len(manifest["selected_scenarios"]),
            "optimal_selected_scenario_ids": manifest["selected_scenarios"],
            "manifest_selected_scenario_ids": manifest["selected_scenarios"],
            "resolved_scenario_records": [
                item.to_dict() for item in selected_resolutions
            ],
            "executed_scenarios": 0,
            "passed": 0,
            "failed": 0,
            "errors": 0,
            "skipped": 0,
            "not_selected": len(not_selected_ids),
            "not_executed": len(selected_ids),
            "passed_scenario_ids": [],
            "failed_scenario_ids": [],
            "error_scenario_ids": [],
            "skipped_scenario_ids": [],
            "executed_scenario_ids": [],
            "not_executed_scenario_ids": selected_ids,
            "not_selected_scenario_ids": not_selected_ids,
            "optimal_not_selected_scenario_ids": excluded,
            "unexpected_scenarios": [],
            "execution_status": execution_status,
            "exit_code": None,
            "command": command,
            "working_directory": validation["cwd"],
            "safety_checks": validation["safety_checks"],
            "validation_warnings": validation["validation_warnings"],
            "report_paths": [],
            "failure_detail": None,
            "stdout": "",
            "stderr": "",
        }
        if shadow:
            report["shadow_validation"] = compare_shadow_outcomes(
                scenario_ids=[
                    item.scenario_id for item in validation["discovered_scenarios"]
                ],
                predicted_selected_ids=manifest["selected_scenarios"],
                failed_ids=[],
                error_ids=[],
                execution_status=execution_status,
                not_executed=len(validation["discovered_scenarios"]),
                unexpected_scenarios=[],
                observed_scenario_ids=[],
            )
        return report

    def _report_candidates(self) -> list[Path]:
        target = self.adapter.project_directory / "target"
        candidates = [target / "cucumber-reports" / "cucumber.json"]
        surefire = target / "surefire-reports"
        if surefire.is_dir():
            candidates.extend(sorted(surefire.glob("TEST-*.xml")))
        return candidates

    def _collect_results(
        self,
        report_paths: list[Path],
        selected: list[ResolvedScenario],
    ) -> tuple[dict, str | None]:
        if not report_paths:
            return self._empty_counts(selected), None
        cucumber_path = next(
            (path for path in report_paths if path.name == "cucumber.json"), None
        )
        try:
            if cucumber_path:
                parsed = parse_cucumber_json(cucumber_path)
            else:
                parsed_reports = [parse_junit_xml(path) for path in report_paths]
                parsed = {
                    "available": True,
                    "scenarios": [
                        item
                        for report in parsed_reports
                        for item in report["scenarios"]
                    ],
                    "duration_ms": sum(
                        report["duration_ms"] for report in parsed_reports
                    ),
                }
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            result = self._empty_counts(selected)
            result["parser_error"] = str(exc)
            return result, f"Could not parse automation report: {exc}"
        scenarios = parsed["scenarios"]
        expected_by_location: dict[tuple[str, int], list[ResolvedScenario]] = {}
        for item in selected:
            project_feature = self.adapter._feature_path(item.feature_file)[1]
            source_line = item.example_line or item.scenario_line
            expected_by_location.setdefault(
                (project_feature.replace("\\", "/"), source_line), []
            ).append(item)
        selected_by_name: dict[str, list[str]] = {}
        for item in selected:
            selected_by_name.setdefault(
                self._base_scenario_name(item.scenario_name), []
            ).append(item.scenario_id)

        counts = {
            "passed_scenario_ids": [],
            "failed_scenario_ids": [],
            "error_scenario_ids": [],
            "skipped_scenario_ids": [],
            "executed_scenario_ids": [],
            "unexpected_scenarios": [],
        }
        totals = {"passed": 0, "failed": 0, "errors": 0, "skipped": 0}
        for item in scenarios:
            status = item["status"]
            if status == "passed":
                totals["passed"] += 1
            elif status == "failed":
                totals["failed"] += 1
            elif status == "error":
                totals["errors"] += 1
            else:
                totals["skipped"] += 1

            scenario_id = self._match_scenario_id(
                item, expected_by_location, selected_by_name
            )
            if scenario_id:
                counts["executed_scenario_ids"].append(scenario_id)
                key = {
                    "passed": "passed_scenario_ids",
                    "failed": "failed_scenario_ids",
                    "error": "error_scenario_ids",
                    "skipped": "skipped_scenario_ids",
                }[status]
                counts[key].append(scenario_id)
            elif item.get("line") is not None or item.get("feature"):
                counts["unexpected_scenarios"].append(
                    f"{item.get('feature', '')}::{item.get('name', '')}"
                )

        executed_ids = set(counts["executed_scenario_ids"])
        not_executed_ids = [
            item.scenario_id for item in selected if item.scenario_id not in executed_ids
        ]
        return {
            **totals,
            "executed_scenarios": len(scenarios),
            "not_executed": max(0, len(selected) - len(scenarios)),
            "passed_scenario_ids": sorted(set(counts["passed_scenario_ids"])),
            "failed_scenario_ids": sorted(set(counts["failed_scenario_ids"])),
            "error_scenario_ids": sorted(set(counts["error_scenario_ids"])),
            "skipped_scenario_ids": sorted(set(counts["skipped_scenario_ids"])),
            "executed_scenario_ids": sorted(executed_ids),
            "not_executed_scenario_ids": not_executed_ids,
            "unexpected_scenarios": sorted(set(counts["unexpected_scenarios"])),
            "report_duration_ms": parsed["duration_ms"],
        }, None

    def _match_scenario_id(
        self,
        result: dict,
        expected_by_location: dict[tuple[str, int], list[ResolvedScenario]],
        selected_by_name: dict[str, list[str]],
    ) -> str | None:
        line = result.get("line")
        feature = str(result.get("feature", "")).replace("\\", "/")
        if isinstance(line, int):
            for (expected_feature, expected_line), candidates in expected_by_location.items():
                if expected_line == line and (
                    feature == expected_feature
                    or feature.endswith("/" + expected_feature)
                    or expected_feature.endswith("/" + feature)
                ):
                    name_matches = [
                        item
                        for item in candidates
                        if self._base_scenario_name(item.scenario_name)
                        == self._base_scenario_name(str(result.get("name", "")))
                    ]
                    if len(name_matches) == 1:
                        return name_matches[0].scenario_id
                    if len(candidates) == 1:
                        return candidates[0].scenario_id
        matches = selected_by_name.get(
            self._base_scenario_name(str(result.get("name", ""))), []
        )
        return matches[0] if len(matches) == 1 else None

    @staticmethod
    def _base_scenario_name(name: str) -> str:
        return re.sub(r" \[[^\]]+\]$", "", name)

    @staticmethod
    def _empty_counts(selected: list[ResolvedScenario]) -> dict:
        return {
            "executed_scenarios": 0,
            "passed": 0,
            "failed": 0,
            "errors": 0,
            "skipped": 0,
            "not_executed": len(selected),
            "passed_scenario_ids": [],
            "failed_scenario_ids": [],
            "error_scenario_ids": [],
            "skipped_scenario_ids": [],
            "executed_scenario_ids": [],
            "not_executed_scenario_ids": [item.scenario_id for item in selected],
            "unexpected_scenarios": [],
            "report_duration_ms": 0,
        }

    @staticmethod
    def _decode_output(value: str | bytes | None) -> str:
        if isinstance(value, bytes):
            return value.decode("utf-8", errors="replace")
        return value or ""

    @staticmethod
    def _redact(text: str | None) -> str | None:
        if not text:
            return text
        redacted = re.sub(
            r"(?i)(api[_-]?key|access[_-]?token|password|secret|client[_-]?secret)\s*[:=]\s*[^\s,'\"]+",
            r"\1=<redacted>",
            text,
        )
        return re.sub(
            r"(?i)(bearer\s+)[A-Za-z0-9._~-]+",
            r"\1<redacted>",
            redacted,
        )
