from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from ote.test_discovery.discovery import TestDiscoveryEngine
from ote.knowledge_base.sqlite_store import SQLiteTestKnowledgeBase
from ote.errors import GitRepositoryError
from tests.git_helper import git_executable


def git(repo: Path, *args: str) -> str:
    return subprocess.run(
        [git_executable(), *args],
        cwd=repo,
        capture_output=True,
        text=True,
        check=True,
        shell=False,
    ).stdout.strip()


@pytest.fixture
def automation_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "automation"
    repo.mkdir()
    git(repo, "init")
    git(repo, "config", "user.name", "OTE Test")
    git(repo, "config", "user.email", "ote@example.invalid")
    return repo


def commit(repo: Path) -> str:
    git(repo, "add", "-A")
    git(repo, "commit", "-m", "automation")
    return git(repo, "rev-parse", "HEAD")


def test_nested_cucumber_discovery_and_duplicate_names(automation_repo: Path):
    feature = automation_repo / "nested" / "login.feature"
    feature.parent.mkdir(parents=True)
    feature.write_text(
        "@smoke\n"
        "Feature: Authentication\n"
        "  As a user\n"
        "  Scenario: valid login\n"
        "    Given the login page is ready\n"
        "  Scenario: valid login\n"
        "    When login is submitted\n",
        encoding="utf-8",
    )
    commit(automation_repo)

    inventory = TestDiscoveryEngine(automation_repo).discover()

    assert inventory["framework"] == "cucumber-junit"
    assert inventory["test_count"] == 2
    assert len({test["execution_identifier"] for test in inventory["tests"]}) == 2
    assert inventory["tests"][0]["test_id"] is None
    assert all(test["feature"] == "Authentication" for test in inventory["tests"])
    assert inventory["feature_file_count"] == 1
    assert inventory["unique_feature_count"] == 1
    assert inventory["scenario_count"] == 2
    assert len({test["stable_scenario_id"] for test in inventory["tests"]}) == 2


def test_separate_feature_files_keep_distinct_inventory_entries(automation_repo: Path):
    features = automation_repo / "PIMS" / "src" / "test" / "resources" / "features"
    features.mkdir(parents=True)
    for name in ("login", "export"):
        (features / f"{name}.feature").write_text(
            "Feature: Shared Behaviour\n"
            f"  Scenario: {name} scenario\n"
            "    Given shared setup is ready\n",
            encoding="utf-8",
        )
    commit(automation_repo)

    inventory = TestDiscoveryEngine(automation_repo).discover()

    assert inventory["feature_file_count"] == 2
    assert inventory["unique_feature_count"] == 1
    assert inventory["scenario_count"] == 2
    assert len({test["test_file"] for test in inventory["tests"]}) == 2


def test_pytest_nested_parameterized_fixture_discovery(automation_repo: Path):
    tests_dir = automation_repo / "tests" / "nested"
    tests_dir.mkdir(parents=True)
    (tests_dir / "test_login.py").write_text(
        "import pytest\n\n"
        "@pytest.mark.smoke\n"
        "@pytest.mark.parametrize('username', ['valid', 'locked'])\n"
        "def test_invalid_login(username):\n"
        "    '''Invalid login behavior.'''\n"
        "    pass\n",
        encoding="utf-8",
    )
    commit(automation_repo)

    inventory = TestDiscoveryEngine(automation_repo).discover()
    test = next(item for item in inventory["tests"] if item["test_name"] == "test_invalid_login")

    assert test["framework"] == "pytest"
    assert test["parameterized"] is True
    assert test["fixtures"] == ["username"]
    assert "pytest:parametrize" in test["tags"]
    assert test["feature"] == "Authentication"
    assert test["execution_identifier"].endswith(
        "tests/nested/test_login.py::test_invalid_login"
    )


