from __future__ import annotations

import json
import sqlite3
from types import SimpleNamespace
from pathlib import Path

import pytest

from ote.errors import OTEError
from ote.integration.inputs import (
    IntegrationRequest,
    validate_github_credentials,
    validate_request,
)
from ote.integration.orchestrator import OTEIntegrationOrchestrator
from ote.integration.workflow import validate_workflow_environment
from ote.knowledge_base.sqlite_store import SQLiteTestKnowledgeBase
from ote.mapping.impact import ImpactMappingEngine
from ote.selection.engine import TestSelectionEngine as SelectionEngine
from ote.test_discovery.discovery import DiscoveredTest


APP_SHA = "a" * 40
BASE_SHA = "b" * 40
AUTO_SHA = "c" * 40
APP_URL = "https://github.com/example/application"
AUTO_URL = "https://github.com/example/automation"


def integration_request(tmp_path: Path, **overrides) -> IntegrationRequest:
    values = {
        "application_repository": tmp_path / "application",
        "application_repository_url": APP_URL,
        "application_commit": APP_SHA,
        "baseline_commit": BASE_SHA,
        "automation_repository": tmp_path / "automation",
        "automation_repository_url": AUTO_URL,
        "automation_commit": AUTO_SHA,
        "deployment_environment": "staging",
        "report_directory": tmp_path / "reports",
        "database": tmp_path / "ote.sqlite3",
    }
    values.update(overrides)
    return IntegrationRequest(**values)


def test_integration_inputs_validate_url_and_full_shas(tmp_path: Path):
    app_identity, automation_identity = validate_request(
        integration_request(tmp_path)
    )
    assert app_identity == "https://github.com/example/application"
    assert automation_identity == "https://github.com/example/automation"

    with pytest.raises(OTEError, match="HTTPS GitHub"):
        validate_request(
            integration_request(
                tmp_path,
                application_repository_url="https://user:secret@github.com/example/app",
            )
        )
    with pytest.raises(OTEError, match="full Git commit SHA"):
        validate_request(integration_request(tmp_path, application_commit="main"))


def test_integration_execution_requires_explicit_authorization(tmp_path: Path):
    request = integration_request(
        tmp_path,
        execute=True,
        authorize_execution=False,
    )
    with pytest.raises(OTEError, match="explicit execution authorization"):
        validate_request(request)


