from __future__ import annotations

import json
import sqlite3
import uuid
import hashlib
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable

from ote.test_discovery.discovery import DiscoveredTest


class SQLiteTestKnowledgeBase:
    def __init__(self, database: str | Path):
        self.database = Path(database).expanduser().resolve()
        self.database.parent.mkdir(parents=True, exist_ok=True)

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.database)
        connection.execute("PRAGMA foreign_keys = ON")
        connection.row_factory = sqlite3.Row
        return connection

    def initialize(self) -> None:
        with self._connect() as connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS inventory_runs (
                    id TEXT PRIMARY KEY,
                    repository TEXT NOT NULL,
                    repository_commit TEXT NOT NULL,
                    framework TEXT NOT NULL,
                    discovery_timestamp TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS test_inventory (
                    id TEXT PRIMARY KEY,
                    run_id TEXT NOT NULL,
                    test_id TEXT,
                    test_name TEXT NOT NULL,
                    test_file TEXT NOT NULL,
                    framework TEXT NOT NULL,
                    description TEXT,
                    feature TEXT,
                    tags_json TEXT NOT NULL,
                    referenced_page_objects_json TEXT NOT NULL,
                    referenced_apis_json TEXT NOT NULL,
                    dependencies_json TEXT NOT NULL,
                    fixtures_json TEXT NOT NULL,
                    execution_identifier TEXT NOT NULL,
                    discovery_timestamp TEXT NOT NULL,
                    repository_commit TEXT NOT NULL,
                    mapping_status TEXT NOT NULL,
                    mapping_evidence_json TEXT NOT NULL,
                    source_line INTEGER,
                    parameterized INTEGER NOT NULL DEFAULT 0,
                    active INTEGER NOT NULL DEFAULT 1,
                    FOREIGN KEY(run_id) REFERENCES inventory_runs(id)
                );

                CREATE UNIQUE INDEX IF NOT EXISTS ux_test_inventory_execution
                    ON test_inventory(repository_commit, framework, execution_identifier);
                CREATE INDEX IF NOT EXISTS ix_test_inventory_feature
                    ON test_inventory(feature, mapping_status);
                CREATE INDEX IF NOT EXISTS ix_test_inventory_file
                    ON test_inventory(test_file);
                CREATE INDEX IF NOT EXISTS ix_test_inventory_active
                    ON test_inventory(active);

                CREATE TABLE IF NOT EXISTS test_mapping_evidence (
                    id TEXT PRIMARY KEY,
                    test_record_id TEXT NOT NULL,
                    evidence_type TEXT NOT NULL,
                    evidence TEXT NOT NULL,
                    source_file TEXT NOT NULL,
                    source_line INTEGER,
                    FOREIGN KEY(test_record_id) REFERENCES test_inventory(id) ON DELETE CASCADE
                );
                CREATE INDEX IF NOT EXISTS ix_mapping_evidence_test
                    ON test_mapping_evidence(test_record_id);

                CREATE TABLE IF NOT EXISTS application_components (
                    id TEXT PRIMARY KEY,
                    application_commit TEXT NOT NULL,
                    name TEXT NOT NULL,
                    component_type TEXT NOT NULL,
                    source_file TEXT NOT NULL,
                    source_line INTEGER,
                    feature TEXT,
                    evidence_json TEXT NOT NULL,
                    imports_json TEXT NOT NULL,
                    routes_json TEXT NOT NULL,
                    active INTEGER NOT NULL DEFAULT 1
                );
                CREATE INDEX IF NOT EXISTS ix_app_component_feature
                    ON application_components(feature);

                CREATE TABLE IF NOT EXISTS source_dependencies (
                    id TEXT PRIMARY KEY,
                    application_commit TEXT NOT NULL,
                    from_component TEXT NOT NULL,
                    to_component TEXT NOT NULL,
                    dependency_type TEXT NOT NULL,
                    evidence TEXT NOT NULL,
                    UNIQUE(application_commit, from_component, to_component, dependency_type)
                );

                CREATE TABLE IF NOT EXISTS cross_repository_mappings (
                    id TEXT PRIMARY KEY,
                    application_commit TEXT NOT NULL,
                    automation_commit TEXT NOT NULL,
                    scenario_id TEXT NOT NULL,
                    scenario_name TEXT NOT NULL,
                    scenario_file TEXT NOT NULL,
                    mapping_type TEXT NOT NULL,
                    reason TEXT NOT NULL,
                    affected_features_json TEXT NOT NULL,
                    generation_timestamp TEXT NOT NULL,
                    active INTEGER NOT NULL DEFAULT 1,
                    UNIQUE(application_commit, automation_commit, scenario_id)
                );

                CREATE TABLE IF NOT EXISTS cross_repository_mapping_evidence (
                    id TEXT PRIMARY KEY,
                    mapping_id TEXT NOT NULL,
                    evidence_type TEXT NOT NULL,
                    evidence TEXT NOT NULL,
                    source_location TEXT,
                    target_location TEXT,
                    FOREIGN KEY(mapping_id) REFERENCES cross_repository_mappings(id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS semantic_analyses (
                    id TEXT PRIMARY KEY,
                    application_commit TEXT,
                    automation_commit TEXT,
                    baseline_commit TEXT,
                    provider TEXT,
                    model TEXT,
                    analysis_timestamp TEXT NOT NULL,
                    change_summary TEXT,
                    affected_features_json TEXT NOT NULL,
                    impacted_scenarios_json TEXT NOT NULL,
                    potentially_uncovered_json TEXT NOT NULL,
                    unresolved_impacts_json TEXT NOT NULL,
                    risk_level TEXT NOT NULL,
                    full_regression_recommended INTEGER NOT NULL,
                    analysis_status TEXT NOT NULL,
                    provider_errors_json TEXT NOT NULL,
                    token_usage_json TEXT,
                    context_truncated INTEGER NOT NULL
                );
                CREATE INDEX IF NOT EXISTS ix_semantic_application_commit
                    ON semantic_analyses(application_commit);

                CREATE TABLE IF NOT EXISTS test_selections (
                    id TEXT PRIMARY KEY,
                    application_commit TEXT,
                    automation_commit TEXT,
                    baseline_commit TEXT,
                    requested_mode TEXT NOT NULL,
                    effective_mode TEXT NOT NULL,
                    selected_scenario_ids_json TEXT NOT NULL,
                    excluded_scenario_ids_json TEXT NOT NULL,
                    selection_reasons_json TEXT NOT NULL,
                    fallback_reasons_json TEXT NOT NULL,
                    unresolved_impacts_json TEXT NOT NULL,
                    analysis_status TEXT NOT NULL,
                    selection_timestamp TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS ix_test_selection_application_commit
                    ON test_selections(application_commit);

                CREATE TABLE IF NOT EXISTS test_executions (
                    id TEXT PRIMARY KEY,
                    selection_id TEXT,
                    application_commit TEXT,
                    automation_commit TEXT,
                    baseline_commit TEXT,
                    requested_mode TEXT NOT NULL,
                    effective_mode TEXT NOT NULL,
                    execution_status TEXT NOT NULL,
                    start_time TEXT,
                    end_time TEXT,
                    duration_ms INTEGER,
                    selected_scenario_ids_json TEXT NOT NULL,
                    executed_scenario_ids_json TEXT NOT NULL,
                    passed_scenario_ids_json TEXT NOT NULL,
                    failed_scenario_ids_json TEXT NOT NULL,
                    error_scenario_ids_json TEXT NOT NULL,
                    skipped_scenario_ids_json TEXT NOT NULL,
                    not_selected_scenario_ids_json TEXT NOT NULL,
                    report_paths_json TEXT NOT NULL,
                    not_executed_scenario_ids_json TEXT NOT NULL DEFAULT '[]',
                    command_json TEXT NOT NULL DEFAULT '[]',
                    results_json TEXT NOT NULL DEFAULT '{}',
                    report_directory TEXT,
                    report_duration_ms INTEGER,
                    exit_code INTEGER,
                    failure_detail TEXT,
                    stdout TEXT,
                    stderr TEXT
                );
                CREATE INDEX IF NOT EXISTS ix_test_execution_selection
                    ON test_executions(selection_id);

                CREATE TABLE IF NOT EXISTS mapping_review_reports (
                    review_id TEXT PRIMARY KEY,
                    application_commit TEXT NOT NULL,
                    automation_commit TEXT NOT NULL,
                    generated_at TEXT NOT NULL,
                    report_json TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS mapping_approvals (
                    approval_id TEXT PRIMARY KEY,
                    review_id TEXT NOT NULL,
                    stable_scenario_id TEXT NOT NULL,
                    component_id TEXT NOT NULL,
                    reviewer TEXT NOT NULL,
                    approved_at TEXT NOT NULL,
                    application_commit TEXT NOT NULL,
                    automation_commit TEXT NOT NULL,
                    evidence_references_json TEXT NOT NULL,
                    FOREIGN KEY(review_id) REFERENCES mapping_review_reports(review_id)
                );
                CREATE INDEX IF NOT EXISTS ix_mapping_approval_target
                    ON mapping_approvals(stable_scenario_id, component_id);

                CREATE TABLE IF NOT EXISTS deployment_baselines (
                    environment TEXT NOT NULL,
                    application_identity TEXT NOT NULL,
                    commit_sha TEXT NOT NULL,
                    previous_commit_sha TEXT NOT NULL,
                    validated_execution_id TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY(environment, application_identity)
                );
                """
            )
            execution_columns = {
                row["name"]
                for row in connection.execute("PRAGMA table_info(test_executions)")
            }
            migrations = {
                "not_executed_scenario_ids_json": "TEXT NOT NULL DEFAULT '[]'",
                "command_json": "TEXT NOT NULL DEFAULT '[]'",
                "results_json": "TEXT NOT NULL DEFAULT '{}'",
                "report_directory": "TEXT",
                "report_duration_ms": "INTEGER",
                "exit_code": "INTEGER",
            }
            for column, definition in migrations.items():
                if column not in execution_columns:
                    connection.execute(
                        f"ALTER TABLE test_executions ADD COLUMN {column} {definition}"
                    )

    def get_deployment_baseline(
        self,
        environment: str,
        application_identity: str,
    ) -> dict | None:
        self.initialize()
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT environment, application_identity, commit_sha,
                       previous_commit_sha, validated_execution_id, updated_at
                FROM deployment_baselines
                WHERE environment = ? AND application_identity = ?
                """,
                (environment, application_identity),
            ).fetchone()
        return dict(row) if row else None

    def advance_deployment_baseline(
        self,
        environment: str,
        application_identity: str,
        expected_previous_commit: str,
        new_commit: str,
        execution_report: dict,
    ) -> dict:
        self.initialize()
        sha_pattern = re.compile(r"^[0-9a-fA-F]{40,64}$")
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}", environment):
            raise ValueError("Invalid deployment environment identifier.")
        if not application_identity.strip():
            raise ValueError("Application repository identity is required.")
        if not sha_pattern.fullmatch(expected_previous_commit or ""):
            raise ValueError("Expected previous baseline must be a full Git SHA.")
        if not sha_pattern.fullmatch(new_commit or ""):
            raise ValueError("New application baseline must be a full Git SHA.")
        if (
            execution_report.get("dry_run") is not False
            or execution_report.get("execution_status") != "COMPLETED"
            or execution_report.get("exit_code") != 0
            or execution_report.get("application_commit", "").lower()
            != new_commit.lower()
            or execution_report.get("baseline_commit", "").lower()
            != expected_previous_commit.lower()
        ):
            raise ValueError(
                "Baseline can advance only for a complete execution of the expected revision."
            )

        selected = execution_report.get("selected_scenario_ids")
        executed = execution_report.get("executed_scenario_ids")
        passed = execution_report.get("passed_scenario_ids")
        failed = execution_report.get("failed_scenario_ids")
        errors = execution_report.get("error_scenario_ids")
        skipped = execution_report.get("skipped_scenario_ids")
        not_executed = execution_report.get("not_executed_scenario_ids")
        if (
            not isinstance(selected, list)
            or not isinstance(executed, list)
            or not isinstance(passed, list)
            or not isinstance(failed, list)
            or not isinstance(errors, list)
            or not isinstance(skipped, list)
            or not isinstance(not_executed, list)
            or not all(
                isinstance(item, str)
                for values in (
                    selected,
                    executed,
                    passed,
                    failed,
                    errors,
                    skipped,
                    not_executed,
                )
                if isinstance(values, list)
                for item in values
            )
            or not selected
            or len(executed) != len(selected)
            or set(executed) != set(selected)
            or len(passed) != len(selected)
            or set(passed) != set(selected)
            or failed
            or errors
            or skipped
            or not_executed
        ):
            raise ValueError(
                "Baseline cannot advance after failed, partial, skipped, or unknown execution."
            )

        updated_at = datetime.now(timezone.utc).isoformat()
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            current = connection.execute(
                """
                SELECT commit_sha
                FROM deployment_baselines
                WHERE environment = ? AND application_identity = ?
                """,
                (environment, application_identity),
            ).fetchone()
            if current and current["commit_sha"].lower() != expected_previous_commit.lower():
                raise ValueError(
                    "Baseline update conflict: stored baseline changed since analysis."
                )
            connection.execute(
                """
                INSERT INTO deployment_baselines (
                    environment, application_identity, commit_sha,
                    previous_commit_sha, validated_execution_id, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(environment, application_identity) DO UPDATE SET
                    commit_sha = excluded.commit_sha,
                    previous_commit_sha = excluded.previous_commit_sha,
                    validated_execution_id = excluded.validated_execution_id,
                    updated_at = excluded.updated_at
                """,
                (
                    environment,
                    application_identity,
                    new_commit.lower(),
                    expected_previous_commit.lower(),
                    execution_report["execution_id"],
                    updated_at,
                ),
            )
        return {
            "environment": environment,
            "application_identity": application_identity,
            "commit_sha": new_commit.lower(),
            "previous_commit_sha": expected_previous_commit.lower(),
            "validated_execution_id": execution_report["execution_id"],
            "updated_at": updated_at,
        }

    def persist_mapping_review_report(self, report: dict) -> None:
        self.initialize()
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO mapping_review_reports (
                    review_id, application_commit, automation_commit,
                    generated_at, report_json
                ) VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(review_id) DO UPDATE SET
                    report_json = excluded.report_json
                """,
                (
                    report["review_id"],
                    report["application_commit"],
                    report["automation_commit"],
                    report["generated_at"],
                    json.dumps(report, ensure_ascii=False),
                ),
            )

    def persist_mapping_approval(self, report: dict, approval: dict) -> None:
        self.persist_mapping_review_report(report)
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO mapping_approvals (
                    approval_id, review_id, stable_scenario_id, component_id,
                    reviewer, approved_at, application_commit, automation_commit,
                    evidence_references_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(approval_id) DO NOTHING
                """,
                (
                    approval["approval_id"],
                    report["review_id"],
                    approval["stable_scenario_id"],
                    approval["component_id"],
                    approval["reviewer"],
                    approval["approved_at"],
                    approval["application_commit"],
                    approval["automation_commit"],
                    json.dumps(approval["evidence_references"]),
                ),
            )

    def persist_execution(self, report: dict) -> None:
        self.initialize()
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO test_executions (
                    id, selection_id, application_commit, automation_commit,
                    baseline_commit, requested_mode, effective_mode,
                    execution_status, start_time, end_time, duration_ms,
                    selected_scenario_ids_json, executed_scenario_ids_json,
                    passed_scenario_ids_json, failed_scenario_ids_json,
                    error_scenario_ids_json, skipped_scenario_ids_json,
                    not_selected_scenario_ids_json, report_paths_json,
                    not_executed_scenario_ids_json, command_json, results_json,
                    report_directory, report_duration_ms, exit_code,
                    failure_detail, stdout, stderr
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                          ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    execution_status = excluded.execution_status,
                    start_time = excluded.start_time,
                    end_time = excluded.end_time,
                    duration_ms = excluded.duration_ms,
                    selected_scenario_ids_json = excluded.selected_scenario_ids_json,
                    executed_scenario_ids_json = excluded.executed_scenario_ids_json,
                    passed_scenario_ids_json = excluded.passed_scenario_ids_json,
                    failed_scenario_ids_json = excluded.failed_scenario_ids_json,
                    error_scenario_ids_json = excluded.error_scenario_ids_json,
                    skipped_scenario_ids_json = excluded.skipped_scenario_ids_json,
                    not_selected_scenario_ids_json = excluded.not_selected_scenario_ids_json,
                    report_paths_json = excluded.report_paths_json,
                    not_executed_scenario_ids_json = excluded.not_executed_scenario_ids_json,
                    command_json = excluded.command_json,
                    results_json = excluded.results_json,
                    report_directory = excluded.report_directory,
                    report_duration_ms = excluded.report_duration_ms,
                    exit_code = excluded.exit_code,
                    failure_detail = excluded.failure_detail,
                    stdout = excluded.stdout,
                    stderr = excluded.stderr
                """,
                (
                    report["execution_id"],
                    report.get("selection_id"),
                    report.get("application_commit"),
                    report.get("automation_commit"),
                    report.get("baseline_commit"),
                    report["requested_mode"],
                    report["effective_mode"],
                    report["execution_status"],
                    report.get("start_time"),
                    report.get("end_time"),
                    report.get("duration_ms"),
                    json.dumps(report.get("selected_scenario_ids", [])),
                    json.dumps(report.get("executed_scenario_ids", [])),
                    json.dumps(report.get("passed_scenario_ids", [])),
                    json.dumps(report.get("failed_scenario_ids", [])),
                    json.dumps(report.get("error_scenario_ids", [])),
                    json.dumps(report.get("skipped_scenario_ids", [])),
                    json.dumps(report.get("not_selected_scenario_ids", [])),
                    json.dumps(report.get("report_paths", [])),
                    json.dumps(report.get("not_executed_scenario_ids", [])),
                    json.dumps(report.get("command", [])),
                    json.dumps(report, ensure_ascii=False),
                    report.get("report_directory"),
                    report.get("report_duration_ms"),
                    report.get("exit_code"),
                    report.get("failure_detail"),
                    report.get("stdout"),
                    report.get("stderr"),
                ),
            )

    def refresh(
        self,
        inventory: dict,
        tests: Iterable[DiscoveredTest],
    ) -> str:
        self.initialize()
        run_id = str(uuid.uuid4())
        test_values = list(tests)
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO inventory_runs
                    (id, repository, repository_commit, framework, discovery_timestamp)
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    inventory["repository"],
                    inventory["repository_commit"],
                    inventory["framework"],
                    inventory["discovery_timestamp"],
                ),
            )
            connection.execute("UPDATE test_inventory SET active = 0")

            for test in test_values:
                record_id = self._record_id(test)
                connection.execute(
                    """
                    INSERT INTO test_inventory (
                        id, run_id, test_id, test_name, test_file, framework,
                        description, feature, tags_json, referenced_page_objects_json,
                        referenced_apis_json, dependencies_json, fixtures_json,
                        execution_identifier, discovery_timestamp, repository_commit,
                        mapping_status, mapping_evidence_json, source_line,
                        parameterized, active
                    ) VALUES (
                        ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1
                    )
                    ON CONFLICT(id) DO UPDATE SET
                        run_id = excluded.run_id,
                        test_id = excluded.test_id,
                        test_name = excluded.test_name,
                        test_file = excluded.test_file,
                        framework = excluded.framework,
                        description = excluded.description,
                        feature = excluded.feature,
                        tags_json = excluded.tags_json,
                        referenced_page_objects_json = excluded.referenced_page_objects_json,
                        referenced_apis_json = excluded.referenced_apis_json,
                        dependencies_json = excluded.dependencies_json,
                        fixtures_json = excluded.fixtures_json,
                        execution_identifier = excluded.execution_identifier,
                        discovery_timestamp = excluded.discovery_timestamp,
                        repository_commit = excluded.repository_commit,
                        mapping_status = excluded.mapping_status,
                        mapping_evidence_json = excluded.mapping_evidence_json,
                        source_line = excluded.source_line,
                        parameterized = excluded.parameterized,
                        active = 1
                    """,
                    (
                        record_id,
                        run_id,
                        test.test_id,
                        test.test_name,
                        test.test_file,
                        test.framework,
                        test.description,
                        test.feature,
                        json.dumps(test.tags),
                        json.dumps(test.referenced_page_objects),
                        json.dumps(test.referenced_apis),
                        json.dumps(test.dependencies),
                        json.dumps(test.fixtures),
                        test.execution_identifier,
                        test.discovery_timestamp,
                        test.repository_commit,
                        test.mapping_status,
                        json.dumps([item.to_dict() for item in test.mapping_evidence]),
                        test.source_line,
                        1 if test.parameterized else 0,
                    ),
                )
                connection.execute(
                    "DELETE FROM test_mapping_evidence WHERE test_record_id = ?",
                    (record_id,),
                )
                for evidence in test.mapping_evidence:
                    connection.execute(
                        """
                        INSERT INTO test_mapping_evidence (
                            id, test_record_id, evidence_type, evidence,
                            source_file, source_line
                        ) VALUES (?, ?, ?, ?, ?, ?)
                        """,
                        (
                            str(uuid.uuid4()),
                            record_id,
                            evidence.evidence_type,
                            evidence.evidence,
                            evidence.source_file,
                            evidence.line,
                        ),
                    )
        return run_id

    def active_tests(self) -> list[dict]:
        with self._connect() as connection:
            rows = connection.execute(
                "SELECT * FROM test_inventory WHERE active = 1 "
                "ORDER BY test_file, source_line, test_name"
            ).fetchall()
        return [dict(row) for row in rows]

    def persist_selection(self, manifest: dict) -> None:
        self.initialize()
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO test_selections (
                    id, application_commit, automation_commit, baseline_commit,
                    requested_mode, effective_mode, selected_scenario_ids_json,
                    excluded_scenario_ids_json, selection_reasons_json,
                    fallback_reasons_json, unresolved_impacts_json,
                    analysis_status, selection_timestamp
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    application_commit = excluded.application_commit,
                    automation_commit = excluded.automation_commit,
                    baseline_commit = excluded.baseline_commit,
                    requested_mode = excluded.requested_mode,
                    effective_mode = excluded.effective_mode,
                    selected_scenario_ids_json = excluded.selected_scenario_ids_json,
                    excluded_scenario_ids_json = excluded.excluded_scenario_ids_json,
                    selection_reasons_json = excluded.selection_reasons_json,
                    fallback_reasons_json = excluded.fallback_reasons_json,
                    unresolved_impacts_json = excluded.unresolved_impacts_json,
                    analysis_status = excluded.analysis_status,
                    selection_timestamp = excluded.selection_timestamp
                """,
                (
                    manifest["selection_id"],
                    manifest.get("application_commit"),
                    manifest.get("automation_commit"),
                    manifest.get("baseline_commit"),
                    manifest["requested_mode"],
                    manifest["effective_mode"],
                    json.dumps(manifest["selected_scenarios"]),
                    json.dumps(manifest["excluded_scenarios"]),
                    json.dumps(manifest["selection_reasons"]),
                    json.dumps(manifest["fallback_reasons"]),
                    json.dumps(manifest["unresolved_impacts"]),
                    manifest["analysis_status"],
                    manifest["selection_timestamp"],
                ),
            )

    def persist_semantic_analysis(self, report: dict) -> None:
        self.initialize()
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO semantic_analyses (
                    id, application_commit, automation_commit, baseline_commit,
                    provider, model, analysis_timestamp, change_summary,
                    affected_features_json, impacted_scenarios_json,
                    potentially_uncovered_json, unresolved_impacts_json,
                    risk_level, full_regression_recommended, analysis_status,
                    provider_errors_json, token_usage_json, context_truncated
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    application_commit = excluded.application_commit,
                    automation_commit = excluded.automation_commit,
                    baseline_commit = excluded.baseline_commit,
                    provider = excluded.provider,
                    model = excluded.model,
                    analysis_timestamp = excluded.analysis_timestamp,
                    change_summary = excluded.change_summary,
                    affected_features_json = excluded.affected_features_json,
                    impacted_scenarios_json = excluded.impacted_scenarios_json,
                    potentially_uncovered_json = excluded.potentially_uncovered_json,
                    unresolved_impacts_json = excluded.unresolved_impacts_json,
                    risk_level = excluded.risk_level,
                    full_regression_recommended = excluded.full_regression_recommended,
                    analysis_status = excluded.analysis_status,
                    provider_errors_json = excluded.provider_errors_json,
                    token_usage_json = excluded.token_usage_json,
                    context_truncated = excluded.context_truncated
                """,
                (
                    report["analysis_id"],
                    report.get("application_commit"),
                    report.get("automation_commit"),
                    report.get("baseline_commit"),
                    report.get("provider"),
                    report.get("model"),
                    report["analysis_timestamp"],
                    report.get("change_summary"),
                    json.dumps(report.get("affected_features", [])),
                    json.dumps(report.get("impacted_scenarios", [])),
                    json.dumps(report.get("potentially_uncovered_behaviors", [])),
                    json.dumps(report.get("unresolved_impacts", [])),
                    report["risk_level"],
                    1 if report["full_regression_recommended"] else 0,
                    report["analysis_status"],
                    json.dumps(report.get("provider_errors", [])),
                    json.dumps(report.get("token_usage")) if report.get("token_usage") is not None else None,
                    1 if report["context_truncated"] else 0,
                ),
            )

    def persist_mapping_report(self, report: dict) -> None:
        self.initialize()
        application_commit = report["application_commit"]
        automation_commit = report["automation_commit"]
        with self._connect() as connection:
            connection.execute(
                "UPDATE application_components SET active = 0 "
                "WHERE application_commit = ?",
                (application_commit,),
            )
            for component in report["application_components"]:
                component_id = hashlib.sha256(
                    (
                        f"{application_commit}|{component['component_id']}"
                    ).encode("utf-8")
                ).hexdigest()
                connection.execute(
                    """
                    INSERT INTO application_components (
                        id, application_commit, name, component_type,
                        source_file, source_line, feature, evidence_json,
                        imports_json, routes_json, active
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1)
                    ON CONFLICT(id) DO UPDATE SET
                        application_commit = excluded.application_commit,
                        name = excluded.name,
                        component_type = excluded.component_type,
                        source_file = excluded.source_file,
                        source_line = excluded.source_line,
                        feature = excluded.feature,
                        evidence_json = excluded.evidence_json,
                        imports_json = excluded.imports_json,
                        routes_json = excluded.routes_json,
                        active = 1
                    """,
                    (
                        component_id,
                        application_commit,
                        component["name"],
                        component["component_type"],
                        component["file"],
                        component["line"],
                        component["feature"],
                        json.dumps(component["evidence"]),
                        json.dumps(component["imports"]),
                        json.dumps(component["routes"]),
                    ),
                )

            for edge in report["dependency_edges"]:
                edge_id = hashlib.sha256(
                    (
                        f"{application_commit}|{edge['from']}|{edge['to']}|"
                        f"{edge['dependency_type']}"
                    ).encode("utf-8")
                ).hexdigest()
                connection.execute(
                    """
                    INSERT INTO source_dependencies (
                        id, application_commit, from_component, to_component,
                        dependency_type, evidence
                    ) VALUES (?, ?, ?, ?, ?, ?)
                    ON CONFLICT(id) DO UPDATE SET
                        evidence = excluded.evidence
                    """,
                    (
                        edge_id,
                        application_commit,
                        edge["from"],
                        edge["to"],
                        edge["dependency_type"],
                        edge["evidence"],
                    ),
                )

            connection.execute(
                "UPDATE cross_repository_mappings SET active = 0 "
                "WHERE application_commit = ? AND automation_commit = ?",
                (application_commit, automation_commit),
            )
            for mapping in report["scenario_mappings"]:
                mapping_id = hashlib.sha256(
                    (
                        f"{application_commit}|{automation_commit}|"
                        f"{mapping['scenario_id']}"
                    ).encode("utf-8")
                ).hexdigest()
                connection.execute(
                    """
                    INSERT INTO cross_repository_mappings (
                        id, application_commit, automation_commit,
                        scenario_id, scenario_name, scenario_file,
                        mapping_type, reason, affected_features_json,
                        generation_timestamp, active
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1)
                    ON CONFLICT(id) DO UPDATE SET
                        scenario_name = excluded.scenario_name,
                        scenario_file = excluded.scenario_file,
                        mapping_type = excluded.mapping_type,
                        reason = excluded.reason,
                        affected_features_json = excluded.affected_features_json,
                        generation_timestamp = excluded.generation_timestamp,
                        active = 1
                    """,
                    (
                        mapping_id,
                        application_commit,
                        automation_commit,
                        mapping["scenario_id"],
                        mapping["scenario_name"],
                        mapping["scenario_file"],
                        mapping["mapping_type"],
                        mapping["reason"],
                        json.dumps(mapping["affected_features"]),
                        report["generation_timestamp"],
                    ),
                )
                connection.execute(
                    "DELETE FROM cross_repository_mapping_evidence "
                    "WHERE mapping_id = ?",
                    (mapping_id,),
                )
                for evidence in mapping["evidence"]:
                    connection.execute(
                        """
                        INSERT INTO cross_repository_mapping_evidence (
                            id, mapping_id, evidence_type, evidence,
                            source_location, target_location
                        ) VALUES (?, ?, ?, ?, ?, ?)
                        """,
                        (
                            str(uuid.uuid4()),
                            mapping_id,
                            evidence["type"],
                            evidence["detail"],
                            evidence.get("source"),
                            evidence.get("target"),
                        ),
                    )

    @staticmethod
    def _record_id(test: DiscoveredTest) -> str:
        source = (
            f"{test.framework}|{test.test_file}|{test.execution_identifier}"
        ).encode("utf-8")
        return hashlib_sha256(source)


def hashlib_sha256(value: bytes) -> str:
    import hashlib
    return hashlib.sha256(value).hexdigest()
