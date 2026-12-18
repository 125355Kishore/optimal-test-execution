from __future__ import annotations

import sqlite3
import subprocess
from pathlib import Path

import pytest

from ote.selection.engine import TestSelectionEngine
from ote.knowledge_base.sqlite_store import SQLiteTestKnowledgeBase
from ote.errors import OTEError
from ote.cli import main
from tests.git_helper import git_executable


GIT = git_executable()


def scenario(test_file: str, name: str, line: int = 1) -> str:
    return f"{test_file}::{name} (line {line})"


def inventory(
    commit: str = "automation-1",
    names: list[str] | None = None,
    tags: dict[str, list[str]] | None = None,
) -> dict:
    names = names or ["invalid login", "valid login"]
    tags = tags or {}
    tests = []
    for index, name in enumerate(names, start=1):
        test_file = "features/login.feature"
        tests.append({
            "test_id": None,
            "test_name": name,
            "test_file": test_file,
            "framework": "cucumber-junit",
            "description": None,
            "feature": "authentication",
            "tags": tags.get(name, []),
            "referenced_page_objects": ["LoginPage"],
            "referenced_apis": ["/api/login"],
            "dependencies": [],
            "fixtures": [],
            "execution_identifier": scenario(test_file, name, index),
            "discovery_timestamp": "2026-01-01T00:00:00+00:00",
            "repository_commit": commit,
            "mapping_status": "inferred",
            "mapping_evidence": [],
            "source_line": index,
            "parameterized": False,
        })
    return {
        "schema_version": "1.0",
        "repository": "fixture/automation",
        "repository_commit": commit,
        "framework": "cucumber-junit",
        "frameworks": ["cucumber-junit"],
        "discovery_timestamp": "2026-01-01T00:00:00+00:00",
        "test_count": len(tests),
        "tests": tests,
        "warnings": [],
    }


def change_report(
    base: str = "app-base",
    head: str = "app-head",
    changed_files: list[dict] | None = None,
) -> dict:
    return {
        "schema_version": "1.0",
        "baseline_commit": base,
        "target_commit": head,
        "changed_files": changed_files or [],
        "analysis_status": "completed",
        "warnings": [],
    }


def mapping_report(
    app_commit: str = "app-head",
    automation_commit: str = "automation-1",
    mappings: list[dict] | None = None,
    unresolved_dependencies: list | None = None,
    dependency_cycles: list | None = None,
) -> dict:
    return {
        "schema_version": "1.0",
        "application_commit": app_commit,
        "automation_commit": automation_commit,
        "scenario_mappings": mappings or [],
        "unresolved_dependencies": unresolved_dependencies or [],
        "dependency_cycles": dependency_cycles or [],
    }


def direct_mapping(name: str = "invalid login", evidence: bool = True) -> dict:
    line = 2 if name == "valid login" else 1
    sid = scenario("features/login.feature", name, line)
    return {
        "scenario_id": sid,
        "scenario_name": name,
        "scenario_file": "features/login.feature",
        "mapping_type": "DIRECT",
        "reason": "API route matches changed login component",
        "evidence": [{"type": "API_ROUTE", "detail": "/api/login"}] if evidence else [],
        "affected_features": ["authentication"],
    }


def selector() -> TestSelectionEngine:
    return TestSelectionEngine(
        "fixture/app",
        "fixture/automation",
    )


def test_single_direct_optimal():
    inv = inventory()
    report = selector().select(
        change_report(changed_files=[{"path": "src/auth.ts", "change_type": "modified"}]),
        inv,
        mapping_report(mappings=[direct_mapping()]),
    )
    assert report["requested_mode"] == "OPTIMAL"
    assert report["effective_mode"] == "OPTIMAL"
    assert len(report["selected_scenarios"]) == 1


