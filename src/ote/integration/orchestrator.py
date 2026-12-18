from __future__ import annotations

import json
import os
import re
import smtplib
import subprocess
import uuid
from collections import deque
from pathlib import Path, PurePosixPath
from typing import Callable

from ote.change_analysis.git_analyzer import GitChangeAnalyzer
from ote.errors import OTEError
from ote.execution.orchestrator import ExecutionOrchestrator
from ote.integration.inputs import IntegrationRequest, validate_request
from ote.integration.github_native import build_email_payload, send_email_payload
from ote.knowledge_base.sqlite_store import SQLiteTestKnowledgeBase
from ote.llm.analyzer import SemanticImpactAnalyzer
from ote.mapping.impact import ImpactMappingEngine
from ote.mapping.verification import VerifiedMappingEngine
from ote.repositories.revision import GitRevisionValidator
from ote.selection.engine import TestSelectionEngine
from ote.test_discovery.discovery import TestDiscoveryEngine
from ote.validation.accuracy import build_manifest_comparison


class OTEIntegrationOrchestrator:
    def __init__(
        self,
        request: IntegrationRequest,
        *,
        runner: Callable[..., subprocess.CompletedProcess] = subprocess.run,
    ) -> None:
        self.request = request
        self.runner = runner

    def run(self) -> dict:
        app_identity, automation_identity = validate_request(self.request)
        environment = self.request.deployment_environment.casefold()
        report_directory = self.request.report_directory.expanduser().resolve()
        report_directory.mkdir(parents=True, exist_ok=True)
        store = SQLiteTestKnowledgeBase(self.request.database)
        tracked_baseline = store.get_deployment_baseline(environment, app_identity)
        baseline = self.request.baseline_commit or (
            tracked_baseline["commit_sha"] if tracked_baseline else None
        )
        if not baseline:
            baseline = self.request.application_commit
            first_deployment = True
        else:
            first_deployment = False
        if (
            self.request.execute
            and self.request.update_baseline
            and tracked_baseline
            and tracked_baseline["commit_sha"].lower() != baseline.lower()
        ):
            raise OTEError(
                "Requested baseline differs from the stored environment baseline; "
                "refusing execution with a stale baseline."
            )

        revision_validator = GitRevisionValidator()
        application_revision = revision_validator.validate(
            self.request.application_repository,
            self.request.application_commit,
            expected_identity=self.request.application_repository_url,
            baseline_commit=baseline,
            require_clean=True,
        )
        automation_revision = revision_validator.validate(
            self.request.automation_repository,
            self.request.automation_commit,
            expected_identity=self.request.automation_repository_url,
            require_clean=True,
        )

        change_report = GitChangeAnalyzer(
            self.request.application_repository
        ).analyze(baseline, self.request.application_commit)
        if change_report["target_commit"].lower() != self.request.application_commit.lower():
            raise OTEError("Change analysis resolved a different application revision.")

        inventory_engine = TestDiscoveryEngine(self.request.automation_repository)
        inventory = inventory_engine.discover()
        if inventory["repository_commit"].lower() != self.request.automation_commit.lower():
            raise OTEError("Test discovery returned a stale automation inventory.")
        store.refresh(inventory, inventory_engine.last_tests)

        mapping_engine = ImpactMappingEngine(
            self.request.application_repository,
            self.request.automation_repository,
        )
        candidate_mappings = mapping_engine.build_mappings()
        impact_report = mapping_engine.analyze_impact(
            change_report,
            mappings=candidate_mappings,
        )
        mapping_review = VerifiedMappingEngine(
            self.request.application_repository,
            self.request.automation_repository,
        ).build_review_report(candidate_mappings)
        if (
            mapping_review["application_commit"].lower()
            != self.request.application_commit.lower()
            or mapping_review["automation_commit"].lower()
            != self.request.automation_commit.lower()
        ):
            raise OTEError("Verified mapping report does not match pinned revisions.")
        impact_report = self._reconcile_verified_impacts(
            change_report,
            mapping_review,
            impact_report,
        )
        store.persist_mapping_review_report(mapping_review)

        selection_mapping = self._selection_mapping(
            mapping_review,
            impact_report,
        )
        semantic_report = None
        if self.request.enable_llm:
            if os.environ.get("OTE_ALLOW_LLM_CALLS") != "1":
                raise OTEError(
                    "LLM analysis authorization was revoked before the provider call."
                )
            semantic_report = SemanticImpactAnalyzer(
                self.request.application_repository,
                self.request.automation_repository,
            ).analyze(change_report, no_llm=False)
            store.persist_semantic_analysis(semantic_report)

        selection_mode = (
            "OPTIMAL"
            if self.request.requested_mode.upper() == "SHADOW"
            else self.request.requested_mode
        )
        manifest = TestSelectionEngine(
            self.request.application_repository,
            self.request.automation_repository,
        ).select(
            change_report,
            inventory,
            selection_mapping,
            semantic_report,
            requested_mode=selection_mode,
            safety_fallback_reasons=(
                (
                    "Baseline is not an ancestor of the pinned application revision "
                    "(rollback or divergent history); full regression is required",
                )
                if application_revision.get("baseline_is_ancestor") is False
                else ()
            ),
        )
        if self.request.requested_mode.upper() == "SHADOW":
            manifest["requested_mode"] = "SHADOW"
        manifest["application_repository_identity"] = app_identity
        manifest["automation_repository_identity"] = automation_identity
        manifest["mapping_review_id"] = mapping_review["review_id"]
        manifest["impact_analysis_status"] = impact_report["analysis_status"]
        manifest["evidence_scope"] = "real_repository_read_only"
        store.persist_selection(manifest)

        integration_id = str(uuid.uuid4())
        paths = {
            "change_analysis": report_directory
            / f"change-analysis-{integration_id}.json",
            "impact_analysis": report_directory
            / f"impact-analysis-{integration_id}.json",
            "mapping_review": report_directory
            / f"mapping-review-{integration_id}.json",
            "execution_manifest": report_directory
            / f"execution-manifest-{integration_id}.json",
            "execution_report": report_directory
            / f"execution-report-{integration_id}.json",
            "selection_comparison": report_directory
            / f"selection-comparison-{integration_id}.json",
            "integration_report": report_directory
            / f"ote-integration-report-{integration_id}.json",
        }
        self._write_json_new(paths["change_analysis"], change_report)
        self._write_json_new(paths["impact_analysis"], impact_report)
        self._write_json_new(paths["mapping_review"], mapping_review)
        self._write_json_new(paths["execution_manifest"], manifest)

        execution = ExecutionOrchestrator(
            self.request.automation_repository,
            application_repository=self.request.application_repository,
            application_identity=self.request.application_repository_url,
            runner=self.runner,
        )
        execution_plan = execution.plan(paths["execution_manifest"])
        self._validate_subset_filter(
            manifest,
            execution_plan,
            execution.adapter.project_directory.name,
        )
        if self.request.requested_mode.upper() == "SHADOW":
            execution_plan = execution.plan(
                paths["execution_manifest"],
                shadow=True,
            )
        if self.request.execute:
            execution_report = execution.execute(
                paths["execution_manifest"],
                timeout_seconds=self.request.timeout_seconds,
                report_dir=report_directory / f"automation-{integration_id}",
                shadow=self.request.requested_mode.upper() == "SHADOW",
            )
            execution_report["dry_run"] = False
        else:
            execution_report = execution_plan
            execution_report["dry_run"] = True

        baseline_update = self._update_baseline(
            store,
            environment,
            app_identity,
            baseline,
            execution_report,
            baseline_is_ancestor=application_revision.get("baseline_is_ancestor"),
        )
        execution_report["baseline_update"] = baseline_update
        store.persist_execution(execution_report)
        self._write_json_new(paths["execution_report"], execution_report)

        summary = self._summary(
            change_report,
            impact_report,
            manifest,
            execution_report,
        )
        comparison = build_manifest_comparison(
            evidence_scope="real_repository_read_only",
            change_report=change_report,
            impact_report=impact_report,
            manifest=manifest,
            mapping_review=mapping_review,
        )
        self._write_json_new(paths["selection_comparison"], comparison)
        report = {
            "schema_version": "1.0",
            "integration_id": integration_id,
            "deployment_environment": environment,
            "deployment_id": self.request.deployment_id,
            "deployment_url": self.request.deployment_url,
            "github_actions_run_url": os.environ.get("GITHUB_RUN_URL"),
            "execution_id": self.request.execution_id,
            "first_deployment": first_deployment,
            "application_repository_url": self.request.application_repository_url,
            "automation_repository_url": self.request.automation_repository_url,
            "application_revision": application_revision,
            "automation_revision": automation_revision,
            "mapping_review_id": mapping_review["review_id"],
            "mapping_counts": mapping_review["optimal_readiness"],
            "optimal_readiness": mapping_review["optimal_readiness"],
            "selection_comparison": comparison,
            "summary": summary,
            "dry_run": not self.request.execute,
            "execution_authorized": self.request.authorize_execution,
            "baseline_update": baseline_update,
            "email_notification": self._email_notification(
                summary,
                {
                    "schema_version": "1.0",
                    "deployment_environment": environment,
                    "deployment_url": self.request.deployment_url,
                    "summary": summary,
                },
            ),
            "reports": {key: str(path) for key, path in paths.items()},
        }
        self._write_json_new(paths["integration_report"], report)
        return report

    @classmethod
    def _reconcile_verified_impacts(
        cls,
        change_report: dict,
        mapping_review: dict,
        impact_report: dict,
    ) -> dict:
        changed_paths = {
            str(item.get("path", "")).replace("\\", "/").casefold()
            for item in change_report.get("changed_files", [])
        }
        changed_lines = {
            (
                str(item.get("path", "")).replace("\\", "/").casefold(),
                symbol.get("line"),
            )
            for item in change_report.get("changed_files", [])
            for symbol in item.get("changed_symbols", [])
            if symbol.get("line") is not None
        }
        directly_impacted: list[dict] = []
        direct_keys: set[tuple[str, str]] = set()
        direct_names: set[str] = set()
        not_impacted: list[dict] = []
        not_impacted_keys: set[tuple[str, str]] = set()
        not_impacted_names: set[str] = set()

        dependency_analysis = mapping_review.get("dependency_analysis") or {}
        dependency_complete = dependency_analysis.get("complete") is True
        edges = dependency_analysis.get("dependency_edges") or []
        adjacency: dict[str, set[str]] = {}
        for edge in edges:
            source = str(edge.get("from", "")).replace("\\", "/").casefold()
            target = str(edge.get("to", "")).replace("\\", "/").casefold()
            if source and target:
                adjacency.setdefault(target, set()).add(source)

        changed_component_ids: set[str] = set()

        for changed_file in change_report.get("changed_files", []):
            changed_path = str(changed_file.get("path", "")).replace("\\", "/").casefold()
            for component in mapping_review.get("application_components", []):
                component_file = str(component.get("file", "")).replace("\\", "/").casefold()
                if component_file == changed_path:
                    changed_component_ids.add(
                        str(component.get("component_id", "")).replace("\\", "/").casefold()
                    )

        for mapping in mapping_review.get("proposed_mappings", []):
            if mapping.get("classification") != "DIRECT_VERIFIED":
                continue
            matched_evidence = []
            for evidence in mapping.get("evidence", []):
                application_source = evidence.get("application_source") or {}
                source_file = str(application_source.get("file", "")).replace("\\", "/").casefold()
                source_line = application_source.get("line")
                component_id = str(
                    evidence.get("application_component_id", "")
                ).replace("\\", "/").casefold()
                component_file = component_id.split("::", 1)[0]
                if (
                    source_file in changed_paths
                    or component_file in changed_paths
                    or (
                        source_file,
                        source_line,
                    ) in changed_lines
                ):
                    matched_evidence.append(evidence)
            if not matched_evidence:
                evidence_component_ids = {
                    str(evidence.get("application_component_id", "")).replace("\\", "/").casefold()
                    for evidence in mapping.get("evidence", [])
                    if evidence.get("application_component_id")
                }
                reachable: set[str] = set()
                queue = deque(sorted(changed_component_ids))
                while queue:
                    component_id = queue.popleft()
                    if component_id in reachable:
                        continue
                    reachable.add(component_id)
                    queue.extend(adjacency.get(component_id, set()) - reachable)

                scenario_component_is_disjoint = bool(evidence_component_ids) and not (
                    evidence_component_ids & reachable
                )
                evidence_files = {
                    component_id.split("::", 1)[0]
                    for component_id in evidence_component_ids
                }
                if (
                    dependency_complete
                    and scenario_component_is_disjoint
                    and evidence_files.isdisjoint(changed_paths)
                ):
                    source_location = mapping.get("scenario_source_location") or {}
                    feature_file = source_location.get("feature_file", "")
                    key = cls._scenario_key(
                        feature_file,
                        mapping.get("scenario_name", ""),
                    )
                    not_impacted_keys.add(key)
                    not_impacted_names.add(
                        str(mapping.get("scenario_name", "")).strip().casefold()
                    )
                    not_impacted.append(
                        {
                            "scenario_id": mapping["scenario_id"],
                            "scenario_name": mapping["scenario_name"],
                            "scenario_file": feature_file,
                            "classification": "NOT_IMPACTED_WITH_EVIDENCE",
                            "changed_component": sorted(changed_component_ids),
                            "relevant_application_components": sorted(
                                evidence_component_ids
                            ),
                            "dependency_traversal": {
                                "complete": True,
                                "reachable_from_changed_components": sorted(reachable),
                                "scenario_component_reachable": False,
                            },
                            "reason": (
                                "Changed-component dependency traversal cannot reach "
                                "the scenario's verified application component."
                            ),
                            "evidence": [
                                {
                                    "application_source": evidence.get("application_source"),
                                    "application_component_id": evidence.get(
                                        "application_component_id"
                                    ),
                                    "evidence_type": evidence.get("evidence_type"),
                                    "evidence_reference": evidence.get(
                                        "evidence_reference"
                                    ),
                                }
                                for evidence in mapping.get("evidence", [])
                            ],
                            "application_commit": mapping_review.get(
                                "application_commit"
                            ),
                            "automation_commit": mapping_review.get(
                                "automation_commit"
                            ),
                        }
                    )
                continue
            source_location = mapping.get("scenario_source_location") or {}
            feature_file = source_location.get("feature_file", "")
            key = cls._scenario_key(feature_file, mapping.get("scenario_name", ""))
            direct_keys.add(key)
            direct_names.add(str(mapping.get("scenario_name", "")).strip().casefold())
            directly_impacted.append(
                {
                    "scenario_id": mapping["scenario_id"],
                    "scenario_name": mapping["scenario_name"],
                    "scenario_file": feature_file,
                    "mapping_type": "DIRECT",
                    "reason": (
                        "Verified scenario mapping evidence targets application source "
                        "changed in this revision."
                    ),
                    "evidence": matched_evidence,
                }
            )

        existing = {
            cls._scenario_key(item.get("scenario_file", ""), item.get("scenario_name", "")): item
            for item in impact_report.get("impacted_scenarios", [])
        }
        existing.update({
            cls._scenario_key(item["scenario_file"], item["scenario_name"]): item
            for item in directly_impacted
        })
        impact_report["impacted_scenarios"] = list(existing.values())

        impact_report["unresolved_impacts"] = [
            item
            for item in impact_report.get("unresolved_impacts", [])
            if (
                cls._scenario_key(
                    item.get("scenario_file", ""),
                    item.get("scenario_name", ""),
                ) not in direct_keys
                and str(item.get("scenario_name", "")).strip().casefold()
                not in direct_names
                and cls._scenario_key(
                    item.get("scenario_file", ""),
                    item.get("scenario_name", ""),
                ) not in not_impacted_keys
                and str(item.get("scenario_name", "")).strip().casefold()
                not in not_impacted_names
            )
        ]
        impact_report["not_impacted_scenarios"] = not_impacted
        impact_report["unknown_mappings"] = impact_report["unresolved_impacts"]
        impact_report["analysis_status"] = "completed"
        return impact_report

    @classmethod
    def _selection_mapping(
        cls,
        mapping_review: dict,
        impact_report: dict,
    ) -> dict:
        impacted_keys = {
            cls._scenario_key(item.get("scenario_file", ""), item.get("scenario_name", ""))
            for item in impact_report.get("impacted_scenarios", [])
        }
        not_impacted_keys = {
            cls._scenario_key(item.get("scenario_file", ""), item.get("scenario_name", ""))
            for item in impact_report.get("not_impacted_scenarios", [])
        }
        impacted_ids: list[str] = []
        not_impacted_ids: list[str] = []
        changed_paths = {
            str(item).split("::", 1)[0].replace("\\", "/").casefold()
            for item in impact_report.get("changed_components", [])
        }
        changed_behaviors = impact_report.get("changed_behaviors", [])
        changed_behavior_lines = {
            (
                str(item.get("source_file", "")).replace("\\", "/").casefold(),
                item.get("line"),
            )
            for item in changed_behaviors
            if item.get("line") is not None
        }
        impact_reasons = {
            cls._scenario_key(item.get("scenario_file", ""), item.get("scenario_name", "")):
            item.get("reason", "Impacted by verified application change analysis")
            for item in impact_report.get("impacted_scenarios", [])
        }
        scenario_mappings = []
        for item in mapping_review.get("proposed_mappings", []):
            source_location = item.get("scenario_source_location", {})
            feature_file = source_location.get("feature_file", "")
            key = cls._scenario_key(feature_file, item.get("scenario_name", ""))
            classification = item.get("classification")
            verified = classification == "DIRECT_VERIFIED"
            evidence_is_changed = any(
                str(
                    evidence_item.get("application_source", {}).get("file", "")
                ).replace("\\", "/").casefold() in changed_paths
                for evidence_item in item.get("evidence", [])
            )
            evidence_line_matches_behavior = bool(changed_behavior_lines) and any(
                (
                    str(
                        evidence_item.get("application_source", {}).get("file", "")
                    ).replace("\\", "/").casefold(),
                    evidence_item.get("application_source", {}).get("line"),
                )
                in changed_behavior_lines
                for evidence_item in item.get("evidence", [])
            )
            component_is_changed = any(
                str(component_id).split("::", 1)[0].replace("\\", "/").casefold()
                in changed_paths
                for component_id in item.get("component_ids", [])
                if isinstance(component_id, str)
            )
            is_impacted = verified and (
                evidence_line_matches_behavior
                or (
                    not changed_behavior_lines
                    and (
                        evidence_is_changed
                        or component_is_changed
                        or (key in impacted_keys and bool(changed_paths))
                    )
                )
            )
            if is_impacted:
                impacted_ids.append(item["scenario_id"])
            if key in not_impacted_keys:
                not_impacted_ids.append(item["scenario_id"])
            negative_evidence = next(
                (
                    negative
                    for negative in impact_report.get("not_impacted_scenarios", [])
                    if cls._scenario_key(
                        negative.get("scenario_file", ""),
                        negative.get("scenario_name", ""),
                    ) == key
                ),
                None,
            )
            mapping_type = (
                "DIRECT"
                if is_impacted and verified
                else (
                    "NOT_IMPACTED_WITH_EVIDENCE"
                    if negative_evidence
                    else classification or "UNKNOWN"
                )
            )
            scenario_mappings.append(
                {
                    "scenario_id": item["scenario_id"],
                    "scenario_name": item["scenario_name"],
                    "scenario_file": feature_file,
                    "mapping_type": mapping_type,
                    "evidence": item.get("evidence", []),
                    "negative_impact_evidence": negative_evidence,
                    "reason": (
                        f"{impact_reasons.get(key, 'No changed-component impact was identified.')} "
                        f"{item.get('verification_explanation', '')}".strip()
                    ),
                    "affected_features": [],
                }
            )

        dependency_analysis = mapping_review.get("dependency_analysis", {})
        unresolved = [
            *dependency_analysis.get("unresolved_relationships", []),
            *dependency_analysis.get("dynamic_dependencies", []),
            *mapping_review.get("unresolved_step_definitions", []),
            *impact_report.get("unresolved_dependencies", []),
        ]
        if not dependency_analysis.get("complete", False):
            unresolved.append({"type": "dependency_graph", "status": "incomplete"})
        unresolved.extend(impact_report.get("unresolved_impacts", []))
        changed_components = set(impact_report.get("changed_components", []))
        changed_paths = {
            item.split("::", 1)[0] for item in changed_components
        }
        shared_dependency_changes = [
            item
            for item in dependency_analysis.get("shared_dependencies", [])
            if item.get("component_id") in changed_components
            or str(item.get("component_id", "")).split("::", 1)[0]
            in changed_paths
        ]
        return {
            "scenario_mappings": scenario_mappings,
            "require_complete_mappings": True,
            "impacted_scenario_ids": sorted(set(impacted_ids)),
            "not_impacted_scenario_ids": sorted(set(not_impacted_ids)),
            "impact_analysis_status": impact_report.get("analysis_status"),
            "unresolved_dependencies": unresolved,
            "dependency_cycles": dependency_analysis.get("cycles", []),
            "shared_dependency_changes": shared_dependency_changes,
            "optimal_readiness": mapping_review.get("optimal_readiness", {}),
            "application_commit": mapping_review.get("application_commit"),
            "automation_commit": mapping_review.get("automation_commit"),
        }

    @staticmethod
    def _scenario_key(feature_file: str, scenario_name: str) -> tuple[str, str]:
        normalized_path = PurePosixPath(
            str(feature_file).replace("\\", "/")
        ).as_posix().casefold()
        normalized_name = re.sub(r"\s+\[[^\]]+\]$", "", str(scenario_name)).strip().casefold()
        return normalized_path, normalized_name

    @staticmethod
    def _validate_subset_filter(
        manifest: dict,
        execution_plan: dict,
        project_directory_name: str,
    ) -> None:
        if (
            manifest["effective_mode"] not in {"OPTIMAL", "EXTENDED"}
            or not manifest["selected_scenarios"]
            or len(manifest["selected_scenarios"]) >= manifest["total_scenarios"]
        ):
            return
        command = execution_plan.get("command", [])
        feature_filter = next(
            (
                item.partition("=")[2]
                for item in command
                if isinstance(item, str) and item.startswith("-Dcucumber.features=")
            ),
            "",
        )
        name_filter_present = any(
            isinstance(item, str)
            and item.startswith("-Dcucumber.filter.name=")
            and len(item.partition("=")[2]) > 0
            for item in command
        )
        if not feature_filter or not name_filter_present:
            raise OTEError(
                "Subset selection is not protected by precise Cucumber feature and name filters."
            )
        actual_refs = set(feature_filter.split(","))
        records = execution_plan.get("resolved_scenario_records", [])
        expected_refs = set()
        for record in records:
            path = PurePosixPath(
                str(record.get("feature_file", "")).replace("\\", "/")
            )
            parts = path.parts
            if parts and parts[0] == project_directory_name:
                path = PurePosixPath(*parts[1:])
            line = record.get("example_line") or record.get("scenario_line")
            if not path.parts or not isinstance(line, int):
                raise OTEError(
                    "Subset execution plan lacks a resolved scenario source location."
                )
            expected_refs.add(f"{path.as_posix()}:{line}")
        if not expected_refs or not expected_refs.issubset(actual_refs):
            raise OTEError(
                "Generated Cucumber feature filters do not cover the selected scenario locations."
            )

    def _update_baseline(
        self,
        store: SQLiteTestKnowledgeBase,
        environment: str,
        application_identity: str,
        baseline: str,
        execution_report: dict,
        *,
        baseline_is_ancestor: bool | None,
    ) -> dict:
        if not self.request.update_baseline:
            return {
                "status": "not_requested",
                "reason": "Baseline advancement was not requested.",
            }
        if not self.request.execute:
            return {
                "status": "not_advanced",
                "reason": "Dry-run execution cannot advance a baseline.",
            }
        if baseline_is_ancestor is False:
            return {
                "status": "not_advanced",
                "reason": (
                    "Pinned application revision is not a descendant of the current "
                    "baseline; baseline remains unchanged."
                ),
            }
        if execution_report.get("execution_status") != "COMPLETED":
            return {
                "status": "not_advanced",
                "reason": (
                    "Execution did not complete successfully; baseline remains unchanged."
                ),
            }
        try:
            updated = store.advance_deployment_baseline(
                environment,
                application_identity,
                baseline,
                self.request.application_commit,
                execution_report,
            )
        except ValueError as exc:
            return {"status": "failed", "reason": str(exc)}
        return {"status": "advanced", **updated}

    def _email_notification(self, summary: dict, report: dict) -> dict:
        if not summary:
            return {
                "status": "prepared_only",
                "sent": False,
                "payload": build_email_payload(report),
            }
        authorized = (
            self.request.authorize_email
            and os.environ.get("OTE_AUTHORIZE_EMAIL", "").strip() == "1"
        )
        try:
            smtp_port = int(os.environ.get("OTE_SMTP_PORT", "0") or "0")
        except ValueError as exc:
            result = {
                "status": "failed",
                "sent": False,
                "reason": "OTE_SMTP_PORT must be an integer.",
            }
        else:
            try:
                result = send_email_payload(
                    report,
                    authorized=authorized,
                    smtp_host=os.environ.get("OTE_SMTP_HOST", "").strip(),
                    smtp_port=smtp_port,
                    smtp_username=os.environ.get("OTE_SMTP_USERNAME", "").strip(),
                    smtp_password=os.environ.get("OTE_SMTP_PASSWORD", "").strip(),
                    sender=os.environ.get("OTE_EMAIL_SENDER", "").strip(),
                    recipients=[
                        item.strip()
                        for item in os.environ.get("OTE_EMAIL_RECIPIENTS", "").split(",")
                        if item.strip()
                    ],
                )
            except (OTEError, OSError, smtplib.SMTPException) as exc:
                result = {
                    "status": "failed",
                    "sent": False,
                    "reason": f"Email delivery failed ({type(exc).__name__}).",
                }
        result["payload"] = build_email_payload(report)
        return result

    @staticmethod
    def _summary(
        change_report: dict,
        impact_report: dict,
        manifest: dict,
        execution_report: dict,
    ) -> dict:
        return {
            "application_commit": manifest["application_commit"],
            "baseline_commit": manifest["baseline_commit"],
            "automation_commit": manifest["automation_commit"],
            "changed_files": [
                item.get("path") for item in change_report.get("changed_files", [])
            ],
            "affected_components": impact_report.get("changed_components", []),
            "affected_features": impact_report.get("affected_features", []),
            "total_scenarios": manifest["total_scenarios"],
            "selected_scenarios": len(manifest["selected_scenarios"]),
            "excluded_scenarios": len(manifest["excluded_scenarios"]),
            "requested_mode": manifest["requested_mode"],
            "effective_mode": execution_report.get(
                "effective_mode", manifest["effective_mode"]
            ),
            "selection_reasons": manifest["selection_reasons"],
            "fallback_reasons": manifest["fallback_reasons"],
            "execution_status": execution_report["execution_status"],
            "executed_scenarios": execution_report.get("executed_scenarios", 0),
            "passed": execution_report.get("passed", 0),
            "failed": execution_report.get("failed", 0),
            "errors": execution_report.get("errors", 0),
            "skipped": execution_report.get("skipped", 0),
            "not_selected": execution_report.get("not_selected", 0),
            "not_executed": execution_report.get("not_executed", 0),
            "execution_duration_ms": execution_report.get("duration_ms"),
        }

    @staticmethod
    def _write_json_new(path: Path, payload: dict) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        descriptor = os.open(
            path,
            os.O_CREAT | os.O_EXCL | os.O_WRONLY,
            0o600,
        )
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as output:
            json.dump(payload, output, indent=2, ensure_ascii=False)
            output.write("\n")
            output.flush()
            os.fsync(output.fileno())
