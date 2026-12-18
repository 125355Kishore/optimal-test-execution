from __future__ import annotations

import json
import sqlite3
import shutil
import subprocess
from pathlib import Path

import pytest

from ote.errors import OTEError
from ote.application_features.discovery import ApplicationFeatureDiscovery
from ote.cli import main
from ote.execution.scenario_resolver import CucumberScenarioResolver
from ote.knowledge_base.sqlite_store import SQLiteTestKnowledgeBase
from ote.mapping.verification import VerifiedMappingEngine
from ote.selection.engine import TestSelectionEngine as SelectionEngine
from tests.git_helper import git_executable


GIT = git_executable()


def git(repository: Path, *args: str) -> str:
    return subprocess.run(
        [GIT, *args],
        cwd=repository,
        capture_output=True,
        text=True,
        check=True,
        shell=False,
    ).stdout.strip()


@pytest.fixture
def repositories(tmp_path: Path) -> tuple[Path, Path, str, str]:
    application = tmp_path / "application"
    application.mkdir()
    git(application, "init")
    git(application, "config", "user.name", "OTE Tests")
    git(application, "config", "user.email", "ote@example.invalid")
    app_source = application / "src" / "Login.tsx"
    app_source.parent.mkdir()
    app_source.write_text(
        "export function LoginForm() {\n"
        "  return <input id=\"email\" type=\"email\" />;\n"
        "}\n",
        encoding="utf-8",
    )
    git(application, "add", "-A")
    git(application, "commit", "-m", "add login component")
    git(application, "remote", "add", "origin", "https://example.invalid/app.git")
    app_commit = git(application, "rev-parse", "HEAD")

    automation = tmp_path / "automation"
    project = automation / "PIMS"
    resources = project / "src" / "test" / "resources"
    feature = resources / "features" / "login.feature"
    feature.parent.mkdir(parents=True)
    feature.write_text(
        "Feature: Login\n"
        "  Scenario: Select email field\n"
        "    When the email field is selected\n",
        encoding="utf-8",
    )
    (project / "pom.xml").write_text("<project />\n", encoding="utf-8")
    (resources / "Config.properties").write_text(
        "CoverageAppUrl=http://localhost:3000/\n", encoding="utf-8"
    )
    runner = project / "src" / "test" / "java" / "testRunners"
    runner.mkdir(parents=True)
    (runner / "TestRunner.java").write_text(
        "class TestRunner {}\n", encoding="utf-8"
    )
    steps = project / "src" / "test" / "java" / "stepDefinitions"
    steps.mkdir(parents=True)
    (steps / "LoginSteps.java").write_text(
        "package stepDefinitions;\n"
        "import io.cucumber.java.en.When;\n"
        "import pageObject.LoginPage;\n"
        "public class LoginSteps {\n"
        "  private LoginPage page() { return new LoginPage(); }\n"
        "  @When(\"the email field is selected\")\n"
        "  public void selectEmailField() { page().enterEmail(); }\n"
        "}\n",
        encoding="utf-8",
    )
    page_objects = project / "src" / "test" / "java" / "pageObject"
    page_objects.mkdir(parents=True)
    (page_objects / "LoginPage.java").write_text(
        "package pageObject;\n"
        "import org.openqa.selenium.By;\n"
        "public class LoginPage {\n"
        "  private final By email = By.id(\"email\");\n"
        "  public void enterEmail() { driver.findElement(email).click(); }\n"
        "  private Object driver;\n"
        "}\n",
        encoding="utf-8",
    )
    automation.mkdir(exist_ok=True)
    git(automation, "init")
    git(automation, "config", "user.name", "OTE Tests")
    git(automation, "config", "user.email", "ote@example.invalid")
    git(automation, "add", "-A")
    git(automation, "commit", "-m", "automation fixture")
    git(automation, "remote", "add", "origin", "https://example.invalid/auto.git")
    auto_commit = git(automation, "rev-parse", "HEAD")
    return application, automation, app_commit, auto_commit