def test_verified_safe_exclusions_reduce_optimal_subset():
    inv = inventory(names=["direct impact", "independent input"])
    direct = direct_mapping("direct impact")
    negative = {
        "scenario_id": scenario("features/login.feature", "independent input", 2),
        "scenario_name": "independent input",
        "scenario_file": "features/login.feature",
        "mapping_type": "NOT_IMPACTED_WITH_EVIDENCE",
        "reason": "Dependency traversal cannot reach the independent input component.",
        "evidence": [{"application_component_id": "src/input.tsx::AnalysisForm"}],
        "negative_impact_evidence": {
            "application_commit": "app-head",
            "automation_commit": "automation-1",
            "changed_component": ["src/results.tsx::ResultsDisplay"],
            "relevant_application_components": ["src/input.tsx::AnalysisForm"],
            "dependency_traversal": {
                "complete": True,
                "reachable_from_changed_components": ["src/results.tsx::ResultsDisplay"],
                "scenario_component_reachable": False,
            },
            "evidence": [{
                "application_component_id": "src/input.tsx::AnalysisForm",
                "application_source": {"file": "src/input.tsx", "line": 1},
            }],
        },
        "affected_features": [],
    }
    report = selector().select(
        change_report(
            changed_files=[
                {
                    "path": "src/results.tsx",
                    "change_type": "modified",
                    "changed_symbols": [],
                }
            ]
        ),
        inv,
        mapping_report(mappings=[direct, negative]),
    )
    assert report["effective_mode"] == "OPTIMAL"
    assert report["selected_scenarios"] == [scenario("features/login.feature", "direct impact", 1)]
    assert report["excluded_scenarios"] == [scenario("features/login.feature", "independent input", 2)]


def test_stale_negative_impact_evidence_forces_full():
    inv = inventory(names=["direct impact", "independent input"])
    negative = {
        "scenario_id": scenario("features/login.feature", "independent input", 2),
        "scenario_name": "independent input",
        "scenario_file": "features/login.feature",
        "mapping_type": "NOT_IMPACTED_WITH_EVIDENCE",
        "negative_impact_evidence": {
            "application_commit": "stale-app",
            "automation_commit": "automation-1",
            "changed_component": ["src/results.tsx::ResultsDisplay"],
            "relevant_application_components": ["src/input.tsx::AnalysisForm"],
            "dependency_traversal": {
                "complete": True,
                "reachable_from_changed_components": [],
                "scenario_component_reachable": False,
            },
            "evidence": [{
                "application_component_id": "src/input.tsx::AnalysisForm",
            }],
        },
    }
    report = selector().select(
        change_report(
            changed_files=[{"path": "src/results.tsx", "change_type": "modified"}]
        ),
        inv,
        mapping_report(mappings=[direct_mapping("direct impact"), negative]),
    )
    assert report["effective_mode"] == "FULL"
    assert len(report["selected_scenarios"]) == 2
    assert any(
        "revision-matched dependency evidence" in reason
        for reason in report["fallback_reasons"]
    )


def test_reachable_negative_impact_component_forces_full():
    inv = inventory(names=["direct impact", "independent input"])
    negative = {
        "scenario_id": scenario("features/login.feature", "independent input", 2),
        "scenario_name": "independent input",
        "scenario_file": "features/login.feature",
        "mapping_type": "NOT_IMPACTED_WITH_EVIDENCE",
        "negative_impact_evidence": {
            "application_commit": "app-head",
            "automation_commit": "automation-1",
            "changed_component": ["src/results.tsx::ResultsDisplay"],
            "relevant_application_components": ["src/input.tsx::AnalysisForm"],
            "dependency_traversal": {
                "complete": True,
                "reachable_from_changed_components": [
                    "src/input.tsx::AnalysisForm",
                ],
                "scenario_component_reachable": False,
            },
            "evidence": [{
                "application_component_id": "src/input.tsx::AnalysisForm",
            }],
        },
    }
    report = selector().select(
        change_report(
            changed_files=[{"path": "src/results.tsx", "change_type": "modified"}]
        ),
        inv,
        mapping_report(mappings=[direct_mapping("direct impact"), negative]),
    )
    assert report["effective_mode"] == "FULL"
    assert any(
        "revision-matched dependency evidence" in reason
        for reason in report["fallback_reasons"]
    )


