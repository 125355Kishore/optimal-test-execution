from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

from ote.application_features.discovery import ApplicationFeatureDiscovery
from ote.change_analysis.git_analyzer import GitChangeAnalyzer
from ote.mapping.impact import ImpactMappingEngine
from ote.selection.engine import TestSelectionEngine
from ote.test_discovery.discovery import TestDiscoveryEngine
from ote.validation.accuracy import build_manifest_comparison


SCENARIO_COMPONENTS = {
    "Analyze coverage": (
        "packages/backend/src/analyser/coverage-analyser.ts",
        "analyzeCoverage",
    ),
    "Render application status": (
        "packages/frontend/src/components/StatusBanner.tsx",
        "StatusBanner",
    ),
    "Handle map API": (
        "packages/backend/src/routes/map.ts",
        "mapCoverage",
    ),
    "Manage account": (
        "packages/backend/src/services/account-service.ts",
        "AccountService",
    ),
    "Map test code": (
        "packages/backend/src/analyser/test-code-mapper.ts",
        "TestCodeMapper",
    ),
    "Export analysis": (
        "packages/backend/src/analyser/result-exporter.ts",
        "exportAnalysisResult",
    ),
    "Build coverage report": (
        "packages/backend/src/analyser/report-builder.ts",
        "buildCoverageReport",
    ),
    "Handle health API": (
        "packages/backend/src/routes/health.ts",
        "healthCheck",
    ),
}

BASE_APPLICATION_FILES = {
    "packages/backend/src/analyser/coverage-analyser.ts": (
        "export function analyzeCoverage() { return 'baseline'; }\n"
    ),
    "packages/frontend/src/components/StatusBanner.tsx": (
        "export function StatusBanner() { return <div id=\"status-banner\">Ready</div>; }\n"
    ),
    "packages/backend/src/routes/map.ts": (
        "import { normalizeRoute } from '../utils/route-utils';\n"
        "export function mapCoverage() { return normalizeRoute('/api/map'); }\n"
    ),
    "packages/backend/src/services/account-service.ts": (
        "import { normalizeRoute } from '../utils/route-utils';\n"
        "export class AccountService { route() { return normalizeRoute('/api/account'); } }\n"
    ),
    "packages/backend/src/analyser/test-code-mapper.ts": (
        "export class TestCodeMapper { map() { return 'baseline'; } }\n"
    ),
    "packages/backend/src/analyser/result-exporter.ts": (
        "export function exportAnalysisResult() { return 'baseline'; }\n"
    ),
    "packages/backend/src/analyser/report-builder.ts": (
        "export function buildCoverageReport() { return 'baseline'; }\n"
    ),
    "packages/backend/src/routes/health.ts": (
        "export function healthCheck() { return 'ok'; }\n"
    ),
    "packages/backend/src/utils/route-utils.ts": (
        "export function normalizeRoute(value: string) { return value.trim(); }\n"
    ),
    "packages/backend/src/storage/migrate.sql": "SELECT 'baseline';\n",
    "package.json": '{"name":"synthetic-ote-fixture","version":"1.0.0"}\n',
}

CONTROLLED_CASES = (
    "single_function_change",
    "single_ui_component_change",
    "single_api_behavior_change",
    "shared_utility_modification",
    "configuration_change",
    "new_application_functionality",
    "multiple_independent_module_changes",
    "unsupported_source_change",
)


def _git_executable() -> str:
    executable = shutil.which("git")
    if executable:
        return executable
    local_app_data = os.environ.get("LOCALAPPDATA")
    candidates = []
    if local_app_data:
        candidates.append(Path(local_app_data) / "Programs/Git/cmd/git.exe")
    candidates.append(
        Path(os.environ.get("ProgramFiles", "C:/Program Files"))
        / "Git/cmd/git.exe"
    )
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)
    raise OSError("Git is required for controlled OTE validation.")


