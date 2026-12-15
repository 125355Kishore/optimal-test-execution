from __future__ import annotations

import json
import shutil
import sqlite3
import subprocess
from pathlib import Path

import pytest

from ote.cli import main
from ote.errors import OTEError
from ote.execution.orchestrator import ExecutionOrchestrator
from ote.execution.cucumber_adapter import CucumberJUnitAdapter
from ote.execution.report_parsers import parse_cucumber_json, parse_junit_xml
from ote.knowledge_base.sqlite_store import SQLiteTestKnowledgeBase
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
def automation(tmp_path: Path) -> tuple[Path, str, list[str]]:
    application = tmp_path / "application"
    application.mkdir()
    git(application, "init")
    git(application, "config", "user.name", "OTE Tests")
    git(application, "config", "user.email", "ote@example.invalid")
    source = application / "app.txt"
    source.write_text("baseline\n", encoding="utf-8")
    git(application, "add", "-A")
    git(application, "commit", "-m", "application baseline")
    source.write_text("baseline\nhead\n", encoding="utf-8")
    git(application, "add", "-A")
    git(application, "commit", "-m", "application head")
    git(application, "remote", "add", "origin", "https://example.invalid/fixture-app.git")

    repository = tmp_path / "automation"
    project = repository / "PIMS"
    feature = project / "src" / "test" / "resources" / "features" / "suite.feature"
    feature.parent.mkdir(parents=True)
    (project / "pom.xml").write_text("<project />\n", encoding="utf-8")
    runner = project / "src" / "test" / "java" / "testRunners"
    runner.mkdir(parents=True)
    (runner / "TestRunner.java").write_text("class TestRunner {}\n", encoding="utf-8")
    resources = project / "src" / "test" / "resources"
    (resources / "Config.properties").write_text(
        "CoverageAppUrl=http://localhost:3000/\n", encoding="utf-8"
    )
    feature.write_text(
        "Feature: Suite\n"
        "  Scenario: duplicate name\n"
        "    Given a passing step\n"
        "\n"
        "  Scenario: duplicate name\n"
        "    Given another passing step\n",
        encoding="utf-8",
    )
    repository.mkdir(exist_ok=True)
    git(repository, "init")
    git(repository, "config", "user.name", "OTE Tests")
    git(repository, "config", "user.email", "ote@example.invalid")
    git(repository, "add", "-A")
    git(repository, "commit", "-m", "automation fixture")
    commit = git(repository, "rev-parse", "HEAD")
    identifiers = [
        "PIMS/src/test/resources/features/suite.feature::duplicate name (line 2)",
        "PIMS/src/test/resources/features/suite.feature::duplicate name (line 5)",
    ]
    return repository, commit, identifiers


def create_manifest(
    path: Path,
    commit: str,
    identifiers: list[str],
    selected: list[str] | None = None,
    excluded: list[str] | None = None,
    mode: str = "FULL",
) -> Path:
    selected = identifiers if selected is None else selected
    excluded = [] if excluded is None else excluded
    application = path.parent / "application"
    application_commit = git(application, "rev-parse", "HEAD")
    baseline_commit = git(application, "rev-parse", "HEAD^")
    manifest = {
        "schema_version": "1.0",
        "selection_id": "selection-fixture",
        "requested_mode": "OPTIMAL",
        "effective_mode": mode,
        "application_commit": application_commit,
        "automation_commit": commit,
        "baseline_commit": baseline_commit,
        "application_repository_identity": "https://example.invalid/fixture-app.git",
        "total_scenarios": len(identifiers),
        "selected_scenarios": selected,
        "excluded_scenarios": excluded,
        "selection_reasons": {},
        "fallback_reasons": [],
        "analysis_status": "completed",
    }
    path.write_text(json.dumps(manifest), encoding="utf-8")
    return path


def make_orchestrator(repository: Path, runner=None) -> ExecutionOrchestrator:
    return ExecutionOrchestrator(
        repository,
        application_repository=repository.parent / "application",
        runner=runner or subprocess.run,
    )


def report_payload(statuses: list[tuple[int, str]]) -> list[dict]:
    return [
        {
            "uri": "src/test/resources/features/suite.feature",
            "elements": [
                {
                    "type": "scenario",
                    "name": "duplicate name",
                    "line": line,
                    "steps": [
                        {"result": {"status": status, "duration": 1_000_000}}
                    ],
                }
                for line, status in statuses
            ],
        }
    ]


def mocked_runner(report_statuses: list[tuple[int, str]] | None = None, code: int = 0):
    def run(command, cwd, **kwargs):
        if report_statuses is not None:
            path = Path(cwd) / "target" / "cucumber-reports" / "cucumber.json"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(report_payload(report_statuses)), encoding="utf-8")
        return subprocess.CompletedProcess(command, code, "ok", "")

    return run