@pytest.mark.parametrize("mode", ["OPTIMAL", "EXTENDED"])
def test_inferred_only_falls_back_to_full(mode: str):
    inv = inventory()
    mappings = [{
        "scenario_id": scenario("features/login.feature", "invalid login", 1),
        "scenario_name": "invalid login",
        "scenario_file": "features/login.feature",
        "mapping_type": "INFERRED",
        "reason": "Shared page object",
        "evidence": [{"type": "PAGE_OBJECT"}],
        "affected_features": ["authentication"],
    }]
    report = selector().select(
        change_report(changed_files=[{"path": "src/auth.ts", "change_type": "modified"}]),
        inv,
        mapping_report(mappings=mappings),
        requested_mode=mode,
    )
    assert report["effective_mode"] == "FULL"
    assert report["selected_scenarios"] == [
        scenario("features/login.feature", "invalid login", 1),
        scenario("features/login.feature", "valid login", 2),
    ]


def test_unknown_mapping_falls_back_to_full():
    inv = inventory()
    mapping = direct_mapping()
    mapping["mapping_type"] = "UNKNOWN"
    report = selector().select(
        change_report(changed_files=[{"path": "src/app.ts", "change_type": "modified"}]),
        inv,
        mapping_report(mappings=[mapping]),
    )
    assert report["effective_mode"] == "FULL"
    assert "UNKNOWN mappings" in " ".join(report["fallback_reasons"])


def test_string_blocking_reasons_are_not_split_into_characters():
    inv = inventory()
    report = selector().select(
        change_report(changed_files=[{"path": "src/app.ts", "change_type": "modified"}]),
        inv,
        mapping_report(
            mappings=[direct_mapping()],
            unresolved_dependencies=[],
        )
        | {"optimal_readiness": {
            "optimal_ready": False,
            "blocking_reasons": "No exact scenario mapping",
        }},
    )
    assert report["effective_mode"] == "FULL"
    assert "No exact scenario mapping" in " ".join(report["fallback_reasons"])


def test_missing_baseline_full():
    inv = inventory()
    report = selector().select(
        change_report(base=""),
        inv,
        mapping_report(mappings=[direct_mapping()]),
    )
    assert report["effective_mode"] == "FULL"
    assert "Missing baseline" in " ".join(report["fallback_reasons"])


def test_missing_inventory_fail_closed():
    report = selector().select(
        change_report(changed_files=[{"path": "src/app.ts", "change_type": "modified"}]),
        {
            "schema_version": "1.0",
            "repository_commit": "",
            "framework": "cucumber-junit",
            "test_count": 0,
            "tests": [],
        },
        mapping_report(),
    )
    assert report["effective_mode"] == "FULL"
    assert report["total_scenarios"] == 0
    assert report["selected_scenarios"] == []


def test_stale_inventory_full():
    inv = inventory(commit="automation-old")
    report = selector().select(
        change_report(),
        inv,
        mapping_report(automation_commit="automation-new", mappings=[direct_mapping()]),
    )
    assert report["effective_mode"] == "FULL"
    assert "revisions differ" in " ".join(report["fallback_reasons"])


def test_llm_failure_preserves_fallback():
    inv = inventory()
    semantic = {
        "analysis_status": "fallback_provider_error",
        "provider_errors": ["timeout"],
        "impacted_scenarios": [],
    }
    report = selector().select(
        change_report(changed_files=[{"path": "src/auth.ts", "change_type": "modified"}]),
        inv,
        mapping_report(mappings=[direct_mapping()]),
        semantic_report=semantic,
    )
    assert report["effective_mode"] == "FULL"


def test_invalid_llm_scenario_falls_back():
    inv = inventory()
    semantic = {
        "analysis_status": "completed",
        "impacted_scenarios": [{
            "scenario_id": "invented.feature::fake (line 1)",
            "classification": "LLM_SUPPORTED",
        }],
    }
    report = selector().select(
        change_report(changed_files=[{"path": "src/auth.ts", "change_type": "modified"}]),
        inv,
        mapping_report(mappings=[direct_mapping()]),
        semantic_report=semantic,
    )
    assert report["effective_mode"] == "FULL"