def _git(git: str, repository: Path, *arguments: str) -> str:
    result = subprocess.run(
        [git, *arguments],
        cwd=repository,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=True,
        shell=False,
    )
    return result.stdout.strip()


def _create_git_repository(git: str, repository: Path) -> None:
    repository.mkdir(parents=True)
    _git(git, repository, "init", "-q")
    _git(git, repository, "config", "user.name", "OTE synthetic validation")
    _git(git, repository, "config", "user.email", "ote-validation@example.invalid")


def _commit(git: str, repository: Path, message: str) -> str:
    _git(git, repository, "add", "-A")
    _git(git, repository, "commit", "-q", "-m", message)
    return _git(git, repository, "rev-parse", "HEAD")


def _write_files(root: Path, files: dict[str, str]) -> None:
    for relative, content in files.items():
        target = root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")


def _modify_case(case: str, application: Path) -> None:
    if case == "single_function_change":
        path = application / SCENARIO_COMPONENTS["Analyze coverage"][0]
        path.write_text(
            "export function analyzeCoverage() { return 'changed'; }\n",
            encoding="utf-8",
        )
    elif case == "single_ui_component_change":
        path = application / SCENARIO_COMPONENTS["Render application status"][0]
        path.write_text(
            "export function StatusBanner() { return <div id=\"status-banner\">Updated</div>; }\n",
            encoding="utf-8",
        )
    elif case == "single_api_behavior_change":
        path = application / SCENARIO_COMPONENTS["Handle map API"][0]
        path.write_text(
            "import { normalizeRoute } from '../utils/route-utils';\n"
            "export function mapCoverage() { return normalizeRoute('/api/map/v2'); }\n",
            encoding="utf-8",
        )
    elif case == "shared_utility_modification":
        path = application / "packages/backend/src/utils/route-utils.ts"
        path.write_text(
            "export function normalizeRoute(value: string) { return value.toLowerCase(); }\n",
            encoding="utf-8",
        )
    elif case == "configuration_change":
        (application / "package.json").write_text(
            '{"name":"synthetic-ote-fixture","version":"1.0.1"}\n',
            encoding="utf-8",
        )
    elif case == "new_application_functionality":
        _write_files(
            application,
            {
                "packages/backend/src/analyser/new-suggestion-service.ts": (
                    "export function suggestScenarios() { return []; }\n"
                )
            },
        )
    elif case == "multiple_independent_module_changes":
        _write_files(
            application,
            {
                SCENARIO_COMPONENTS["Analyze coverage"][0]: (
                    "export function analyzeCoverage() { return 'changed'; }\n"
                ),
                SCENARIO_COMPONENTS["Render application status"][0]: (
                    "export function StatusBanner() { return <div id=\"status-banner\">Updated</div>; }\n"
                ),
            },
        )
    elif case == "unsupported_source_change":
        path = application / "packages/backend/src/storage/migrate.sql"
        path.write_text("SELECT 1;\n", encoding="utf-8")
    else:
        raise ValueError(f"Unknown controlled validation case: {case}")


def _scenario_feature() -> str:
    lines = ["Feature: Synthetic OTE controlled validation"]
    for name in SCENARIO_COMPONENTS:
        lines.extend(
            [
                f"  Scenario: {name}",
                "    Given a synthetic controlled repository",
            ]
        )
    return "\n".join(lines) + "\n"


def _normalized_dependency_edges(
    discovery: dict,
) -> list[dict]:
    component_by_file: dict[str, list[str]] = {}
    for component in discovery["components"]:
        component_by_file.setdefault(component["file"], []).append(
            component["component_id"]
        )
    edges = []
    for edge in discovery["dependency_edges"]:
        target = edge["to"]
        matches = component_by_file.get(target, [])
        edges.append(
            {**edge, "to": matches[0] if len(matches) == 1 else target}
        )
    return edges