def candidate_report(
    application: Path,
    automation: Path,
    app_commit: str,
    auto_commit: str,
) -> dict:
    return {
        "application_commit": app_commit,
        "automation_commit": auto_commit,
        "dependency_cycles": [],
        "scenario_mappings": [
            {
                "scenario_id": (
                    "PIMS/src/test/resources/features/login.feature::"
                    "Select email field (line 2)"
                ),
                "scenario_name": "Select email field",
                "scenario_file": "PIMS/src/test/resources/features/login.feature",
                "mapping_type": "INFERRED",
                "evidence": [
                    {
                        "type": "PAGE_METHOD",
                        "source": "PIMS/src/test/java/pageObject/LoginPage.java:5",
                        "target": "src/Login.tsx::LoginForm",
                        "detail": "Candidate relationship for manual review.",
                    }
                ],
            }
        ],
    }


def test_scenario_reference_reconciles_line_and_retains_stable_identity(repositories):
    _, automation, _, auto_commit = repositories
    resolver = CucumberScenarioResolver(automation, auto_commit)
    scenario = resolver.resolve(
        "PIMS/src/test/resources/features/login.feature::"
        "Select email field (line 1)"
    )
    assert scenario.scenario_line == 2
    assert scenario.resolution == "unique_feature_name_reconciled"
    assert len(scenario.stable_id) == 64


def test_scenario_identity_mismatch_and_duplicate_name_are_rejected(repositories):
    _, automation, _, _ = repositories
    feature = (
        automation
        / "PIMS"
        / "src"
        / "test"
        / "resources"
        / "features"
        / "login.feature"
    )
    feature.write_text(
        feature.read_text(encoding="utf-8")
        + "\n  Scenario: Other scenario\n"
        + "    When the email field is selected\n"
        + "\n  Scenario: Select email field\n"
        + "    When the email field is selected\n",
        encoding="utf-8",
    )
    git(automation, "add", "-A")
    git(automation, "commit", "-m", "duplicate scenario name")
    auto_commit = git(automation, "rev-parse", "HEAD")
    resolver = CucumberScenarioResolver(automation, auto_commit)
    with pytest.raises(OTEError, match="identity mismatch"):
        resolver.resolve(
            "PIMS/src/test/resources/features/login.feature::"
            "Select email field (line 5)"
        )
    with pytest.raises(OTEError, match="ambiguous"):
        resolver.resolve(
            {
                "feature_file": "PIMS/src/test/resources/features/login.feature",
                "scenario_name": "Select email field",
            }
        )


def test_scenario_outline_rows_have_distinct_stable_identity(repositories):
    _, automation, _, _ = repositories
    feature = (
        automation
        / "PIMS"
        / "src"
        / "test"
        / "resources"
        / "features"
        / "login.feature"
    )
    feature.write_text(
        "Feature: Login\n"
        "  Scenario Outline: Select <value> field\n"
        "    When the email field is selected\n"
        "    Examples:\n"
        "      | value |\n"
        "      | email |\n"
        "      | phone |\n",
        encoding="utf-8",
    )
    git(automation, "add", "-A")
    git(automation, "commit", "-m", "add outline rows")
    auto_commit = git(automation, "rev-parse", "HEAD")
    resolved = CucumberScenarioResolver(automation, auto_commit).scenarios
    assert [item.scenario_name for item in resolved] == [
        "Select <value> field [email]",
        "Select <value> field [phone]",
    ]
    assert [item.example_index for item in resolved] == [0, 1]
    assert [item.example_line for item in resolved] == [6, 7]
    assert resolved[0].stable_id != resolved[1].stable_id


def test_exact_locator_evidence_is_revision_pinned(repositories):
    application, automation, app_commit, auto_commit = repositories
    report = VerifiedMappingEngine(application, automation).build_review_report(
        candidate_report(application, automation, app_commit, auto_commit)
    )
    mapping = report["proposed_mappings"][0]
    assert mapping["classification"] == "DIRECT_VERIFIED"
    assert mapping["evidence"]
    evidence = mapping["evidence"][0]
    assert evidence["evidence_type"] == "DOM_ID_LOCATOR"
    assert evidence["application_source"]["identifier"] == "email"
    assert evidence["application_commit"] == app_commit
    assert evidence["automation_commit"] == auto_commit


def test_review_mappings_cli_writes_and_persists_report(
    repositories, tmp_path: Path
):
    application, automation, _, _ = repositories
    output = tmp_path / "mapping-review.json"
    database = tmp_path / "mapping-review.sqlite3"
    status = main(
        [
            "review-mappings",
            "--app-repo",
            str(application),
            "--automation-repo",
            str(automation),
            "--output",
            str(output),
            "--database",
            str(database),
        ]
    )
    report = json.loads(output.read_text(encoding="utf-8"))
    assert status == 0
    assert report["scenario_count"] == 1
    assert report["proposed_mappings"][0]["classification"] == "DIRECT_VERIFIED"
    with sqlite3.connect(database) as connection:
        assert connection.execute(
            "SELECT COUNT(*) FROM mapping_review_reports"
        ).fetchone()[0] == 1