def test_explicit_full_selects_every_scenario():
    inv = inventory(names=["login", "login"])
    report = selector().select(
        change_report(changed_files=[{"path": "src/auth.ts", "change_type": "modified"}]),
        inv,
        mapping_report(mappings=[]),
        requested_mode="FULL",
    )
    assert report["effective_mode"] == "FULL"
    assert len(report["selected_scenarios"]) == 2
    assert len(set(report["selected_scenarios"])) == 2


def test_extended_includes_critical_scenario():
    inv = inventory(
        names=["invalid login", "valid login", "smoke login"],
        tags={"smoke login": ["@critical"]},
    )
    selection = TestSelectionEngine(
        "fixture/app",
        "fixture/automation",
        critical_tags={"critical"},
    )
    report = selection.select(
        change_report(changed_files=[{"path": "src/auth.ts", "change_type": "modified"}]),
        inv,
        mapping_report(mappings=[direct_mapping(name="invalid login")]),
        requested_mode="EXTENDED",
    )
    assert report["effective_mode"] == "EXTENDED"
    assert scenario("features/login.feature", "smoke login", 3) in report["selected_scenarios"]


def test_invalid_critical_identifier_full():
    inv = inventory()
    selection = TestSelectionEngine(
        "fixture/app",
        "fixture/automation",
        mandatory_scenario_ids={"missing.feature::missing (line 1)"},
    )
    report = selection.select(
        change_report(changed_files=[{"path": "src/auth.ts", "change_type": "modified"}]),
        inv,
        mapping_report(mappings=[direct_mapping()]),
        requested_mode="OPTIMAL",
    )
    assert report["effective_mode"] == "FULL"
    assert "absent" in " ".join(report["fallback_reasons"])


def test_dependency_cycle_and_shared_utility_full():
    inv = inventory()
    mapping = mapping_report(
        mappings=[direct_mapping()],
        unresolved_dependencies=[{"type": "SHARED_UTILITY"}],
        dependency_cycles=[[ "src/a.ts", "src/b.ts" ]],
    )
    report = selector().select(
        change_report(changed_files=[{"path": "src/shared.ts", "change_type": "modified"}]),
        inv,
        mapping,
    )
    assert report["effective_mode"] == "FULL"
    assert report["unresolved_impacts"]


def test_zero_impacts_without_verified_no_change_full():
    inv = inventory()
    report = selector().select(
        change_report(base="app-base", head="app-head", changed_files=[]),
        inv,
        mapping_report(mappings=[]),
        requested_mode="OPTIMAL",
    )
    # Empty change metadata is not trusted as no-impact unless baseline/head are identical.
    assert report["effective_mode"] == "FULL"


def test_verified_no_change_optimal():
    inv = inventory()
    report = selector().select(
        change_report(base="app-head", head="app-head"),
        inv,
        mapping_report(app_commit="app-head", mappings=[]),
        requested_mode="OPTIMAL",
    )
    assert report["effective_mode"] == "OPTIMAL"
    assert report["selected_scenarios"] == []


def test_missing_mapping_evidence_full():
    inv = inventory()
    report = selector().select(
        change_report(changed_files=[{"path": "src/auth.ts", "change_type": "modified"}]),
        inv,
        mapping_report(mappings=[direct_mapping(evidence=False)]),
    )
    assert report["effective_mode"] == "FULL"
    assert "mapping evidence" in " ".join(report["fallback_reasons"])


def test_shared_configuration_full():
    inv = inventory()
    report = selector().select(
        change_report(changed_files=[{
            "path": "config/app.json",
            "change_type": "modified",
            "is_configuration": True,
        }]),
        inv,
        mapping_report(mappings=[direct_mapping()]),
    )
    assert report["effective_mode"] == "FULL"


