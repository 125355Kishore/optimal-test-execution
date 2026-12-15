from __future__ import annotations

from typing import Any


def calculate_selection_metrics(
    scenario_ids: list[str],
    selected_ids: list[str],
    expected_impacted_ids: list[str],
) -> dict[str, Any]:
    universe = set(scenario_ids)
    selected = set(selected_ids)
    impacted = set(expected_impacted_ids)
    if len(universe) != len(scenario_ids):
        raise ValueError("Scenario universe contains duplicate identifiers.")
    if len(selected) != len(selected_ids):
        raise ValueError("Selected scenarios contain duplicate identifiers.")
    if len(impacted) != len(expected_impacted_ids):
        raise ValueError("Expected impacted scenarios contain duplicate identifiers.")
    if not selected.issubset(universe):
        raise ValueError("Selection contains scenario identifiers outside the inventory.")
    if not impacted.issubset(universe):
        raise ValueError("Impact evidence contains scenario identifiers outside the inventory.")

    excluded = universe - selected
    missed = impacted & excluded
    false_positives = selected - impacted
    unaffected = universe - impacted
    total = len(universe)
    return {
        "total_scenarios": total,
        "selected_scenarios": len(selected),
        "excluded_scenarios": len(excluded),
        "selection_reduction_percent": (
            round((total - len(selected)) / total * 100, 2) if total else 0.0
        ),
        "expected_impacted_scenarios": len(impacted),
        "missed_impacted_scenarios": len(missed),
        "missed_impacted_scenario_ids": sorted(missed),
        "false_negative_exclusions": len(missed),
        "false_negative_rate_percent": (
            round(len(missed) / len(impacted) * 100, 2) if impacted else 0.0
        ),
        "false_positive_selections": len(false_positives),
        "false_positive_scenario_ids": sorted(false_positives),
        "false_positive_rate_percent": (
            round(len(false_positives) / len(unaffected) * 100, 2)
            if unaffected
            else 0.0
        ),
        "evidence_basis": "supplied impacted-scenario identifiers",
    }


def build_manifest_comparison(
    *,
    evidence_scope: str,
    change_report: dict,
    impact_report: dict,
    manifest: dict,
    mapping_review: dict | None = None,
) -> dict:
    scenario_ids = list(manifest.get("selected_scenarios", [])) + list(
        manifest.get("excluded_scenarios", [])
    )
    if len(scenario_ids) != manifest.get("total_scenarios"):
        raise ValueError("Manifest selected/excluded IDs do not cover the inventory.")
    impacted_ids = [
        item["scenario_id"]
        for item in impact_report.get("impacted_scenarios", [])
        if isinstance(item, dict) and isinstance(item.get("scenario_id"), str)
    ]
    metrics = calculate_selection_metrics(
        scenario_ids,
        list(manifest.get("selected_scenarios", [])),
        impacted_ids,
    )
    evidence_by_scenario: dict[str, list[dict]] = {}
    for mapping in (mapping_review or {}).get("proposed_mappings", []):
        scenario_id = mapping.get("scenario_id")
        if not scenario_id:
            continue
        evidence_by_scenario[scenario_id] = [
            {
                "evidence_type": evidence.get("evidence_type"),
                "evidence_reference": evidence.get("evidence_reference"),
                "verification_status": evidence.get("verification_status"),
                "verification_explanation": evidence.get(
                    "verification_explanation"
                ),
            }
            for evidence in mapping.get("evidence", [])
        ]
    return {
        "schema_version": "1.0",
        "evidence_scope": evidence_scope,
        "selection_id": manifest.get("selection_id"),
        "application_commit": manifest.get("application_commit"),
        "automation_commit": manifest.get("automation_commit"),
        "application_change_types": sorted(
            {
                item.get("change_type", "unknown")
                for item in change_report.get("changed_files", [])
            }
        ),
        "changed_components": impact_report.get("changed_components", []),
        "affected_features": impact_report.get("affected_features", []),
        "requested_mode": manifest.get("requested_mode"),
        "effective_mode": manifest.get("effective_mode"),
        "selected_scenarios": [
            {
                "scenario_id": scenario_id,
                "reason": manifest.get("selection_reasons", {}).get(scenario_id),
                "evidence": evidence_by_scenario.get(scenario_id, []),
            }
            for scenario_id in manifest.get("selected_scenarios", [])
        ],
        "excluded_scenarios": [
            {
                "scenario_id": scenario_id,
                "reason": manifest.get("selection_reasons", {}).get(scenario_id),
                "evidence": evidence_by_scenario.get(scenario_id, []),
            }
            for scenario_id in manifest.get("excluded_scenarios", [])
        ],
        "fallback_reasons": manifest.get("fallback_reasons", []),
        "accuracy_metrics": metrics,
        "limitations": (
            ["Synthetic fixture evidence; not production accuracy evidence."]
            if evidence_scope == "synthetic"
            else [
                "Read-only impact analysis is not measured production accuracy.",
                "No automation execution outcomes are included unless separately supplied.",
            ]
        ),
    }


def compare_shadow_outcomes(
    *,
    scenario_ids: list[str],
    predicted_selected_ids: list[str],
    failed_ids: list[str],
    error_ids: list[str],
    execution_status: str,
    not_executed: int,
    unexpected_scenarios: list[str],
    observed_scenario_ids: list[str] | None = None,
) -> dict:
    failed_or_error = sorted(set(failed_ids) | set(error_ids))
    universe = set(scenario_ids)
    if len(universe) != len(scenario_ids):
        raise ValueError("Shadow scenario universe contains duplicate identifiers.")
    if len(set(predicted_selected_ids)) != len(predicted_selected_ids):
        raise ValueError("Shadow prediction contains duplicate scenario identifiers.")
    if not set(predicted_selected_ids).issubset(universe):
        raise ValueError("Shadow prediction references scenarios outside the inventory.")
    unknown_outcomes = sorted(set(failed_or_error) - universe)
    excluded = universe - set(predicted_selected_ids)
    missed = sorted(set(failed_or_error) & excluded)
    observed = set(observed_scenario_ids or [])
    incomplete_outcomes = sorted(universe - observed)
    unknown_observed = sorted(observed - universe)
    fully_observed = (
        observed_scenario_ids is not None
        and observed == universe
        and len(observed_scenario_ids) == len(observed)
        and not_executed == 0
        and not unexpected_scenarios
        and not unknown_outcomes
        and not unknown_observed
        and execution_status in {"COMPLETED", "FAILED"}
    )
    return {
        "status": "COMPARED" if fully_observed else "INCOMPLETE",
        "execution_status": execution_status,
        "full_suite_fully_observed": fully_observed,
        "scenario_count": len(universe),
        "predicted_selected_scenarios": len(set(predicted_selected_ids)),
        "predicted_excluded_scenarios": len(excluded),
        "observed_failed_or_error_scenarios": len(failed_or_error),
        "failed_or_error_scenario_ids": failed_or_error,
        "failed_would_be_missed": len(missed),
        "failed_would_be_missed_scenario_ids": missed,
        "unknown_outcome_scenario_ids": unknown_outcomes,
        "unknown_observed_scenario_ids": unknown_observed,
        "unobserved_scenario_ids": incomplete_outcomes,
        "selection_reduction_percent": (
            round(
                (len(universe) - len(set(predicted_selected_ids)))
                / len(universe)
                * 100,
                2,
            )
            if universe
            else 0.0
        ),
        "accuracy_interpretation": (
            "Failure-observation comparison only; passing scenarios do not prove "
            "that exclusions are safe."
        ),
    }