def test_production_and_llm_need_separate_authorization(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.delenv("OTE_PRODUCTION_EXECUTION_APPROVED", raising=False)
    with pytest.raises(OTEError, match="protected-environment approval"):
        validate_request(
            integration_request(
                tmp_path,
                deployment_environment="production",
                execute=True,
                authorize_execution=True,
                authorize_production=True,
            )
        )

    monkeypatch.delenv("OTE_ALLOW_LLM_CALLS", raising=False)
    with pytest.raises(OTEError, match="OTE_ALLOW_LLM_CALLS"):
        validate_request(integration_request(tmp_path, enable_llm=True))


def test_workflow_credentials_fail_closed():
    with pytest.raises(OTEError, match="OTE_CROSS_REPO_READ_TOKEN"):
        validate_github_credentials(
            private_repositories=True,
            cross_repository_read_token=None,
            update_baseline=False,
            baseline_write_token=None,
        )
    with pytest.raises(OTEError, match="OTE_BASELINE_WRITE_TOKEN"):
        validate_github_credentials(
            private_repositories=True,
            cross_repository_read_token="read-token",
            update_baseline=True,
            baseline_write_token=None,
        )


def test_workflow_payload_pins_repositories_and_defaults_to_dry_run():
    values = {
        "OTE_APPLICATION_REPOSITORY_URL": APP_URL,
        "OTE_APPLICATION_COMMIT": APP_SHA,
        "OTE_BASELINE_COMMIT": BASE_SHA,
        "OTE_AUTOMATION_REPOSITORY_URL": AUTO_URL,
        "OTE_AUTOMATION_COMMIT": AUTO_SHA,
        "OTE_DEPLOYMENT_ENVIRONMENT": "staging",
        "OTE_REQUESTED_MODE": "OPTIMAL",
        "OTE_CROSS_REPO_READ_TOKEN": "secret-is-not-returned",
        "OTE_DRY_RUN": "true",
    }
    result = validate_workflow_environment(values)
    assert result["application_repository"] == "example/application"
    assert result["automation_repository"] == "example/automation"
    assert result["dry_run"] == "true"
    assert all("secret" not in value for value in result.values())


def selection_inventory() -> dict:
    test_names = ["first scenario", "second scenario"]
    tests = []
    for line, name in ((2, test_names[0]), (5, test_names[1])):
        feature = "PIMS/src/test/resources/features/suite.feature"
        tests.append(
            {
                "test_name": name,
                "test_file": feature,
                "framework": "cucumber-junit",
                "execution_identifier": f"{feature}::{name} (line {line})",
                "repository_commit": AUTO_SHA,
                "tags": [],
                "source_line": line,
                "feature": "suite",
            }
        )
    return {
        "repository_commit": AUTO_SHA,
        "tests": tests,
        "test_count": len(tests),
    }


def direct_mapping(scenario_id: str) -> dict:
    return {
        "scenario_id": scenario_id,
        "mapping_type": "DIRECT",
        "evidence": [{"type": "EXACT_UI_TEXT_LOCATOR"}],
        "reason": "Verified source relationship.",
    }


def test_optimal_selection_uses_only_freshly_impacted_verified_scenarios():
    inventory = selection_inventory()
    ids = [item["execution_identifier"] for item in inventory["tests"]]
    manifest = SelectionEngine("app", "automation").select(
        {
            "baseline_commit": BASE_SHA,
            "target_commit": APP_SHA,
            "changed_files": [
                {"path": "src/feature.py", "change_type": "modified"}
            ],
            "warnings": [],
            "analysis_status": "completed",
        },
        inventory,
        {
            "application_commit": APP_SHA,
            "automation_commit": AUTO_SHA,
            "scenario_mappings": [direct_mapping(item) for item in ids],
            "impacted_scenario_ids": [ids[0]],
            "impact_analysis_status": "completed",
            "optimal_readiness": {"optimal_ready": True, "blocking_reasons": []},
            "unresolved_dependencies": [],
            "dependency_cycles": [],
        },
    )
    assert manifest["effective_mode"] == "OPTIMAL"
    assert manifest["selected_scenarios"] == [ids[0]]
    assert manifest["excluded_scenarios"] == [ids[1]]


def test_subset_plan_without_precise_cucumber_filters_fails_safely():
    with pytest.raises(OTEError, match="precise Cucumber"):
        OTEIntegrationOrchestrator._validate_subset_filter(
            {
                "effective_mode": "OPTIMAL",
                "total_scenarios": 2,
                "selected_scenarios": ["suite.feature::scenario (line 2)"],
            },
            {"command": ["mvn", "-Dtest=TestRunner", "test"]},
            "PIMS",
        )


def test_invalid_impact_reference_forces_full_fallback():
    inventory = selection_inventory()
    ids = [item["execution_identifier"] for item in inventory["tests"]]
    manifest = SelectionEngine("app", "automation").select(
        {
            "baseline_commit": BASE_SHA,
            "target_commit": APP_SHA,
            "changed_files": [
                {"path": "src/feature.py", "change_type": "modified"}
            ],
            "warnings": [],
            "analysis_status": "completed",
        },
        inventory,
        {
            "application_commit": APP_SHA,
            "automation_commit": AUTO_SHA,
            "scenario_mappings": [direct_mapping(item) for item in ids],
            "impacted_scenario_ids": ["unknown.feature::unlisted (line 1)"],
            "impact_analysis_status": "completed",
            "optimal_readiness": {"optimal_ready": True, "blocking_reasons": []},
            "unresolved_dependencies": [],
            "dependency_cycles": [],
        },
    )
    assert manifest["effective_mode"] == "FULL"
    assert len(manifest["selected_scenarios"]) == 2
    assert manifest["fallback_reasons"]


def test_dependency_impact_propagates_to_transitive_dependents():
    engine = ImpactMappingEngine("app", "automation")
    components = [
        {"component_id": "src/core.py::Core", "file": "src/core.py"},
        {"component_id": "src/service.py::Service", "file": "src/service.py"},
        {"component_id": "src/ui.py::UI", "file": "src/ui.py"},
    ]
    edges = [
        {"from": "src/service.py::Service", "to": "src/core.py::Core"},
        {"from": "src/ui.py::UI", "to": "src/service.py::Service"},
    ]
    assert engine._dependency_impacts(
        ["src/core.py::Core"],
        edges,
        components,
    ) == ["src/service.py::Service", "src/ui.py::UI"]


def test_dependency_impact_marks_scenarios_of_indirect_dependents():
    engine = ImpactMappingEngine("app", "automation")
    mappings = {
        "application_commit": APP_SHA,
        "automation_commit": AUTO_SHA,
        "application_components": [
            {
                "component_id": "src/core.py::Core",
                "file": "src/core.py",
                "feature": "core",
            },
            {
                "component_id": "src/service.py::Service",
                "file": "src/service.py",
                "feature": "consumer",
            },
        ],
        "dependency_edges": [
            {"from": "src/service.py::Service", "to": "src/core.py::Core"}
        ],
        "scenario_mappings": [
            {
                "scenario_id": "suite.feature::consumer behavior (line 2)",
                "scenario_name": "consumer behavior",
                "scenario_file": "suite.feature",
                "mapping_type": "INFERRED",
                "reason": "feature association",
                "evidence": [],
                "affected_features": ["consumer"],
            }
        ],
        "unknown_mappings": [],
        "unresolved_dependencies": [],
    }
    report = engine.analyze_impact(
        {
            "baseline_commit": BASE_SHA,
            "target_commit": APP_SHA,
            "changed_files": [
                {"path": "src/core.py", "change_type": "modified"}
            ],
        },
        mappings=mappings,
    )
    assert report["changed_components"] == [
        "src/core.py",
        "src/service.py::Service",
    ]
    assert report["affected_features"] == ["consumer", "core"]
    assert report["impacted_scenarios"][0]["scenario_name"] == "consumer behavior"


def successful_execution_report() -> dict:
    selected = ["suite.feature::scenario (line 2)"]
    return {
        "execution_id": "execution-1",
        "application_commit": APP_SHA,
        "baseline_commit": BASE_SHA,
        "dry_run": False,
        "execution_status": "COMPLETED",
        "exit_code": 0,
        "selected_scenario_ids": selected,
        "executed_scenario_ids": selected,
        "passed_scenario_ids": selected,
        "failed_scenario_ids": [],
        "error_scenario_ids": [],
        "skipped_scenario_ids": [],
        "not_executed_scenario_ids": [],
    }


def test_baseline_advances_atomically_after_complete_success(tmp_path: Path):
    store = SQLiteTestKnowledgeBase(tmp_path / "state.sqlite3")
    updated = store.advance_deployment_baseline(
        "staging",
        APP_URL,
        BASE_SHA,
        APP_SHA,
        successful_execution_report(),
    )
    assert updated["commit_sha"] == APP_SHA
    assert store.get_deployment_baseline("staging", APP_URL)["commit_sha"] == APP_SHA

    with pytest.raises(ValueError, match="conflict"):
        store.advance_deployment_baseline(
            "staging",
            APP_URL,
            BASE_SHA,
            "d" * 40,
            {**successful_execution_report(), "application_commit": "d" * 40},
        )
    assert store.get_deployment_baseline("staging", APP_URL)["commit_sha"] == APP_SHA


@pytest.mark.parametrize(
    "updates",
    [
        {"dry_run": True},
        {"execution_status": "FAILED"},
        {"execution_status": "PARTIAL"},
        {"executed_scenario_ids": []},
        {"passed_scenario_ids": []},
        {"not_executed_scenario_ids": ["suite.feature::scenario (line 2)"]},
    ],
)
def test_failed_partial_or_dry_run_cannot_advance_baseline(
    tmp_path: Path, updates: dict
):
    store = SQLiteTestKnowledgeBase(tmp_path / "state.sqlite3")
    report = {**successful_execution_report(), **updates}
    with pytest.raises(ValueError):
        store.advance_deployment_baseline(
            "staging",
            APP_URL,
            BASE_SHA,
            APP_SHA,
            report,
        )
    assert store.get_deployment_baseline("staging", APP_URL) is None


def test_baseline_migration_preserves_existing_tables(tmp_path: Path):
    database = tmp_path / "existing.sqlite3"
    with sqlite3.connect(database) as connection:
        connection.execute("CREATE TABLE existing_records (value TEXT)")
        connection.execute("INSERT INTO existing_records VALUES ('preserve')")
    store = SQLiteTestKnowledgeBase(database)
    store.initialize()
    with sqlite3.connect(database) as connection:
        assert connection.execute(
            "SELECT value FROM existing_records"
        ).fetchone()[0] == "preserve"
        assert connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='deployment_baselines'"
        ).fetchone()