def test_sqlite_selection_persistence(tmp_path: Path):
    inv = inventory()
    manifest = selector().select(
        change_report(changed_files=[{"path": "src/auth.ts", "change_type": "modified"}]),
        inv,
        mapping_report(mappings=[]),
    )
    database = tmp_path / "selection.sqlite3"
    store = SQLiteTestKnowledgeBase(database)
    store.persist_selection(manifest)

    connection = sqlite3.connect(database)
    count = connection.execute("SELECT COUNT(*) FROM test_selections").fetchone()[0]
    assert count == 1


def test_multiple_direct_impacts():
    inv = inventory(names=["invalid login", "valid login"])
    mappings = [direct_mapping("invalid login"), direct_mapping("valid login")]
    report = selector().select(
        change_report(changed_files=[{"path": "src/auth.ts", "change_type": "modified"}]),
        inv,
        mapping_report(mappings=mappings),
    )
    assert report["effective_mode"] == "OPTIMAL"
    assert len(report["selected_scenarios"]) == 2


def test_new_application_functionality_full():
    inv = inventory()
    report = selector().select(
        change_report(changed_files=[{"path": "src/auth.ts", "change_type": "added"}]),
        inv,
        mapping_report(mappings=[direct_mapping()]),
    )
    assert report["effective_mode"] == "FULL"
    assert "New application functionality" in " ".join(report["fallback_reasons"])


def test_unknown_analysis_status_full():
    inv = inventory()
    changed = {
        "path": "src/auth.ts",
        "change_type": "modified",
        "analysis_status": "unsupported",
        "is_binary": False,
    }
    report = selector().select(
        change_report(changed_files=[changed]),
        inv,
        mapping_report(mappings=[direct_mapping()]),
    )
    assert report["effective_mode"] == "FULL"
    assert "Unknown or unsupported" in " ".join(report["fallback_reasons"])


def test_application_revision_mismatch_full():
    inv = inventory(commit="automation-1")
    report = selector().select(
        change_report(base="app-base", head="app-head"),
        inv,
        mapping_report(app_commit="app-old", automation_commit="automation-1",
                       mappings=[direct_mapping()]),
    )
    assert report["effective_mode"] == "FULL"
    assert "Application inventory" in " ".join(report["fallback_reasons"])


def git(repo: Path, *args: str) -> str:
    return subprocess.run(
        [GIT, *args],
        cwd=repo,
        capture_output=True,
        text=True,
        check=True,
        shell=False,
    ).stdout.strip()


def test_select_tests_cli(tmp_path: Path):
    app = tmp_path / "app"
    app.mkdir()
    git(app, "init")
    git(app, "config", "user.name", "OTE Test")
    git(app, "config", "user.email", "ote@example.invalid")
    (app / "app.ts").write_text("export function app() { return true; }\n", encoding="utf-8")
    git(app, "add", "-A")
    git(app, "commit", "-m", "base")
    base = git(app, "rev-parse", "HEAD")
    (app / "app.ts").write_text("export function app() { return false; }\n", encoding="utf-8")
    git(app, "add", "-A")
    git(app, "commit", "-m", "head")
    head = git(app, "rev-parse", "HEAD")

    automation = tmp_path / "automation"
    automation.mkdir()
    git(automation, "init")
    git(automation, "config", "user.name", "OTE Test")
    git(automation, "config", "user.email", "ote@example.invalid")
    feature = automation / "login.feature"
    feature.write_text(
        "Feature: Authentication\n"
        "  Scenario: valid login\n"
        "    Given login is ready\n",
        encoding="utf-8",
    )
    git(automation, "add", "-A")
    git(automation, "commit", "-m", "automation")

    output = tmp_path / "manifest.json"
    database = tmp_path / "selection.sqlite3"
    exit_code = main([
        "select-tests",
        "--app-repo",
        str(app),
        "--automation-repo",
        str(automation),
        "--base",
        base,
        "--head",
        head,
        "--mode",
        "OPTIMAL",
        "--no-llm",
        "--dry-run",
        "--output",
        str(output),
        "--database",
        str(database),
    ])
    assert exit_code == 0
