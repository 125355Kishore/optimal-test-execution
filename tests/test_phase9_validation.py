from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from ote.cli import main
from ote.llm.analyzer import SemanticImpactAnalyzer
from ote.llm.providers import LLMConfig, LLMResult
from ote.selection.engine import TestSelectionEngine as SelectionEngine
from ote.validation.accuracy import (
    calculate_selection_metrics,
    compare_shadow_outcomes,
)
from ote.validation.controlled import run_controlled_validation
from ote.validation.shadow import build_shadow_validation_report


APP_SHA = "a" * 40
AUTO_SHA = "b" * 40
SCENARIO_IDS = [
    f"features/controlled.feature::scenario-{index} (line {index})"
    for index in range(1, 5)
]


def _inventory() -> dict:
    tests = []
    for index, scenario_id in enumerate(SCENARIO_IDS, 1):
        tests.append(
            {
                "test_file": "features/controlled.feature",
                "test_name": f"scenario-{index}",
                "source_line": index,
                "tags": [],
            }
        )
    return {
        "repository_commit": AUTO_SHA,
        "tests": tests,
    }


def _mapping_report(
    *,
    impacted: list[str] | None = None,
    mappings: list[dict] | None = None,
    **overrides,
) -> dict:
    complete = mappings or [
        {
            "scenario_id": scenario_id,
            "mapping_type": "DIRECT",
            "evidence": [{"evidence_type": "SYNTHETIC_TEST_EVIDENCE"}],
            "reason": "Synthetic validation evidence",
        }
        for scenario_id in SCENARIO_IDS
    ]
    report = {
        "application_commit": APP_SHA,
        "automation_commit": AUTO_SHA,
        "scenario_mappings": complete,
        "require_complete_mappings": True,
        "impacted_scenario_ids": (
            [SCENARIO_IDS[0]] if impacted is None else impacted
        ),
        "impact_analysis_status": "completed",
        "unresolved_dependencies": [],
        "dependency_cycles": [],
        "optimal_readiness": {"optimal_ready": True, "blocking_reasons": []},
    }
    report.update(overrides)
    return report


def _select(mapping_report: dict, changed_files: list[dict] | None = None) -> dict:
    change_report = {
        "baseline_commit": "0" * 40,
        "target_commit": APP_SHA,
        "changed_files": changed_files
        or [{"path": "src/coverage.ts", "change_type": "modified"}],
        "analysis_status": "completed",
        "warnings": [],
    }
    return SelectionEngine("fixture/app", "fixture/automation").select(
        change_report,
        _inventory(),
        mapping_report,
        requested_mode="OPTIMAL",
    )


def test_controlled_matrix_proves_subset_and_keeps_safety_fallbacks():
    report = run_controlled_validation()
    cases = {item["case"]: item for item in report["cases"]}

    for case_name in (
        "single_function_change",
        "single_ui_component_change",
        "single_api_behavior_change",
        "multiple_independent_module_changes",
    ):
        case = cases[case_name]
        manifest = case["manifest"]
        metrics = case["comparison"]["accuracy_metrics"]
        assert manifest["effective_mode"] == "OPTIMAL"
        assert manifest["selected_scenarios"]
        assert manifest["excluded_scenarios"]
        assert metrics["false_negative_exclusions"] == 0
        assert metrics["false_positive_selections"] == 0

    for case_name in (
        "shared_utility_modification",
        "configuration_change",
        "new_application_functionality",
        "unsupported_source_change",
    ):
        case = cases[case_name]
        assert case["manifest"]["effective_mode"] == "FULL"
        assert not case["manifest"]["excluded_scenarios"]

    shared = cases["shared_utility_modification"]
    assert len(shared["expected_impacted_scenario_ids"]) == 2
    assert shared["manifest"]["fallback_reasons"]
    assert report["automation_executed"] is False
    assert report["llm_calls"] == 0
    assert all(case["synthetic_fixture"] for case in report["cases"])