def test_unrecognized_locator_stays_inferred_and_manual_approval_is_audited(
    repositories, monkeypatch, tmp_path: Path
):
    application, automation, app_commit, auto_commit = repositories
    page_file = (
        automation
        / "PIMS"
        / "src"
        / "test"
        / "java"
        / "pageObject"
        / "LoginPage.java"
    )
    page_file.write_text(
        page_file.read_text(encoding="utf-8").replace(
            'By.id("email")', 'By.xpath("//input[@type=\'email\']")'
        ),
        encoding="utf-8",
    )
    git(automation, "add", "-A")
    git(automation, "commit", "-m", "use unverified locator")
    auto_commit = git(automation, "rev-parse", "HEAD")
    monkeypatch.setenv("OTE_MAPPING_REVIEWERS", "reviewer@example.invalid")
    candidates = candidate_report(application, automation, app_commit, auto_commit)
    report = VerifiedMappingEngine(application, automation).build_review_report(candidates)
    mapping = report["proposed_mappings"][0]
    assert mapping["classification"] == "INFERRED"
    assert mapping["evidence"][0]["verification_status"] == "UNVERIFIED"
    with pytest.raises(OTEError, match="authorized"):
        VerifiedMappingEngine(application, automation).approve_mapping(
            report,
            mapping["stable_scenario_id"],
            mapping["component_id"],
            "unknown@example.invalid",
            mapping["evidence_references"],
        )

    approval = VerifiedMappingEngine(application, automation).approve_mapping(
        report,
        mapping["stable_scenario_id"],
        mapping["component_id"],
        "reviewer@example.invalid",
        mapping["evidence_references"],
    )
    assert mapping["classification"] == "DIRECT_VERIFIED"
    assert mapping["verification_method"] == "MANUAL_APPROVAL"
    assert approval["application_commit"] == app_commit
    assert approval["automation_commit"] == auto_commit

    database = tmp_path / "review.sqlite3"
    store = SQLiteTestKnowledgeBase(database)
    store.persist_mapping_approval(report, approval)
    with sqlite3.connect(database) as connection:
        assert connection.execute("SELECT COUNT(*) FROM mapping_approvals").fetchone()[0] == 1
        saved = json.loads(
            connection.execute(
                "SELECT report_json FROM mapping_review_reports"
            ).fetchone()[0]
        )
    assert saved["approvals"][0]["reviewer"] == "reviewer@example.invalid"


def test_dynamic_dependency_blocks_optimal_readiness_and_manual_review(
    repositories, monkeypatch,
):
    application, automation, app_commit, auto_commit = repositories
    source = application / "src" / "Login.tsx"
    source.write_text(
        "const name = './' + runtimeModule;\n"
        "const dynamic = import(name);\n"
        "export function LoginForm() { return <input id=\"email\" />; }\n",
        encoding="utf-8",
    )
    git(application, "add", "-A")
    git(application, "commit", "-m", "add dynamic dependency")
    app_commit = git(application, "rev-parse", "HEAD")
    report = VerifiedMappingEngine(application, automation).build_review_report(
        candidate_report(application, automation, app_commit, auto_commit)
    )
    assert report["dependency_analysis"]["dynamic_dependencies"]
    assert report["optimal_readiness"]["optimal_ready"] is False
    assert any(
        "dynamic dependencies" in reason
        for reason in report["optimal_readiness"]["blocking_reasons"]
    )
    monkeypatch.setenv("OTE_MAPPING_REVIEWERS", "reviewer@example.invalid")
    mapping = report["proposed_mappings"][0]
    with pytest.raises(OTEError, match="blocked"):
        VerifiedMappingEngine(application, automation).approve_mapping(
            report,
            mapping["stable_scenario_id"],
            mapping["component_id"],
            "reviewer@example.invalid",
            mapping["evidence_references"],
        )