def _pipeline_fakes(monkeypatch: pytest.MonkeyPatch):
    import ote.integration.orchestrator as pipeline

    feature = "PIMS/src/test/resources/features/suite.feature"
    names = [("first scenario", 2), ("second scenario", 5)]
    identifiers = [f"{feature}::{name} (line {line})" for name, line in names]
    inventory = {
        "repository_commit": AUTO_SHA,
        "repository": str(Path("automation")),
        "framework": "cucumber-junit",
        "discovery_timestamp": "2026-01-01T00:00:00+00:00",
        "test_count": len(names),
        "tests": [
            {
                "test_name": name,
                "test_file": feature,
                "framework": "cucumber-junit",
                "execution_identifier": identifier,
                "repository_commit": AUTO_SHA,
                "tags": [],
                "source_line": line,
                "feature": "suite",
            }
            for (name, line), identifier in zip(names, identifiers)
        ],
    }
    discovered = [
        DiscoveredTest(
            test_id=None,
            test_name=name,
            test_file=feature,
            framework="cucumber-junit",
            description=None,
            feature="suite",
            execution_identifier=identifier,
            discovery_timestamp="2026-01-01T00:00:00+00:00",
            repository_commit=AUTO_SHA,
            source_line=line,
        )
        for (name, line), identifier in zip(names, identifiers)
    ]

    class FakeRevisionValidator:
        def validate(self, repository, expected_commit, **kwargs):
            return {
                "repository": str(repository),
                "repository_identity": kwargs["expected_identity"],
                "head": expected_commit,
                "expected_commit": expected_commit,
                "baseline_available": True,
                "worktree_clean": True,
            }

    class FakeChangeAnalyzer:
        def __init__(self, repository):
            pass

        def analyze(self, baseline, target):
            return {
                "baseline_commit": baseline,
                "target_commit": target,
                "changed_files": [
                    {"path": "src/feature.py", "change_type": "modified"}
                ],
                "analysis_status": "completed",
                "warnings": [],
            }

    class FakeDiscovery:
        def __init__(self, repository):
            self.last_tests = discovered

        def discover(self):
            return inventory

    candidate_mappings = {
        "application_commit": APP_SHA,
        "automation_commit": AUTO_SHA,
        "dependency_edges": [],
        "scenario_mappings": [],
    }
    impact = {
        "analysis_status": "completed",
        "changed_components": ["src/feature.py"],
        "affected_features": ["suite"],
        "impacted_scenarios": [
            {
                "scenario_id": identifiers[0],
                "scenario_file": feature,
                "scenario_name": names[0][0],
                "reason": "Changed source dependency",
            }
        ],
        "unresolved_impacts": [],
        "unresolved_dependencies": [],
    }

    class FakeImpactEngine:
        def __init__(self, *args):
            pass

        def build_mappings(self):
            return candidate_mappings

        def analyze_impact(self, change_report, mappings=None):
            return impact

    mappings = [
        {
            "scenario_id": identifier,
            "scenario_name": name,
            "scenario_source_location": {
                "feature_file": feature,
                "scenario_line": line,
            },
            "classification": "DIRECT_VERIFIED",
            "verification_explanation": "Exact source evidence",
            "evidence": [{"evidence_type": "EXACT_UI_TEXT_LOCATOR"}],
        }
        for (name, line), identifier in zip(names, identifiers)
    ]

    class FakeVerifiedMappingEngine:
        def __init__(self, *args):
            pass

        def build_review_report(self, candidate_report):
            return {
                "review_id": "review-1",
                "application_commit": APP_SHA,
                "automation_commit": AUTO_SHA,
                "proposed_mappings": mappings,
                "unresolved_step_definitions": [],
                "dependency_analysis": {
                    "complete": True,
                    "unresolved_relationships": [],
                    "dynamic_dependencies": [],
                    "cycles": [],
                },
                "optimal_readiness": {
                    "total_scenarios": 2,
                    "verified_mappings": 2,
                    "inferred_mappings": 0,
                    "unknown_mappings": 0,
                    "optimal_ready": True,
                    "blocking_reasons": [],
                },
                "generated_at": "2026-01-01T00:00:00+00:00",
            }

    class FakeExecutionOrchestrator:
        def __init__(self, *args, **kwargs):
            self.adapter = SimpleNamespace(
                project_directory=SimpleNamespace(name="PIMS")
            )

        def plan(self, manifest_path, shadow=False):
            manifest = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
            return {
                "execution_id": "execution-dry-run",
                "selection_id": manifest["selection_id"],
                "application_commit": APP_SHA,
                "automation_commit": AUTO_SHA,
                "baseline_commit": BASE_SHA,
                "requested_mode": manifest["requested_mode"],
                "effective_mode": (
                    "SHADOW" if shadow else manifest["effective_mode"]
                ),
                "execution_status": "NOT_EXECUTED",
                "selected_scenario_ids": manifest["selected_scenarios"],
                "executed_scenario_ids": [],
                "passed_scenario_ids": [],
                "failed_scenario_ids": [],
                "error_scenario_ids": [],
                "skipped_scenario_ids": [],
                "not_selected_scenario_ids": manifest["excluded_scenarios"],
                "not_executed_scenario_ids": manifest["selected_scenarios"],
                "selected_scenarios": len(manifest["selected_scenarios"]),
                "executed_scenarios": 0,
                "passed": 0,
                "failed": 0,
                "errors": 0,
                "skipped": 0,
                "not_selected": len(manifest["excluded_scenarios"]),
                "not_executed": len(manifest["selected_scenarios"]),
                "duration_ms": None,
                "command": [
                    "mvn",
                    "--batch-mode",
                    "-Dtest=TestRunner",
                    "-Dcucumber.features=src/test/resources/features/suite.feature:2",
                    "-Dcucumber.filter.name=^first scenario$",
                    "test",
                ],
                "resolved_scenario_records": [
                    {
                        "feature_file": "src/test/resources/features/suite.feature",
                        "scenario_line": 2,
                        "example_line": None,
                    }
                ],
            }

    monkeypatch.setattr(pipeline, "GitRevisionValidator", FakeRevisionValidator)
    monkeypatch.setattr(pipeline, "GitChangeAnalyzer", FakeChangeAnalyzer)
    monkeypatch.setattr(pipeline, "TestDiscoveryEngine", FakeDiscovery)
    monkeypatch.setattr(pipeline, "ImpactMappingEngine", FakeImpactEngine)
    monkeypatch.setattr(pipeline, "VerifiedMappingEngine", FakeVerifiedMappingEngine)
    monkeypatch.setattr(pipeline, "ExecutionOrchestrator", FakeExecutionOrchestrator)
    return identifiers