def test_accuracy_metrics_detect_false_negative_false_positive_and_reduction():
    metrics = calculate_selection_metrics(
        SCENARIO_IDS,
        [SCENARIO_IDS[0], SCENARIO_IDS[2]],
        [SCENARIO_IDS[0], SCENARIO_IDS[1]],
    )
    assert metrics["selection_reduction_percent"] == 50.0
    assert metrics["false_negative_exclusions"] == 1
    assert metrics["missed_impacted_scenario_ids"] == [SCENARIO_IDS[1]]
    assert metrics["false_positive_selections"] == 1
    assert metrics["false_positive_scenario_ids"] == [SCENARIO_IDS[2]]


def test_selection_falls_back_when_mapping_evidence_is_missing():
    incomplete = _mapping_report(
        mappings=[
            {
                "scenario_id": SCENARIO_IDS[0],
                "mapping_type": "DIRECT",
                "evidence": [{"evidence_type": "SYNTHETIC_TEST_EVIDENCE"}],
            }
        ]
    )
    result = _select(incomplete)
    assert result["effective_mode"] == "FULL"
    assert any("incomplete" in reason for reason in result["fallback_reasons"])


@pytest.mark.parametrize(
    "overrides",
    [
        {"impact_analysis_status": "partial"},
        {"impacted_scenario_ids": [SCENARIO_IDS[0], "unknown-scenario"]},
        {"application_commit": "c" * 40},
        {"shared_dependency_changes": [{"component_id": "src/shared.ts"}]},
    ],
)
def test_incomplete_or_stale_impact_evidence_falls_back(overrides: dict):
    result = _select(_mapping_report(**overrides))
    assert result["effective_mode"] == "FULL"
    assert result["selected_scenarios"] == [
        SelectionEngine.scenario_id(test) for test in _inventory()["tests"]
    ]


def test_incomplete_dependency_graph_falls_back():
    mapping = _mapping_report(unresolved_dependencies=[{"type": "dynamic_import"}])
    assert _select(mapping)["effective_mode"] == "FULL"


class _MockProvider:
    def __init__(self, content: str, status: str = "completed"):
        self.content = content
        self.status = status
        self.calls = 0

    def analyze(self, prompt: str) -> LLMResult:
        self.calls += 1
        return LLMResult(
            content=self.content,
            provider="mock",
            model="fixture",
            status=self.status,
            error="mock provider unavailable" if self.status != "completed" else None,
        )


def _payload(scenario_ids: list[str]) -> str:
    return json.dumps(
        {
            "change_summary": "Synthetic controlled change.",
            "affected_features": ["synthetic"],
            "impacted_scenarios": [
                {
                    "scenario_id": scenario_id,
                    "impact_type": "INDIRECT",
                    "reason": "Mocked indirect dependency evidence.",
                    "supporting_evidence": ["synthetic dependency edge"],
                    "confidence": "HIGH",
                }
                for scenario_id in scenario_ids
            ],
            "potentially_uncovered_behaviors": [],
            "unresolved_impacts": [],
            "risk_level": "LOW",
            "full_regression_recommended": False,
        }
    )


def _semantic_analyzer(
    provider: _MockProvider,
    deterministic_ids: list[str],
) -> SemanticImpactAnalyzer:
    analyzer = SemanticImpactAnalyzer(
        "synthetic/app",
        "synthetic/automation",
        provider=provider,
        llm_config=LLMConfig(provider="openai-compatible", model="fixture"),
    )
    analyzer.context_builder = SimpleNamespace(
        build=lambda _change: {
            "deterministic_scenario_mappings": [
                {
                    "scenario_id": scenario_id,
                    "affected_features": ["synthetic"],
                }
                for scenario_id in deterministic_ids
            ],
            "automation_scenarios": {item: {} for item in SCENARIO_IDS},
            "automation": {"commit": AUTO_SHA},
            "unresolved_step_definitions": [],
            "unresolved_dependencies": [],
            "truncated": False,
        }
    )
    return analyzer