def _expected_impacted_ids(
    changed_components: list[str],
    dependency_edges: list[dict],
    component_by_file: dict[str, list[str]],
    mappings: list[dict],
) -> list[str]:
    changed = set(changed_components)
    starts = set(changed)
    for changed_component in changed:
        path = changed_component.split("::", 1)[0]
        starts.update(component_by_file.get(path, []))
    adjacency: dict[str, set[str]] = {}
    for edge in dependency_edges:
        adjacency.setdefault(edge["to"], set()).add(edge["from"])
    affected = set(starts)
    pending = list(starts)
    while pending:
        for consumer in adjacency.get(pending.pop(), set()):
            if consumer not in affected:
                affected.add(consumer)
                pending.append(consumer)
    return sorted(
        mapping["scenario_id"]
        for mapping in mappings
        if set(mapping["component_ids"]).intersection(affected)
    )


def _run_case(case: str, git: str, root: Path) -> dict:
    application = root / "application"
    automation = root / "automation"
    _create_git_repository(git, application)
    _write_files(application, BASE_APPLICATION_FILES)
    baseline = _commit(git, application, "synthetic baseline")
    _modify_case(case, application)
    target = _commit(git, application, f"synthetic {case}")

    _create_git_repository(git, automation)
    feature = automation / "src/test/resources/features/controlled.feature"
    feature.parent.mkdir(parents=True, exist_ok=True)
    feature.write_text(_scenario_feature(), encoding="utf-8")
    automation_commit = _commit(git, automation, "synthetic scenarios")
    inventory = TestDiscoveryEngine(automation, git_executable=git).discover()

    change_report = GitChangeAnalyzer(application, git_executable=git).analyze(
        baseline,
        target,
    )
    application_discovery = ApplicationFeatureDiscovery(
        application,
        git_executable=git,
    ).discover()
    components_by_file: dict[str, list[str]] = {}
    component_ids = {
        (component["file"], component["name"]): component["component_id"]
        for component in application_discovery["components"]
    }
    for component in application_discovery["components"]:
        components_by_file.setdefault(component["file"], []).append(
            component["component_id"]
        )
    dependency_edges = _normalized_dependency_edges(application_discovery)
    scenario_id_by_name = {
        test["test_name"]: TestSelectionEngine.scenario_id(test)
        for test in inventory["tests"]
    }
    mappings = []
    for name, file_and_name in SCENARIO_COMPONENTS.items():
        if file_and_name not in component_ids:
            continue
        scenario_id = scenario_id_by_name[name]
        evidence_reference = hashlib.sha256(
            f"{target}|{automation_commit}|{scenario_id}|{component_ids[file_and_name]}".encode(
                "utf-8"
            )
        ).hexdigest()
        evidence = {
            "type": "SYNTHETIC_VERIFIED_COMPONENT_RELATIONSHIP",
            "evidence_type": "SYNTHETIC_VERIFIED_COMPONENT_RELATIONSHIP",
            "source": f"{file_and_name[0]}::{file_and_name[1]}",
            "evidence_reference": evidence_reference,
            "verification_status": "SYNTHETIC_VERIFIED",
            "verification_explanation": (
                "Synthetic fixture association; not production mapping evidence."
            ),
        }
        mappings.append({
            "scenario_id": scenario_id,
            "scenario_name": name,
            "component_ids": [component_ids[file_and_name]],
            "mapping_type": "DIRECT",
            "evidence": [evidence],
            "reason": "Synthetic fixture mapping to a discovered application component.",
        })
    changed_components = []
    for changed_file in change_report["changed_files"]:
        symbols = changed_file.get("changed_symbols", [])
        if symbols:
            changed_components.extend(
                f"{changed_file['path']}::{symbol['name']}"
                for symbol in symbols
            )
        else:
            changed_components.append(changed_file["path"])
    normalized_edges_for_engine = [
        {"from": edge["from"], "to": edge["to"]}
        for edge in dependency_edges
    ]
    propagated_components = ImpactMappingEngine(
        application, automation
    )._dependency_impacts(
        changed_components,
        normalized_edges_for_engine,
        application_discovery["components"],
    )
    all_changed_components = sorted(set(changed_components + propagated_components))
    features = {
        component["component_id"]: component.get("feature")
        for component in application_discovery["components"]
    }
    affected_features = sorted(
        {
            features[component]
            for component in all_changed_components
            if component in features and features[component]
        }
    )
    expected_impacted = _expected_impacted_ids(
        all_changed_components,
        normalized_edges_for_engine,
        components_by_file,
        mappings,
    )
    incoming: dict[str, set[str]] = {}
    for edge in normalized_edges_for_engine:
        incoming.setdefault(edge["to"], set()).add(edge["from"])
    shared = [
        {"component_id": component_id, "consumers": sorted(consumers)}
        for component_id, consumers in sorted(incoming.items())
        if len(consumers) > 1
    ]
    shared_changes = [
        dependency
        for dependency in shared
        if dependency["component_id"] in set(all_changed_components)
        or dependency["component_id"].split("::", 1)[0]
        in {item.split("::", 1)[0] for item in all_changed_components}
    ]
    impact_report = {
        "analysis_status": "completed",
        "changed_components": all_changed_components,
        "affected_features": affected_features,
        "impacted_scenarios": [
            {"scenario_id": scenario_id}
            for scenario_id in expected_impacted
        ],
    }
    mapping_report = {
        "application_commit": target,
        "automation_commit": automation_commit,
        "require_complete_mappings": True,
        "scenario_mappings": mappings,
        "impacted_scenario_ids": expected_impacted,
        "impact_analysis_status": "completed",
        "shared_dependency_changes": shared_changes,
        "unresolved_dependencies": [],
        "dependency_cycles": [],
        "optimal_readiness": {
            "optimal_ready": True,
            "blocking_reasons": [],
        },
    }
    mapping_review = {
        "proposed_mappings": mappings,
        "optimal_readiness": {
            "optimal_ready": True,
            "blocking_reasons": [],
        },
    }
    manifest = TestSelectionEngine(application, automation).select(
        change_report,
        inventory,
        mapping_report,
        requested_mode="OPTIMAL",
    )
    comparison = build_manifest_comparison(
        evidence_scope="synthetic",
        change_report=change_report,
        impact_report=impact_report,
        manifest=manifest,
        mapping_review=mapping_review,
    )
    return {
        "case": case,
        "synthetic_fixture": True,
        "application_baseline": baseline,
        "application_commit": target,
        "automation_commit": automation_commit,
        "changed_files": [item["path"] for item in change_report["changed_files"]],
        "changed_components": all_changed_components,
        "affected_features": affected_features,
        "expected_impacted_scenario_ids": expected_impacted,
        "manifest": manifest,
        "comparison": comparison,
    }


