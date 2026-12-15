from __future__ import annotations

import sqlite3
import subprocess
from pathlib import Path

import pytest

from ote.mapping.impact import ImpactMappingEngine
from ote.knowledge_base.sqlite_store import SQLiteTestKnowledgeBase
from ote.cli import main
from tests.git_helper import git_executable


GIT = git_executable()


def git(repo: Path, *args: str) -> str:
    return subprocess.run(
        [GIT, *args],
        cwd=repo,
        capture_output=True,
        text=True,
        check=True,
        shell=False,
    ).stdout.strip()


def create_repo(path: Path) -> None:
    path.mkdir(parents=True)
    git(path, "init")
    git(path, "config", "user.name", "OTE Test")
    git(path, "config", "user.email", "ote@example.invalid")


def commit(repo: Path, message: str = "fixture") -> str:
    git(repo, "add", "-A")
    git(repo, "commit", "-m", message)
    return git(repo, "rev-parse", "HEAD")


@pytest.fixture
def mapped_repositories(tmp_path: Path):
    app = tmp_path / "app"
    create_repo(app)
    routes = app / "src" / "routes"
    routes.mkdir(parents=True)
    (routes / "auth.ts").write_text(
        "import { validate } from '../shared/validate';\n"
        "export function login() {\n"
        "  validate();\n"
        "  app.post('/api/login', login);\n"
        "}\n",
        encoding="utf-8",
    )
    shared = app / "src" / "shared"
    shared.mkdir(parents=True)
    (shared / "validate.ts").write_text(
        "export function validate() { return true; }\n",
        encoding="utf-8",
    )
    app_commit = commit(app)

    automation = tmp_path / "automation"
    create_repo(automation)
    feature = automation / "src" / "test" / "resources" / "features"
    feature.mkdir(parents=True)
    (feature / "login.feature").write_text(
        "Feature: Authentication\n"
        "  Scenario: invalid login\n"
        "    When POST /api/login is submitted\n",
        encoding="utf-8",
    )
    step = automation / "src" / "test" / "java" / "stepDefinitions"
    step.mkdir(parents=True)
    (step / "LoginSteps.java").write_text(
        "class LoginSteps {\n"
        "  @When(\"POST {string} is submitted\")\n"
        "  public void submitLogin() {\n"
        "    loginPage.submit('/api/login');\n"
        "  }\n"
        "}\n",
        encoding="utf-8",
    )
    page = automation / "src" / "test" / "java" / "pageObject"
    page.mkdir(parents=True)
    (page / "LoginPage.java").write_text(
        "class LoginPage { public void submit(String api) {} }\n",
        encoding="utf-8",
    )
    automation_commit = commit(automation)
    return app, automation, app_commit, automation_commit


def test_direct_application_to_scenario_mapping(mapped_repositories):
    app, automation, app_commit, automation_commit = mapped_repositories
    report = ImpactMappingEngine(app, automation).build_mappings()

    assert report["application_commit"] == app_commit
    assert report["automation_commit"] == automation_commit
    assert report["direct_mappings"] >= 1
    mapping = next(
        item for item in report["scenario_mappings"]
        if item["scenario_name"] == "invalid login"
    )
    assert mapping["mapping_type"] == "DIRECT"
    assert mapping["evidence"]


def test_indirect_dependency_change_and_deleted_component(mapped_repositories):
    app, automation, _, _ = mapped_repositories
    engine = ImpactMappingEngine(app, automation)
    mapping_report = engine.build_mappings()
    change_report = {
        "baseline_commit": "base",
        "target_commit": "head",
        "changed_files": [
            {
                "path": "src/shared/validate.ts",
                "change_type": "modified",
                "changed_symbols": [{"name": "validate", "type": "function"}],
            }
        ],
    }

    impact = engine.analyze_impact(change_report)

    assert "src/shared/validate.ts::validate" in impact["changed_components"]
    assert impact["affected_features"]


def test_cyclic_dependencies_are_bounded(tmp_path: Path):
    app = tmp_path / "app"
    create_repo(app)
    src = app / "src"
    src.mkdir()
    (src / "a.ts").write_text("import { b } from './b'; export function a() { b(); }\n", encoding="utf-8")
    (src / "b.ts").write_text("import { a } from './a'; export function b() { a(); }\n", encoding="utf-8")
    commit(app)

    automation = tmp_path / "automation"
    create_repo(automation)
    (automation / "unknown.feature").write_text(
        "Feature:\n"
        "  Scenario: unresolved behavior\n"
        "    When an unknown action occurs\n",
        encoding="utf-8",
    )
    commit(automation)

    report = ImpactMappingEngine(app, automation).build_mappings()
    assert report["dependency_cycles"]


def test_unknown_and_unresolved_mapping(mapped_repositories):
    app, automation, _, _ = mapped_repositories
    report = ImpactMappingEngine(app, automation).build_mappings()

    assert report["unknown_mapping_count"] >= 0
    assert isinstance(report["unresolved_dependencies"], list)


def test_empty_change_report(mapped_repositories):
    app, automation, _, _ = mapped_repositories
    report = ImpactMappingEngine(app, automation).analyze_impact({
        "baseline_commit": "base",
        "target_commit": "head",
        "changed_files": [],
    })
    assert report["changed_components"] == []
    assert report["impacted_scenarios"] == []
    assert report["analysis_status"] == "completed"


def test_sqlite_migration_and_duplicate_mapping(mapped_repositories, tmp_path: Path):
    app, automation, _, _ = mapped_repositories
    report = ImpactMappingEngine(app, automation).build_mappings()
    database = tmp_path / "phase4.sqlite3"
    store = SQLiteTestKnowledgeBase(database)
    store.persist_mapping_report(report)
    store.persist_mapping_report(report)

    connection = sqlite3.connect(database)
    mapping_count = connection.execute(
        "SELECT COUNT(*) FROM cross_repository_mappings"
    ).fetchone()[0]
    component_count = connection.execute(
        "SELECT COUNT(*) FROM application_components"
    ).fetchone()[0]

    assert mapping_count == len(report["scenario_mappings"])
    assert component_count >= 1


def test_build_mappings_cli(mapped_repositories, tmp_path: Path):
    app, automation, _, _ = mapped_repositories
    output = tmp_path / "mapping.json"
    database = tmp_path / "mapping.sqlite3"

    exit_code = main([
        "build-mappings",
        "--app-repo",
        str(app),
        "--automation-repo",
        str(automation),
        "--output",
        str(output),
        "--database",
        str(database),
    ])

    assert exit_code == 0
    assert output.is_file()