def test_mocked_llm_agreement_and_additional_indirect_impact():
    provider = _MockProvider(_payload([SCENARIO_IDS[0], SCENARIO_IDS[1]]))
    report = _semantic_analyzer(provider, [SCENARIO_IDS[0]]).analyze(
        {"target_commit": APP_SHA, "baseline_commit": "0" * 40}
    )
    assert provider.calls == 1
    assert report["analysis_status"] == "completed"
    classifications = {
        item["scenario_id"]: item["classification"]
        for item in report["impacted_scenarios"]
    }
    assert classifications[SCENARIO_IDS[0]] == "BOTH_SUPPORTED"
    assert classifications[SCENARIO_IDS[1]] == "LLM_SUPPORTED"


def test_llm_deterministic_disagreement_forces_full_selection():
    provider = _MockProvider(_payload([SCENARIO_IDS[1]]))
    semantic = _semantic_analyzer(provider, [SCENARIO_IDS[0]]).analyze(
        {"target_commit": APP_SHA, "baseline_commit": "0" * 40}
    )
    result = SelectionEngine("fixture/app", "fixture/automation").select(
        {
            "baseline_commit": "0" * 40,
            "target_commit": APP_SHA,
            "changed_files": [{"path": "src/coverage.ts", "change_type": "modified"}],
            "analysis_status": "completed",
            "warnings": [],
        },
        _inventory(),
        _mapping_report(),
        semantic,
        requested_mode="OPTIMAL",
    )
    assert result["effective_mode"] == "FULL"
    assert any("disagree" in reason for reason in result["fallback_reasons"])


def test_llm_missing_recommendation_does_not_remove_deterministic_impact():
    provider = _MockProvider(_payload([]))
    report = _semantic_analyzer(provider, [SCENARIO_IDS[0]]).analyze(
        {"target_commit": APP_SHA, "baseline_commit": "0" * 40}
    )
    assert report["impacted_scenarios"][0]["classification"] == "DETERMINISTIC_SUPPORTED"


@pytest.mark.parametrize(
    ("content", "status", "expected_status"),
    [
        (_payload(["invented-scenario"]), "completed", "fallback_invalid_response"),
        ("not-json", "completed", "fallback_invalid_json"),
        (_payload([SCENARIO_IDS[0]]), "failed", "fallback_provider_error"),
    ],
)
def test_invalid_or_failed_mocked_llm_never_justifies_exclusion(
    content: str,
    status: str,
    expected_status: str,
):
    report = _semantic_analyzer(
        _MockProvider(content, status=status),
        [SCENARIO_IDS[0]],
    ).analyze({"target_commit": APP_SHA, "baseline_commit": "0" * 40})
    result = SelectionEngine("fixture/app", "fixture/automation").select(
        {
            "baseline_commit": "0" * 40,
            "target_commit": APP_SHA,
            "changed_files": [{"path": "src/coverage.ts", "change_type": "modified"}],
            "analysis_status": "completed",
            "warnings": [],
        },
        _inventory(),
        _mapping_report(),
        report,
        requested_mode="OPTIMAL",
    )
    assert report["analysis_status"] == expected_status
    assert result["effective_mode"] == "FULL"


