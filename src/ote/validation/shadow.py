from __future__ import annotations

from ote.validation.accuracy import calculate_selection_metrics, compare_shadow_outcomes


def build_shadow_validation_report(
    manifest: dict,
    plan: dict,
    execution_report: dict | None = None,
) -> dict:
    scenario_ids = list(manifest.get("selected_scenarios", [])) + list(
        manifest.get("excluded_scenarios", [])
    )
    impacted_ids = manifest.get("impacted_scenario_ids")
    metrics = None
    metrics_note = None
    if isinstance(impacted_ids, list):
        metrics = calculate_selection_metrics(
            scenario_ids,
            list(manifest.get("selected_scenarios", [])),
            impacted_ids,
        )
    else:
        metrics_note = (
            "Manifest does not contain validated impacted scenario IDs; "
            "selection accuracy cannot be calculated."
        )

    outcome_comparison = None
    if execution_report is not None:
        if execution_report.get("effective_mode") != "SHADOW":
            raise ValueError("Outcome report must come from a SHADOW execution.")
        for field in (
            "selection_id",
            "application_commit",
            "automation_commit",
            "baseline_commit",
        ):
            expected = manifest.get(field)
            if not expected or execution_report.get(field) != expected:
                raise ValueError(
                    f"Shadow outcome report has a stale or mismatched {field}."
                )
        outcome_comparison = compare_shadow_outcomes(
            scenario_ids=scenario_ids,
            predicted_selected_ids=list(manifest.get("selected_scenarios", [])),
            failed_ids=execution_report.get("failed_scenario_ids", []),
            error_ids=execution_report.get("error_scenario_ids", []),
            execution_status=execution_report.get("execution_status", "UNKNOWN"),
            not_executed=execution_report.get("not_executed", len(scenario_ids)),
            unexpected_scenarios=execution_report.get("unexpected_scenarios", []),
            observed_scenario_ids=execution_report.get(
                "executed_scenario_ids", []
            ),
        )
    return {
        "schema_version": "1.0",
        "validation_mode": "shadow",
        "evidence_scope": manifest.get("evidence_scope", "manifest"),
        "dry_run": True,
        "automation_executed_by_this_command": False,
        "selection_id": manifest.get("selection_id"),
        "requested_mode": manifest.get("requested_mode"),
        "proposed_effective_mode": manifest.get("effective_mode"),
        "shadow_plan": {
            "effective_mode": plan.get("effective_mode"),
            "execution_status": plan.get("execution_status"),
            "command": plan.get("command"),
            "full_suite_selected_scenarios": plan.get("selected_scenarios"),
            "predicted_subset_scenario_ids": manifest.get("selected_scenarios", []),
            "predicted_excluded_scenario_ids": manifest.get(
                "excluded_scenarios", []
            ),
        },
        "selection_accuracy": metrics,
        "selection_accuracy_note": metrics_note,
        "full_regression_outcomes": outcome_comparison,
        "limitations": [
            "This command only plans shadow execution; actual regression requires the separate explicit execute-tests --execute --shadow command.",
            "A zero missed-failure count is not proof that excluded scenarios are safe.",
        ],
    }