def test_page_object_and_api_references(automation_repo: Path):
    feature = automation_repo / "src" / "test" / "resources" / "features"
    feature.mkdir(parents=True)
    (feature / "coverage.feature").write_text(
        "Feature: Test Coverage Analyser\n"
        "  Scenario: export JSON\n"
        "    When the user submits /api/analyse/path\n",
        encoding="utf-8",
    )
    steps = automation_repo / "src" / "test" / "java" / "stepDefinitions"
    steps.mkdir(parents=True)
    (steps / "CoverageSteps.java").write_text(
        "import pageObject.TestCoverageAnalyserPage;\n"
        "class CoverageSteps {\n"
        "  @When(\"the user submits /api/analyse/path\")\n"
        "  public void submit(TestCoverageAnalyserPage page) {}\n"
        "}\n",
        encoding="utf-8",
    )
    page_dir = automation_repo / "src" / "test" / "java" / "pageObject"
    page_dir.mkdir(parents=True)
    (page_dir / "TestCoverageAnalyserPage.java").write_text(
        "public class TestCoverageAnalyserPage {}\n",
        encoding="utf-8",
    )
    commit(automation_repo)

    inventory = TestDiscoveryEngine(automation_repo).discover()
    test = inventory["tests"][0]

    assert "/api/analyse/path" in test["related_apis"]
    assert "TestCoverageAnalyserPage" in test["referenced_page_objects"]


def test_unknown_feature_mapping(automation_repo: Path):
    feature = automation_repo / "unknown.feature"
    feature.write_text(
        "Feature:\n"
        "  Scenario: do something unusual\n"
        "    When a generic action occurs\n",
        encoding="utf-8",
    )
    commit(automation_repo)

    inventory = TestDiscoveryEngine(automation_repo).discover()
    test = inventory["tests"][0]

    assert test["feature"] is None
    assert test["mapping_status"] == "unknown"


def test_junit_annotation_discovery(automation_repo: Path):
    java_file = automation_repo / "src" / "test" / "java" / "LoginTest.java"
    java_file.parent.mkdir(parents=True)
    java_file.write_text(
        "class LoginTest {\n"
        "  @Test\n"
        "  public void testValidLogin() {}\n"
        "}\n",
        encoding="utf-8",
    )
    commit(automation_repo)

    inventory = TestDiscoveryEngine(automation_repo).discover()

    assert inventory["framework"] == "junit"
    assert inventory["tests"][0]["test_name"] == "testValidLogin"
    assert inventory["tests"][0]["feature"] == "Authentication"


def test_sqlite_persistence_and_refresh(automation_repo: Path, tmp_path: Path):
    feature = automation_repo / "login.feature"
    feature.write_text(
        "Feature: Authentication\n"
        "  Scenario: valid login\n"
        "    Given login is ready\n",
        encoding="utf-8",
    )
    commit(automation_repo)
    engine = TestDiscoveryEngine(automation_repo)
    inventory = engine.discover()
    database = tmp_path / "inventory.sqlite3"
    store = SQLiteTestKnowledgeBase(database)
    first_run = store.refresh(inventory, engine.last_tests)
    assert first_run
    assert len(store.active_tests()) == 1

    feature.write_text(
        "Feature: Authentication\n"
        "  Scenario: invalid login\n"
        "    Given login is ready\n",
        encoding="utf-8",
    )
    commit(automation_repo)
    inventory = engine.discover()
    second_run = store.refresh(inventory, engine.last_tests)

    assert second_run
    active = store.active_tests()
    assert len(active) == 1
    assert active[0]["test_name"] == "invalid login"


def test_invalid_repository_path(tmp_path: Path):
    with pytest.raises(GitRepositoryError):
        TestDiscoveryEngine(tmp_path / "missing").discover()


def test_unsupported_framework(automation_repo: Path):
    (automation_repo / "README.txt").write_text("No tests here.\n", encoding="utf-8")
    commit(automation_repo)
    inventory = TestDiscoveryEngine(automation_repo).discover()
    assert inventory["framework"] == "unsupported"
    assert inventory["test_count"] == 0