def test_pipeline_creates_fresh_dry_run_manifest_without_baseline_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    identifiers = _pipeline_fakes(monkeypatch)
    report_dir = tmp_path / "reports"
    report_dir.mkdir()
    historical = report_dir / "execution-manifest-history.json"
    historical.write_text('{"historical":true}\n', encoding="utf-8")
    request = integration_request(
        tmp_path,
        report_directory=report_dir,
        database=tmp_path / "state.sqlite3",
    )
    report = OTEIntegrationOrchestrator(request).run()
    manifest_path = Path(report["reports"]["execution_manifest"])
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest_path.name != historical.name
    assert json.loads(historical.read_text(encoding="utf-8")) == {"historical": True}
    assert manifest["application_repository_identity"] == APP_URL
    assert manifest["automation_repository_identity"] == AUTO_URL
    assert manifest["requested_mode"] == "OPTIMAL"
    assert manifest["effective_mode"] == "OPTIMAL"
    assert manifest["selected_scenarios"] == [identifiers[0]]
    assert manifest["excluded_scenarios"] == [identifiers[1]]
    assert report["summary"]["execution_status"] == "NOT_EXECUTED"
    assert report["summary"]["not_executed"] == 1
    assert report["email_notification"]["sent"] is False
    assert report["baseline_update"]["status"] == "not_requested"
    assert SQLiteTestKnowledgeBase(request.database).get_deployment_baseline(
        "staging", APP_URL
    ) is None
    assert Path(report["reports"]["integration_report"]).is_file()


def test_integration_shadow_keeps_prediction_and_plans_full_execution(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    _pipeline_fakes(monkeypatch)
    request = integration_request(
        tmp_path,
        requested_mode="SHADOW",
        report_directory=tmp_path / "shadow-reports",
        database=tmp_path / "shadow.sqlite3",
    )
    report = OTEIntegrationOrchestrator(request).run()
    manifest = json.loads(
        Path(report["reports"]["execution_manifest"]).read_text(encoding="utf-8")
    )

    assert manifest["requested_mode"] == "SHADOW"
    assert manifest["effective_mode"] == "OPTIMAL"
    assert len(manifest["selected_scenarios"]) == 1
    assert report["summary"]["requested_mode"] == "SHADOW"
    assert report["summary"]["effective_mode"] == "SHADOW"