def test_valid_full_manifest_and_command(automation, tmp_path: Path):
    repository, commit, identifiers = automation
    manifest = create_manifest(tmp_path / "manifest.json", commit, identifiers)
    plan = make_orchestrator(repository).plan(manifest)
    assert plan["effective_mode"] == "FULL"
    assert plan["execution_status"] == "NOT_EXECUTED"
    assert plan["command"][-1] == "test"
    assert "-Dtest=TestRunner" in plan["command"]
    assert "cucumber.features" not in " ".join(plan["command"])
    assert plan["safety_checks"]["manifest_freshness"] == "passed"


def test_full_mode_reconciles_only_stale_line_numbers_by_unique_identity(
    automation, tmp_path: Path
):
    repository, _, original_ids = automation
    unique_feature = (
        repository
        / "PIMS"
        / "src"
        / "test"
        / "resources"
        / "features"
        / "unique.feature"
    )
    unique_feature.write_text(
        "Feature: Unique\n"
        "  Scenario: unique first\n"
        "    Given a passing step\n"
        "\n"
        "  Scenario: unique second\n"
        "    Given another passing step\n",
        encoding="utf-8",
    )
    git(repository, "add", "-A")
    git(repository, "commit", "-m", "add unique scenario names")
    commit = git(repository, "rev-parse", "HEAD")
    unique_ids = [
        "PIMS/src/test/resources/features/unique.feature::unique first (line 2)",
        "PIMS/src/test/resources/features/unique.feature::unique second (line 5)",
    ]
    ids = original_ids + unique_ids
    stale_ids = original_ids + [
        item.replace("(line 2)", "(line 1)").replace("(line 5)", "(line 4)")
        for item in unique_ids
    ]
    manifest = create_manifest(tmp_path / "manifest.json", commit, ids, stale_ids)
    plan = make_orchestrator(repository).plan(manifest)
    assert plan["command"][-1] == "test"
    assert "cucumber.features" not in " ".join(plan["command"])
    assert plan["safety_checks"]["scenario_identifiers"] == (
        "passed_with_full_mode_line_reconciliation"
    )
    assert plan["validation_warnings"]


def test_invalid_manifest_is_rejected(automation, tmp_path: Path):
    repository, _, _ = automation
    path = tmp_path / "bad.json"
    path.write_text('{"schema_version":"1.0"}', encoding="utf-8")
    with pytest.raises(OTEError, match="missing required fields"):
        make_orchestrator(repository).plan(path)


@pytest.mark.parametrize("mode", ["OPTIMAL", "EXTENDED"])
def test_impacted_modes_use_precise_line_filters(automation, tmp_path: Path, mode: str):
    repository, commit, ids = automation
    manifest = create_manifest(
        tmp_path / "manifest.json", commit, ids, [ids[0]], [ids[1]], mode
    )
    command = make_orchestrator(repository).plan(manifest)["command"]
    joined = " ".join(command)
    assert "suite.feature:2" in joined
    assert "suite.feature:5" not in joined
    assert "-Dcucumber.filter.name=" in joined


def test_duplicate_scenario_names_are_valid_when_lines_differ(automation, tmp_path: Path):
    repository, commit, ids = automation
    manifest = create_manifest(
        tmp_path / "manifest.json", commit, ids, ids, [], "OPTIMAL"
    )
    command = make_orchestrator(repository).plan(manifest)["command"]
    assert "suite.feature:2" in " ".join(command)
    assert "suite.feature:5" in " ".join(command)


def test_scenario_outline_example_ids_are_verified(automation):
    repository, _, _ = automation
    feature = (
        repository
        / "PIMS"
        / "src"
        / "test"
        / "resources"
        / "features"
        / "outline.feature"
    )
    feature.write_text(
        "Feature: Outline\n"
        "  Scenario Outline: look up a value\n"
        "    Given a value <value>\n"
        "    Examples:\n"
        "      | value |\n"
        "      | first |\n"
        "      | second |\n",
        encoding="utf-8",
    )
    adapter = CucumberJUnitAdapter(repository)
    parsed = adapter.parse_scenario_id(
        "PIMS/src/test/resources/features/outline.feature::"
        "look up a value [first] (line 2)"
    )
    assert parsed.name == "look up a value [first]"
    assert parsed.example_line == 6
    command = adapter.build_command(
        "OPTIMAL",
        [
            "PIMS/src/test/resources/features/outline.feature::"
            "look up a value [first] (line 2)"
        ],
    )
    command_text = " ".join(command)
    assert "outline.feature:6" in command_text
    assert "^look\\ up\\ a\\ value$" in command_text
    with pytest.raises(OTEError, match="name/line mismatch"):
        adapter.parse_scenario_id(
            "PIMS/src/test/resources/features/outline.feature::"
            "look up a value [invented] (line 2)"
        )


