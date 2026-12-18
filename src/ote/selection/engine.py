from __future__ import annotations

import hashlib
import shutil
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable

from ote.errors import OTEError
from ote.mapping.impact import ImpactMappingEngine


VALID_MODES = {"OPTIMAL", "EXTENDED", "FULL"}


class TestSelectionEngine:
    def __init__(
        self,
        app_repository: str | Path,
        automation_repository: str | Path,
        mandatory_scenario_ids: Iterable[str] = (),
        critical_tags: Iterable[str] = (),
    ) -> None:
        self.app_repository = Path(app_repository).expanduser().resolve()
        self.automation_repository = Path(automation_repository).expanduser().resolve()
        self.application_repository_identity = self._repository_identity(
            self.app_repository
        )
        self.automation_repository_identity = self._repository_identity(
            self.automation_repository
        )
        self.mandatory_scenario_ids = set(mandatory_scenario_ids)
        self.critical_tags = {
            tag if tag.startswith("@") else f"@{tag}"
            for tag in critical_tags
        }

    @staticmethod
    def _repository_identity(repository: Path) -> str:
        git = shutil.which("git")
        if git and repository.is_dir() and (repository / ".git").exists():
            remote = subprocess.run(
                [git, "remote", "get-url", "origin"],
                cwd=repository,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
                shell=False,
            )
            if remote.returncode == 0 and remote.stdout.strip():
                return remote.stdout.strip()
        return str(repository)

    @staticmethod
    def scenario_id(test: dict) -> str:
        source_line = test.get("source_line")
        if source_line is not None:
            return f"{test['test_file']}::{test['test_name']} (line {source_line})"
        return f"{test['test_file']}::{test['test_name']}"

    def select(
        self,
        change_report: dict,
        inventory: dict,
        mapping_report: dict,
        semantic_report: dict | None = None,
        requested_mode: str = "OPTIMAL",
        safety_fallback_reasons: Iterable[str] = (),
    ) -> dict:
        requested = requested_mode.upper()
        if requested not in VALID_MODES:
            raise OTEError(
                f"Unsupported execution mode: {requested_mode}. "
                "Use OPTIMAL, EXTENDED, or FULL."
            )

        total_tests = list(inventory.get("tests", []))
        scenarios = {
            self.scenario_id(test): test
            for test in total_tests
        }
        all_ids = list(scenarios)
        fallback_reasons: list[str] = []
        if isinstance(safety_fallback_reasons, str):
            safety_fallback_reasons = (safety_fallback_reasons,)
        fallback_reasons.extend(
            reason
            for reason in safety_fallback_reasons
            if isinstance(reason, str) and reason.strip()
        )
        unresolved_impacts: list = []

        baseline = change_report.get("baseline_commit")
        application_commit = (
            change_report.get("target_commit")
            or mapping_report.get("application_commit")
        )
        automation_commit = inventory.get("repository_commit")

        if not baseline:
            fallback_reasons.append("Missing baseline commit")
        if change_report.get("analysis_status") == "failed":
            fallback_reasons.append("Application change analysis failed")
        if not total_tests:
            fallback_reasons.append("Missing or empty automation test inventory")
        if not inventory.get("repository_commit"):
            fallback_reasons.append("Automation inventory commit is missing")
        if (
            mapping_report
            and mapping_report.get("automation_commit")
            and mapping_report["automation_commit"] != automation_commit
        ):
            fallback_reasons.append(
                "Automation inventory and impact mapping repository revisions differ"
            )
        if (
            mapping_report
            and mapping_report.get("application_commit")
            and application_commit
            and mapping_report["application_commit"] != application_commit
        ):
            fallback_reasons.append(
                "Application inventory and impact mapping repository revisions differ"
            )

        invalid_mandatory = sorted(
            scenario_id
            for scenario_id in self.mandatory_scenario_ids
            if scenario_id not in scenarios
        )
        if invalid_mandatory:
            fallback_reasons.append(
                "Configured mandatory scenario IDs are absent from the inventory"
            )

        for test in total_tests:
            test_tags = set(test.get("tags", []))
            if test_tags.intersection(self.critical_tags):
                self.mandatory_scenario_ids.add(self.scenario_id(test))

        impacted_scenario_ids = mapping_report.get("impacted_scenario_ids")
        impacted_scenario_set: set[str] | None = None
        if impacted_scenario_ids is not None:
            if (
                not isinstance(impacted_scenario_ids, list)
                or not all(isinstance(item, str) for item in impacted_scenario_ids)
                or len(impacted_scenario_ids) != len(set(impacted_scenario_ids))
            ):
                fallback_reasons.append(
                    "Impact analysis returned invalid or duplicate scenario identifiers"
                )
            else:
                impacted_scenario_set = set(impacted_scenario_ids)
                unknown_impacts = sorted(impacted_scenario_set.difference(scenarios))
                if unknown_impacts:
                    fallback_reasons.append(
                        "Impact analysis referenced scenarios absent from the fresh inventory"
                    )
                if mapping_report.get("impact_analysis_status") != "completed":
                    fallback_reasons.append(
                        "Scenario impact analysis did not complete successfully"
                    )

        direct_mappings = [
            mapping
            for mapping in mapping_report.get("scenario_mappings", [])
            if mapping.get("mapping_type") == "DIRECT"
            and mapping.get("scenario_id") in scenarios
            and mapping.get("evidence")
            and (
                impacted_scenario_set is None
                or mapping.get("scenario_id") in impacted_scenario_set
            )
        ]
        if any(
            mapping.get("mapping_type") == "DIRECT"
            and (
                mapping.get("scenario_id") not in scenarios
                or not mapping.get("evidence")
            )
            for mapping in mapping_report.get("scenario_mappings", [])
        ):
            fallback_reasons.append(
                "DIRECT mapping evidence is missing or references a stale scenario"
            )
        negative_mappings = [
            mapping
            for mapping in mapping_report.get("scenario_mappings", [])
            if mapping.get("mapping_type") == "NOT_IMPACTED_WITH_EVIDENCE"
        ]
        safe_exclusions = [
            mapping
            for mapping in negative_mappings
            if mapping.get("scenario_id") in scenarios
            and self._has_current_negative_evidence(mapping, mapping_report)
        ]
        invalid_negative_mappings = [
            mapping
            for mapping in negative_mappings
            if mapping not in safe_exclusions
        ]
        if invalid_negative_mappings:
            fallback_reasons.append(
                "NOT_IMPACTED mappings lack complete, revision-matched dependency evidence"
            )
        mapping_ids = [
            item.get("scenario_id")
            for item in mapping_report.get("scenario_mappings", [])
            if isinstance(item, dict)
        ]
        if len(mapping_ids) != len(set(mapping_ids)):
            fallback_reasons.append(
                "Mapping evidence contains duplicate scenario identifiers"
            )
        if mapping_report.get("require_complete_mappings"):
            missing_mappings = sorted(set(scenarios).difference(mapping_ids))
            if missing_mappings:
                fallback_reasons.append(
                    "Mapping evidence is incomplete for discovered scenarios"
                )
        if mapping_report.get("shared_dependency_changes"):
            fallback_reasons.append(
                "Changed shared dependency requires broader regression coverage"
            )
        inferred_mappings = [
            mapping
            for mapping in mapping_report.get("scenario_mappings", [])
            if mapping.get("mapping_type") == "INFERRED"
        ]
        unknown_mappings = [
            mapping
            for mapping in mapping_report.get("scenario_mappings", [])
            if mapping.get("mapping_type") == "UNKNOWN"
        ] + invalid_negative_mappings
        unresolved_dependencies = mapping_report.get("unresolved_dependencies", [])

        if inferred_mappings:
            fallback_reasons.append(
                "Only INFERRED mappings are available; they cannot justify exclusion"
            )
        if unknown_mappings:
            fallback_reasons.append(
                "UNKNOWN mappings exist and their impact cannot be ruled out"
            )
        if unresolved_dependencies:
            fallback_reasons.append(
                "Unresolved dependencies or Cucumber steps require broader coverage"
            )
        if mapping_report.get("dependency_cycles"):
            unresolved_impacts.append({
                "type": "DEPENDENCY_CYCLE",
                "cycles": mapping_report["dependency_cycles"],
            })
        mapping_readiness = mapping_report.get("optimal_readiness")
        if mapping_readiness and not mapping_readiness.get("optimal_ready", False):
            blocking_reasons = mapping_readiness.get("blocking_reasons", [])
            if isinstance(blocking_reasons, str):
                blocking_reasons = [blocking_reasons]
            fallback_reasons.append(
                "OPTIMAL readiness is blocked: "
                + "; ".join(
                    reason
                    for reason in blocking_reasons
                    if isinstance(reason, str) and reason.strip()
                )
            )

        if semantic_report:
            semantic_status = semantic_report.get("analysis_status")
            if semantic_status and semantic_status not in {
                "completed",
                "no_llm",
            }:
                fallback_reasons.append(
                    f"LLM semantic analysis is incomplete: {semantic_status}"
                )
            if semantic_status in {"no_llm", "fallback_no_credentials"}:
                fallback_reasons.append(
                    "LLM evidence is unavailable; deterministic fallback remains active"
                )
            for item in semantic_report.get("impacted_scenarios", []):
                classification = item.get("classification")
                scenario_id = item.get("scenario_id")
                if (
                    classification in {"LLM_SUPPORTED", "BOTH_SUPPORTED"}
                    and scenario_id in scenarios
                ):
                    if scenario_id not in {
                        mapping["scenario_id"] for mapping in direct_mappings
                    }:
                        fallback_reasons.append(
                            "LLM and deterministic impact evidence disagree; "
                            "broader coverage is required"
                        )
                        unresolved_impacts.append({
                            "type": "ADVISORY_LLM_IMPACT",
                            "scenario_id": scenario_id,
                            "classification": classification,
                            "reason": "LLM-supported impact does not independently prove safe exclusion",
                        })
            if semantic_report.get("full_regression_recommended") is True:
                fallback_reasons.append(
                    "Semantic analysis recommends full regression"
                )
            invalid_llm = [
                item.get("scenario_id")
                for item in semantic_report.get("impacted_scenarios", [])
                if item.get("scenario_id") not in scenarios
            ]
            if invalid_llm:
                fallback_reasons.append(
                    "Semantic analysis referenced scenario IDs not present in the inventory"
                )

        changed_files = change_report.get("changed_files", [])
        warnings = change_report.get("warnings", [])
        has_new_app_functionality = any(
            changed.get("change_type") == "added"
            for changed in changed_files
        )
        shared_config_change = any(
            changed.get("is_configuration")
            or changed.get("path", "").lower().endswith(
                (".properties", ".json", ".yaml", ".yml", ".toml", ".xml")
            )
            for changed in changed_files
        )
        if has_new_app_functionality:
            fallback_reasons.append(
                "New application functionality requires broader coverage unless explicitly validated"
            )
        if shared_config_change:
            fallback_reasons.append(
                "Shared configuration or package changes require broader coverage"
            )

        changed_symbols = [
            symbol
            for changed in changed_files
            for symbol in changed.get("changed_symbols", [])
        ]
        unknown_code_impact = bool(warnings) or any(
            changed.get("analysis_status") in {"partial", "unsupported", "binary"}
            or changed.get("is_binary")
            for changed in changed_files
        )
        if unknown_code_impact:
            fallback_reasons.append(
                "Unknown or unsupported application change impact requires broader coverage"
            )

        no_changes = (
            not changed_files
            and baseline
            and baseline == application_commit
        )
        if no_changes:
            # A verified identical baseline/head pair is a no-impact decision.
            # It does not include stale inventory, missing inventory, or repository mismatch.
            stale_or_invalid = any(
                reason in {
                    "Missing baseline commit",
                    "Missing or empty automation test inventory",
                    "Automation inventory commit is missing",
                    "Automation inventory and impact mapping repository revisions differ",
                    "Application inventory and impact mapping repository revisions differ",
                    "Configured mandatory scenario IDs are absent from the inventory",
                }
                for reason in fallback_reasons
            ) or any(reason.startswith("OPTIMAL readiness is blocked:") for reason in fallback_reasons)
            if not stale_or_invalid:
                fallback_reasons = []
        if no_changes:
            fallback_reasons.append("")  # no-op marker removed below
        fallback_reasons = [reason for reason in fallback_reasons if reason]

        effective = requested
        selected_ids: list[str] = []

        if not fallback_reasons:
            if requested == "FULL":
                effective = "FULL"
            elif no_changes:
                effective = "OPTIMAL"
            elif not direct_mappings:
                effective = "FULL"
                fallback_reasons.append(
                    "No verified DIRECT mappings are available"
                )
            elif requested == "OPTIMAL":
                effective = "OPTIMAL"
                selected_ids = sorted({
                    mapping["scenario_id"] for mapping in direct_mappings
                })
                selected_ids = sorted(set(selected_ids).union(
                    scenario_id
                    for scenario_id in self.mandatory_scenario_ids
                    if scenario_id in scenarios
                ))
            else:
                effective = "EXTENDED"
                selected_ids = sorted({
                    mapping["scenario_id"] for mapping in direct_mappings
                })
                selected_ids = sorted(set(selected_ids).union(
                    scenario_id
                    for scenario_id in self.mandatory_scenario_ids
                    if scenario_id in scenarios
                ))
        else:
            if requested == "FULL" and invalid_mandatory:
                effective = "FULL"
            else:
                effective = "FULL"

        if effective == "FULL":
            selected_ids = all_ids
        elif effective == "OPTIMAL" and no_changes:
            selected_ids = []

        excluded_ids = [
            scenario_id
            for scenario_id in all_ids
            if scenario_id not in selected_ids
        ]

        if effective == "OPTIMAL" and not no_changes and not selected_ids:
            effective = "FULL"
            fallback_reasons.append(
                "Zero impacted scenarios could not be justified as a verified no-impact decision"
            )
            selected_ids = all_ids
            excluded_ids = []

        selection_reasons: dict[str, str] = {}
        for scenario_id in all_ids:
            if scenario_id in selected_ids:
                if effective == "FULL":
                    selection_reasons[scenario_id] = (
                        "FULL regression coverage selected; candidate exclusions were not justified"
                        if fallback_reasons
                        else "Explicit FULL regression mode selected every discovered scenario"
                    )
                elif no_changes:
                    selection_reasons[scenario_id] = "No application changes detected"
                else:
                    direct = next(
                        (
                            mapping
                            for mapping in direct_mappings
                            if mapping["scenario_id"] == scenario_id
                        ),
                        None,
                    )
                    selection_reasons[scenario_id] = (
                        direct["reason"]
                        if direct
                        else "Mandatory critical regression scenario"
                    )
            else:
                negative = next(
                    (
                        mapping
                        for mapping in safe_exclusions
                        if mapping["scenario_id"] == scenario_id
                    ),
                    None,
                )
                selection_reasons[scenario_id] = (
                    negative["reason"]
                    if negative
                    else "No verified DIRECT impact mapping was selected"
                )

        analysis_status = "completed"
        if no_changes:
            analysis_status = "completed"
        elif fallback_reasons:
            analysis_status = "completed_with_fallback"

        selection_id = hashlib.sha256(
            (
                f"{application_commit}|{automation_commit}|{baseline}|"
                f"{requested}|{effective}|{','.join(selected_ids)}"
            ).encode("utf-8")
        ).hexdigest()

        return {
            "schema_version": "1.0",
            "selection_id": selection_id,
            "requested_mode": requested,
            "effective_mode": effective,
            "application_commit": application_commit,
            "automation_commit": automation_commit,
            "application_repository_identity": self.application_repository_identity,
            "automation_repository_identity": self.automation_repository_identity,
            "baseline_commit": baseline,
            "total_scenarios": len(all_ids),
            "selected_scenarios": selected_ids,
            "excluded_scenarios": excluded_ids,
            "mandatory_scenarios": sorted(
                scenario_id
                for scenario_id in self.mandatory_scenario_ids
                if scenario_id in scenarios
            ),
            "selection_reasons": selection_reasons,
            "fallback_reasons": sorted(set(fallback_reasons)),
            "unresolved_impacts": unresolved_impacts,
            "mapping_readiness": mapping_readiness,
            "impacted_scenario_ids": (
                sorted(impacted_scenario_set)
                if impacted_scenario_set is not None
                else None
            ),
            "direct_mapping_count": len(direct_mappings),
            "inferred_mapping_count": len(inferred_mappings),
            "unknown_mapping_count": len(unknown_mappings),
            "analysis_status": analysis_status,
            "selection_timestamp": datetime.now(timezone.utc).isoformat(),
        }

    @staticmethod
    def _has_current_negative_evidence(mapping: dict, mapping_report: dict) -> bool:
        proof = mapping.get("negative_impact_evidence")
        if not isinstance(proof, dict):
            return False
        if (
            proof.get("application_commit") != mapping_report.get("application_commit")
            or proof.get("automation_commit") != mapping_report.get("automation_commit")
            or not proof.get("application_commit")
            or not proof.get("automation_commit")
        ):
            return False
        traversal = proof.get("dependency_traversal")
        if (
            not isinstance(traversal, dict)
            or traversal.get("complete") is not True
            or traversal.get("scenario_component_reachable") is not False
        ):
            return False
        changed_components = proof.get("changed_component")
        relevant_components = proof.get("relevant_application_components")
        evidence = proof.get("evidence")
        if (
            not isinstance(changed_components, list)
            or not changed_components
            or not all(
                isinstance(component, str) and component
                for component in changed_components
            )
            or not isinstance(relevant_components, list)
            or not relevant_components
            or not all(
                isinstance(component, str) and component
                for component in relevant_components
            )
            or not isinstance(evidence, list)
            or not evidence
        ):
            return False
        reachable = traversal.get("reachable_from_changed_components")
        if not isinstance(reachable, list) or not all(
            isinstance(component, str) and component for component in reachable
        ):
            return False
        relevant_component_ids = {
            component.casefold() for component in relevant_components
        }
        if relevant_component_ids.intersection(
            component.casefold() for component in reachable
        ):
            return False
        evidenced_components = {
            item.get("application_component_id", "").casefold()
            for item in evidence
            if isinstance(item, dict)
            and isinstance(item.get("application_component_id"), str)
        }
        return relevant_component_ids.issubset(evidenced_components)