def run_controlled_validation() -> dict:
    git = _git_executable()
    results = []
    with tempfile.TemporaryDirectory(prefix="ote-phase9-controlled-") as directory:
        root = Path(directory)
        for case in CONTROLLED_CASES:
            results.append(_run_case(case, git, root / case))
    return {
        "schema_version": "1.0",
        "validation_mode": "controlled",
        "evidence_scope": "synthetic",
        "dry_run": True,
        "automation_executed": False,
        "llm_calls": 0,
        "cases": results,
        "summary": {
            "case_count": len(results),
            "optimal_subset_cases": sum(
                item["manifest"]["effective_mode"] == "OPTIMAL"
                and len(item["manifest"]["selected_scenarios"])
                < item["manifest"]["total_scenarios"]
                for item in results
            ),
            "full_fallback_cases": [
                item["case"]
                for item in results
                if item["manifest"]["effective_mode"] == "FULL"
            ],
            "selection_reduction_percent_by_case": {
                item["case"]: item["comparison"]["accuracy_metrics"][
                    "selection_reduction_percent"
                ]
                for item in results
            },
        },
        "limitations": [
            "All repositories, changes, scenarios, and mapping evidence in this report are synthetic.",
            "Results validate implementation behavior, not production selection accuracy.",
        ],
    }