def test_shadow_mode_plans_full_suite(automation, tmp_path: Path):
    repository, commit, ids = automation
    manifest = create_manifest(
        tmp_path / "manifest.json", commit, ids, [ids[0]], [ids[1]], "OPTIMAL"
    )
    plan = make_orchestrator(repository).plan(manifest, shadow=True)
    assert plan["effective_mode"] == "SHADOW"
    assert "cucumber.features" not in " ".join(plan["command"])


def test_shadow_execution_reports_full_suite_and_optimal_prediction(automation, tmp_path: Path):
    repository, commit, ids = automation
    manifest = create_manifest(
        tmp_path / "manifest.json", commit, ids, [ids[0]], [ids[1]], "OPTIMAL"
    )
    report = make_orchestrator(
        repository, mocked_runner([(2, "passed"), (5, "passed")])
    ).execute(manifest, shadow=True)
    assert report["effective_mode"] == "SHADOW"
    assert report["selected_scenarios"] == 2
    assert report["optimal_selected_scenarios"] == 1
    assert report["not_selected"] == 0
    assert report["execution_status"] == "COMPLETED"
    assert report["shadow_validation"]["status"] == "COMPARED"
    assert report["shadow_validation"]["failed_would_be_missed"] == 0


def test_shadow_execution_detects_failure_in_predicted_excluded_scenario(
    automation,
    tmp_path: Path,
):
    repository, commit, ids = automation
    manifest = create_manifest(
        tmp_path / "manifest.json", commit, ids, [ids[0]], [ids[1]], "OPTIMAL"
    )
    report = make_orchestrator(
        repository,
        mocked_runner([(2, "passed"), (5, "failed")]),
    ).execute(manifest, shadow=True)
    assert report["execution_status"] == "FAILED"
    assert report["shadow_validation"]["status"] == "COMPARED"
    assert report["shadow_validation"]["failed_would_be_missed"] == 1
    assert report["shadow_validation"]["failed_would_be_missed_scenario_ids"] == [
        ids[1]
    ]


def test_empty_optimal_selection_does_not_invoke_runner(automation, tmp_path: Path):
    repository, commit, ids = automation
    manifest = create_manifest(
        tmp_path / "manifest.json", commit, ids, [], ids, "OPTIMAL"
    )

    def fail_if_called(*args, **kwargs):
        raise AssertionError("empty selection invoked subprocess")

    report = make_orchestrator(repository, fail_if_called).execute(manifest)
    assert report["execution_status"] == "NO_TESTS_SELECTED"
    assert report["executed_scenarios"] == 0


def test_missing_selected_scenario_fails_closed(automation, tmp_path: Path):
    repository, commit, ids = automation
    manifest = create_manifest(
        tmp_path / "manifest.json", commit, ids, [ids[0]], [], "OPTIMAL"
    )
    with pytest.raises(OTEError, match="do not match"):
        make_orchestrator(repository).plan(manifest)


def test_duplicate_manifest_ids_are_rejected(automation, tmp_path: Path):
    repository, commit, ids = automation
    manifest = create_manifest(
        tmp_path / "manifest.json", commit, ids, [ids[0], ids[0]], [], "OPTIMAL"
    )
    with pytest.raises(OTEError, match="duplicate selected"):
        make_orchestrator(repository).plan(manifest)


def test_invalid_repository_revision_is_rejected(automation, tmp_path: Path):
    repository, _, ids = automation
    manifest = create_manifest(tmp_path / "manifest.json", "c" * 40, ids)
    with pytest.raises(OTEError, match="revision mismatch"):
        make_orchestrator(repository).plan(manifest)


def test_application_checkout_revision_is_verified(automation, tmp_path: Path):
    repository, commit, ids = automation
    manifest = create_manifest(tmp_path / "manifest.json", commit, ids)
    data = json.loads(manifest.read_text(encoding="utf-8"))
    data["application_commit"] = "d" * 40
    manifest.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(OTEError, match="HEAD mismatch"):
        make_orchestrator(repository).plan(manifest)


def test_application_repository_identity_is_verified(automation, tmp_path: Path):
    repository, commit, ids = automation
    manifest = create_manifest(tmp_path / "manifest.json", commit, ids)
    data = json.loads(manifest.read_text(encoding="utf-8"))
    data["application_repository_identity"] = "https://example.invalid/other-app.git"
    manifest.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(OTEError, match="identity mismatch"):
        make_orchestrator(repository).plan(manifest)


def test_application_checkout_is_required(automation, tmp_path: Path):
    repository, commit, ids = automation
    manifest = create_manifest(tmp_path / "manifest.json", commit, ids)
    with pytest.raises(OTEError, match="Application repository path is required"):
        ExecutionOrchestrator(repository).plan(manifest)