def test_shadow_comparison_reports_excluded_failures_and_dry_run_cli(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    outcomes = compare_shadow_outcomes(
        scenario_ids=SCENARIO_IDS,
        predicted_selected_ids=[SCENARIO_IDS[0]],
        failed_ids=[SCENARIO_IDS[1]],
        error_ids=[],
        execution_status="FAILED",
        not_executed=0,
        unexpected_scenarios=[],
        observed_scenario_ids=SCENARIO_IDS,
    )
    assert outcomes["status"] == "COMPARED"
    assert outcomes["failed_would_be_missed"] == 1
    assert outcomes["failed_would_be_missed_scenario_ids"] == [SCENARIO_IDS[1]]

    monkeypatch.setattr(
        "ote.cli.run_controlled_validation",
        lambda: {"validation_mode": "controlled", "dry_run": True},
    )
    output = tmp_path / "controlled.json"
    assert main(
        [
            "validate-selection",
            "--mode",
            "controlled",
            "--dry-run",
            "--output",
            str(output),
        ]
    ) == 0
    assert json.loads(output.read_text(encoding="utf-8"))["dry_run"] is True


def test_shadow_cli_only_plans_and_can_compare_prior_results(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    scenario_ids = [
        "features/controlled.feature::scenario-1 (line 1)",
        "features/controlled.feature::scenario-2 (line 2)",
    ]
    manifest = {
        "selection_id": "fixture-selection",
        "application_commit": "a" * 40,
        "automation_commit": "b" * 40,
        "baseline_commit": "c" * 40,
        "requested_mode": "OPTIMAL",
        "effective_mode": "OPTIMAL",
        "total_scenarios": 2,
        "selected_scenarios": [scenario_ids[0]],
        "excluded_scenarios": [scenario_ids[1]],
        "impacted_scenario_ids": [scenario_ids[0], scenario_ids[1]],
    }

    class FakeExecutionOrchestrator:
        def __init__(self, *args, **kwargs):
            pass

        def load_manifest(self, _path):
            return manifest

        def plan(self, _path, shadow=False):
            assert shadow is True
            return {
                "effective_mode": "SHADOW",
                "execution_status": "NOT_EXECUTED",
                "command": ["mvn", "test"],
                "selected_scenarios": 2,
            }

    monkeypatch.setattr(
        "ote.cli.ExecutionOrchestrator",
        FakeExecutionOrchestrator,
    )
    prior = {
        "selection_id": manifest["selection_id"],
        "application_commit": manifest["application_commit"],
        "automation_commit": manifest["automation_commit"],
        "baseline_commit": manifest["baseline_commit"],
        "effective_mode": "SHADOW",
        "execution_status": "FAILED",
        "executed_scenario_ids": scenario_ids,
        "failed_scenario_ids": [scenario_ids[1]],
        "error_scenario_ids": [],
        "not_executed": 0,
        "unexpected_scenarios": [],
    }
    execution_path = tmp_path / "shadow-execution.json"
    execution_path.write_text(json.dumps(prior), encoding="utf-8")
    output = tmp_path / "shadow-validation.json"
    assert main(
        [
            "validate-selection",
            "--mode",
            "shadow",
            "--dry-run",
            "--manifest",
            str(tmp_path / "manifest.json"),
            "--app-repo",
            str(tmp_path / "application"),
            "--automation-repo",
            str(tmp_path / "automation"),
            "--execution-report",
            str(execution_path),
            "--output",
            str(output),
        ]
    ) == 0
    result = json.loads(output.read_text(encoding="utf-8"))
    assert result["automation_executed_by_this_command"] is False
    assert result["full_regression_outcomes"]["failed_would_be_missed"] == 1


def test_shadow_comparison_rejects_stale_outcome_revision():
    manifest = {
        "selection_id": "current",
        "application_commit": "a" * 40,
        "automation_commit": "b" * 40,
        "baseline_commit": "c" * 40,
        "selected_scenarios": [SCENARIO_IDS[0]],
        "excluded_scenarios": SCENARIO_IDS[1:],
        "total_scenarios": len(SCENARIO_IDS),
        "impacted_scenario_ids": [SCENARIO_IDS[0]],
    }
    execution = {
        "selection_id": "stale",
        "application_commit": manifest["application_commit"],
        "automation_commit": manifest["automation_commit"],
        "baseline_commit": manifest["baseline_commit"],
        "effective_mode": "SHADOW",
    }
    with pytest.raises(ValueError, match="stale or mismatched selection_id"):
        build_shadow_validation_report(
            manifest,
            {"effective_mode": "SHADOW", "execution_status": "NOT_EXECUTED"},
            execution,
        )