def test_frontend_api_call_matches_mounted_backend_route(repositories):
    application, automation, _, _ = repositories
    frontend = application / "packages" / "frontend" / "src"
    backend = application / "packages" / "backend" / "src"
    routes = backend / "routes"
    frontend.mkdir(parents=True)
    routes.mkdir(parents=True)
    (frontend / "App.tsx").write_text(
        "export function App() {\n"
        "  return fetch('/api/login/session', { method: 'POST' });\n"
        "}\n",
        encoding="utf-8",
    )
    (backend / "index.ts").write_text(
        "import { loginRoutes } from './routes/login';\n"
        "app.use('/api/login', loginRoutes);\n",
        encoding="utf-8",
    )
    (routes / "login.ts").write_text(
        "const router = Router();\n"
        "router.post('/session', async (req, res) => {});\n"
        "export { router as loginRoutes };\n",
        encoding="utf-8",
    )
    git(application, "add", "-A")
    git(application, "commit", "-m", "add login API route")
    discovery = ApplicationFeatureDiscovery(application).discover()
    components_by_file = {}
    for component in discovery["components"]:
        components_by_file.setdefault(component["file"], []).append(component)
    result = VerifiedMappingEngine(application, automation)._cross_module_api_dependencies(
        discovery, components_by_file
    )
    assert len(result["verified_relationships"]) == 1
    relationship = result["verified_relationships"][0]
    assert relationship["endpoint"] == "/api/login/session"
    assert relationship["method"] == "POST"
    assert relationship["route_component_id"].endswith("@POST /api/login/session")
    assert not result["unresolved_relationships"]


def test_shared_component_dependency_is_reported(repositories):
    application, automation, _, _ = repositories
    (application / "src" / "Shared.tsx").write_text(
        "export function Shared() { return <span>Shared</span>; }\n",
        encoding="utf-8",
    )
    (application / "src" / "One.tsx").write_text(
        "import { Shared } from './Shared';\n"
        "export function One() { return <Shared />; }\n",
        encoding="utf-8",
    )
    (application / "src" / "Two.tsx").write_text(
        "import { Shared } from './Shared';\n"
        "export function Two() { return <Shared />; }\n",
        encoding="utf-8",
    )
    git(application, "add", "-A")
    git(application, "commit", "-m", "add shared component consumers")
    discovery = ApplicationFeatureDiscovery(application).discover()
    report = VerifiedMappingEngine(application, automation)._dependency_analysis(
        discovery, [], []
    )
    shared = [
        item
        for item in report["shared_dependencies"]
        if item["component_id"].endswith("Shared.tsx::Shared")
    ]
    assert shared
    assert len(shared[0]["consumers"]) == 2


def test_nested_declarations_do_not_inflate_component_consumers(repositories):
    application, automation, _, _ = repositories
    (application / "src" / "ResultsDisplay.tsx").write_text(
        "export function ResultsDisplay() { return <section />; }\n",
        encoding="utf-8",
    )
    (application / "src" / "AnalysisForm.tsx").write_text(
        "export function AnalysisForm() { return <form />; }\n",
        encoding="utf-8",
    )
    (application / "src" / "App.tsx").write_text(
        "import { AnalysisForm } from './AnalysisForm';\n"
        "import { ResultsDisplay } from './ResultsDisplay';\n"
        "export function App() {\n"
        "  const handleAnalyse = () => {};\n"
        "  const response = {};\n"
        "  return <><AnalysisForm onAnalyse={handleAnalyse} />"
        "<ResultsDisplay result={response} /></>;\n"
        "}\n",
        encoding="utf-8",
    )
    git(application, "add", "-A")
    git(application, "commit", "-m", "add app component consumers")

    discovery = ApplicationFeatureDiscovery(application).discover()
    report = VerifiedMappingEngine(application, automation)._dependency_analysis(
        discovery, [], []
    )
    results_display_edges = [
        edge
        for edge in discovery["dependency_edges"]
        if edge["to"].endswith("ResultsDisplay.tsx::ResultsDisplay")
    ]
    assert [edge["from"] for edge in results_display_edges] == ["src/App.tsx::App"]
    assert not any(
        item["component_id"].endswith("ResultsDisplay.tsx::ResultsDisplay")
        for item in report["shared_dependencies"]
    )
    assert not any(
        edge["from"].endswith("App.tsx::handleAnalyse")
        or edge["from"].endswith("App.tsx::response")
        for edge in discovery["dependency_edges"]
    )