def test_dry_run_does_not_invoke_runner(automation, tmp_path: Path):
    repository, commit, ids = automation
    manifest = create_manifest(tmp_path / "manifest.json", commit, ids)

    def fail_if_called(*args, **kwargs):
        raise AssertionError("dry-run invoked subprocess")

    report = make_orchestrator(repository, fail_if_called).plan(manifest)
    assert report["execution_status"] == "NOT_EXECUTED"
    assert report["executed_scenarios"] == 0


def test_timeout_is_recorded(automation, tmp_path: Path):
    repository, commit, ids = automation
    manifest = create_manifest(tmp_path / "manifest.json", commit, ids)

    def timeout(*args, **kwargs):
        raise subprocess.TimeoutExpired(args[0], kwargs["timeout"], output="partial")

    report = make_orchestrator(repository, timeout).execute(
        manifest, timeout_seconds=1
    )
    assert report["execution_status"] == "TIMEOUT"
    assert report["failure_detail"] == "Execution timed out after 1 seconds."
    assert report["executed_scenarios"] == 0


def test_nonzero_process_exit_is_failed(automation, tmp_path: Path):
    repository, commit, ids = automation
    manifest = create_manifest(tmp_path / "manifest.json", commit, ids)
    report = make_orchestrator(repository, mocked_runner(code=7)).execute(manifest)
    assert report["execution_status"] == "FAILED"
    assert report["exit_code"] == 7


def test_missing_reports_are_not_reported_as_passed(automation, tmp_path: Path):
    repository, commit, ids = automation
    manifest = create_manifest(tmp_path / "manifest.json", commit, ids)
    report = make_orchestrator(repository, mocked_runner()).execute(manifest)
    assert report["execution_status"] == "COMPLETED_WITHOUT_REPORTS"
    assert report["passed"] == 0
    assert report["not_executed"] == 2


def test_partial_execution_keeps_missing_scenarios_unexecuted(automation, tmp_path: Path):
    repository, commit, ids = automation
    manifest = create_manifest(tmp_path / "manifest.json", commit, ids)
    report = make_orchestrator(repository, mocked_runner([(2, "passed")])).execute(
        manifest
    )
    assert report["execution_status"] == "PARTIAL"
    assert report["passed"] == 1
    assert report["not_executed"] == 1
    assert report["not_executed_scenario_ids"] == [ids[1]]


def test_cucumber_json_parser_reports_statuses(tmp_path: Path):
    path = tmp_path / "cucumber.json"
    path.write_text(json.dumps(report_payload([(2, "passed"), (5, "failed")])))
    parsed = parse_cucumber_json(path)
    assert [item["status"] for item in parsed["scenarios"]] == ["passed", "failed"]
    assert parsed["duration_ms"] == 2


def test_junit_xml_parser_reports_statuses(tmp_path: Path):
    path = tmp_path / "junit.xml"
    path.write_text(
        '<testsuite time="0.5"><testcase name="pass" time="0.2"/>'
        '<testcase name="fail"><failure/></testcase>'
        '<testcase name="skip"><skipped/></testcase></testsuite>',
        encoding="utf-8",
    )
    parsed = parse_junit_xml(path)
    assert [item["status"] for item in parsed["scenarios"]] == [
        "passed",
        "failed",
        "skipped",
    ]
    assert parsed["duration_ms"] == 500


def test_sqlite_execution_persistence(automation, tmp_path: Path):
    repository, commit, ids = automation
    manifest = create_manifest(tmp_path / "manifest.json", commit, ids)
    report = make_orchestrator(repository).plan(manifest)
    database = tmp_path / "execution.sqlite3"
    SQLiteTestKnowledgeBase(database).persist_execution(report)
    with sqlite3.connect(database) as connection:
        row = connection.execute(
            "SELECT selection_id, execution_status, selected_scenario_ids_json "
            "FROM test_executions"
        ).fetchone()
    assert row[0] == "selection-fixture"
    assert row[1] == "NOT_EXECUTED"
    assert json.loads(row[2]) == ids


def test_cli_defaults_to_dry_run(automation, tmp_path: Path, capsys):
    repository, commit, ids = automation
    manifest = create_manifest(tmp_path / "manifest.json", commit, ids)
    output = tmp_path / "execution.json"
    database = tmp_path / "execution.sqlite3"
    status = main(
        [
            "execute-tests",
            "--manifest",
            str(manifest),
            "--automation-repo",
            str(repository),
            "--application-repo",
            str(repository.parent / "application"),
            "--output",
            str(output),
            "--database",
            str(database),
        ]
    )
    report = json.loads(output.read_text(encoding="utf-8"))
    assert status == 0
    assert report["dry_run"] is True
    assert report["execution_status"] == "NOT_EXECUTED"