def test_unresolved_local_import_blocks_dependency_completeness(repositories):
    application, automation, _, _ = repositories
    source = application / "src" / "Login.tsx"
    source.write_text(
        "import Missing from './not-present';\n"
        "export function LoginForm() { return <input id=\"email\" />; }\n",
        encoding="utf-8",
    )
    git(application, "add", "-A")
    git(application, "commit", "-m", "add unresolved dependency")
    engine = VerifiedMappingEngine(application, automation)
    unresolved = engine._unresolved_local_imports()
    assert unresolved
    assert unresolved[0]["import"] == "./not-present"
    report = engine._dependency_analysis(
        ApplicationFeatureDiscovery(application).discover(), unresolved, []
    )
    assert report["complete"] is False


def test_stale_application_checkout_is_rejected(repositories):
    application, automation, app_commit, auto_commit = repositories
    (application / "uncommitted.txt").write_text("dirty", encoding="utf-8")
    with pytest.raises(OTEError, match="worktree is not clean"):
        VerifiedMappingEngine(application, automation).build_review_report(
            candidate_report(application, automation, app_commit, auto_commit)
        )


def test_stale_candidate_revision_is_rejected(repositories):
    application, automation, app_commit, auto_commit = repositories
    candidates = candidate_report(application, automation, app_commit, auto_commit)
    candidates["application_commit"] = "0" * 40
    with pytest.raises(OTEError, match="stale"):
        VerifiedMappingEngine(application, automation).build_review_report(candidates)


def test_manual_approval_rejects_stale_repository_revision(
    repositories, monkeypatch
):
    application, automation, app_commit, auto_commit = repositories
    candidates = candidate_report(application, automation, app_commit, auto_commit)
    report = VerifiedMappingEngine(application, automation).build_review_report(candidates)
    mapping = report["proposed_mappings"][0]
    monkeypatch.setenv("OTE_MAPPING_REVIEWERS", "reviewer@example.invalid")
    source = application / "src" / "Login.tsx"
    source.write_text(
        source.read_text(encoding="utf-8") + "// later revision\n",
        encoding="utf-8",
    )
    git(application, "add", "-A")
    git(application, "commit", "-m", "advance application revision")
    with pytest.raises(OTEError, match="HEAD mismatch"):
        VerifiedMappingEngine(application, automation).approve_mapping(
            report,
            mapping["stable_scenario_id"],
            mapping["component_id"],
            "reviewer@example.invalid",
            mapping["evidence_references"],
        )


def test_manual_approval_rejects_stale_automation_revision(
    repositories, monkeypatch
):
    application, automation, app_commit, auto_commit = repositories
    report = VerifiedMappingEngine(application, automation).build_review_report(
        candidate_report(application, automation, app_commit, auto_commit)
    )
    mapping = report["proposed_mappings"][0]
    monkeypatch.setenv("OTE_MAPPING_REVIEWERS", "reviewer@example.invalid")
    feature = (
        automation
        / "PIMS"
        / "src"
        / "test"
        / "resources"
        / "features"
        / "login.feature"
    )
    feature.write_text(
        feature.read_text(encoding="utf-8") + "# source change\n",
        encoding="utf-8",
    )
    git(automation, "add", "-A")
    git(automation, "commit", "-m", "advance automation revision")
    with pytest.raises(OTEError, match="HEAD mismatch"):
        VerifiedMappingEngine(application, automation).approve_mapping(
            report,
            mapping["stable_scenario_id"],
            mapping["component_id"],
            "reviewer@example.invalid",
            mapping["evidence_references"],
        )


def test_selection_keeps_full_fallback_when_optimal_readiness_is_blocked():
    selection = SelectionEngine(
        "C:/application", "C:/automation"
    ).select(
        {
            "baseline_commit": "a" * 40,
            "target_commit": "b" * 40,
            "changed_files": [],
            "warnings": [],
            "analysis_status": "completed",
        },
        {
            "repository_commit": "c" * 40,
            "tests": [
                {
                    "execution_identifier": "feature::scenario",
                    "test_name": "scenario",
                    "test_file": "feature",
                    "framework": "Cucumber",
                }
            ],
        },
        {
            "application_commit": "b" * 40,
            "automation_commit": "c" * 40,
            "scenario_mappings": [],
            "optimal_readiness": {
                "optimal_ready": False,
                "blocking_reasons": ["dependency graph incomplete"],
            },
        },
        requested_mode="OPTIMAL",
    )
    assert selection["effective_mode"] == "FULL"
    assert selection["selected_scenarios"] == ["feature::scenario"]
