from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path

from ote.change_analysis.git_analyzer import GitChangeAnalyzer
from ote.errors import OTEError
from ote.test_discovery.discovery import TestDiscoveryEngine
from ote.knowledge_base.sqlite_store import SQLiteTestKnowledgeBase
from ote.application_features.discovery import ApplicationFeatureDiscovery
from ote.mapping.impact import ImpactMappingEngine
from ote.change_analysis.git_analyzer import GitChangeAnalyzer
from ote.llm.providers import LLMConfig
from ote.llm.analyzer import SemanticImpactAnalyzer
from ote.llm.context import SemanticContextBuilder
from ote.selection.engine import TestSelectionEngine
from ote.execution.orchestrator import ExecutionOrchestrator
from ote.mapping.verification import VerifiedMappingEngine
from ote.integration.inputs import IntegrationRequest
from ote.integration.orchestrator import OTEIntegrationOrchestrator
from ote.validation.controlled import run_controlled_validation
from ote.validation.shadow import build_shadow_validation_report


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ote",
        description="Optimal Test Execution - repository change analysis",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)
    analyze = subparsers.add_parser(
        "analyze-changes",
        help="Analyze source changes between two Git commits.",
    )
    analyze.add_argument("--repo", required=True, help="Path to an application Git repository.")
    analyze.add_argument("--base", required=True, help="Baseline commit SHA or revision.")
    analyze.add_argument("--head", required=True, help="Target commit SHA or revision.")
    analyze.add_argument("--output", help="Write JSON to this file instead of stdout.")
    analyze.add_argument(
        "--log-level",
        choices=["DEBUG", "INFO", "WARNING", "ERROR"],
        default="INFO",
    )
    discover = subparsers.add_parser(
        "discover-tests",
        help="Discover automation tests and persist a SQLite inventory.",
    )
    discover.add_argument("--repo", required=True, help="Path to an automation Git repository.")
    discover.add_argument("--output", help="Write test inventory JSON to this file.")
    discover.add_argument(
        "--database",
        default="ote-test-inventory.sqlite3",
        help="SQLite knowledge-base path (default: ote-test-inventory.sqlite3).",
    )
    discover.add_argument(
        "--log-level",
        choices=["DEBUG", "INFO", "WARNING", "ERROR"],
        default="INFO",
    )
    build = subparsers.add_parser(
        "build-mappings",
        help="Build application-to-automation scenario mappings.",
    )
    build.add_argument("--app-repo", required=True)
    build.add_argument("--automation-repo", required=True)
    build.add_argument("--output", help="Write mapping JSON to this file.")
    build.add_argument(
        "--database",
        default="ote-test-inventory.sqlite3",
        help="SQLite knowledge-base path.",
    )
    build.add_argument(
        "--log-level",
        choices=["DEBUG", "INFO", "WARNING", "ERROR"],
        default="INFO",
    )
    review = subparsers.add_parser(
        "review-mappings",
        help="Generate revision-pinned, evidence-checked mapping review and readiness report.",
    )
    review.add_argument("--app-repo", required=True)
    review.add_argument("--automation-repo", required=True)
    review.add_argument("--output")
    review.add_argument("--database", default="ote-test-inventory.sqlite3")
    review.add_argument(
        "--log-level",
        choices=["DEBUG", "INFO", "WARNING", "ERROR"],
        default="INFO",
    )
    approve = subparsers.add_parser(
        "approve-mapping",
        help="Record an authorized, revision-pinned manual mapping approval.",
    )
    approve.add_argument("--app-repo", required=True)
    approve.add_argument("--automation-repo", required=True)
    approve.add_argument("--review-report", required=True)
    approve.add_argument("--stable-scenario-id", required=True)
    approve.add_argument("--component-id", required=True)
    approve.add_argument("--reviewer", required=True)
    approve.add_argument(
        "--evidence-reference",
        action="append",
        required=True,
        help="Evidence reference from the review report; repeat for multiple references.",
    )
    approve.add_argument("--output")
    approve.add_argument("--database", default="ote-test-inventory.sqlite3")
    approve.add_argument(
        "--log-level",
        choices=["DEBUG", "INFO", "WARNING", "ERROR"],
        default="INFO",
    )
    impact = subparsers.add_parser(
        "analyze-impact",
        help="Analyze impacted scenarios for a baseline-to-head application change.",
    )
    impact.add_argument("--app-repo", required=True)
    impact.add_argument("--automation-repo", required=True)
    impact.add_argument("--base", required=True)
    impact.add_argument("--head", required=True)
    impact.add_argument("--output", help="Write impact JSON to this file.")
    impact.add_argument(
        "--database",
        default="ote-test-inventory.sqlite3",
        help="SQLite knowledge-base path.",
    )
    impact.add_argument(
        "--log-level",
        choices=["DEBUG", "INFO", "WARNING", "ERROR"],
        default="INFO",
    )
    semantic = subparsers.add_parser(
        "analyze-semantic-impact",
        help="Combine deterministic and optional LLM semantic impact analysis.",
    )
    semantic.add_argument("--app-repo", required=True)
    semantic.add_argument("--automation-repo", required=True)
    semantic.add_argument("--base", required=True)
    semantic.add_argument("--head", required=True)
    semantic.add_argument("--output")
    semantic.add_argument("--provider", choices=["azure-openai", "openai-compatible", "none"])
    semantic.add_argument("--model")
    semantic.add_argument("--dry-run", action="store_true")
    semantic.add_argument("--no-llm", action="store_true")
    semantic.add_argument(
        "--database",
        default="ote-test-inventory.sqlite3",
    )
    semantic.add_argument(
        "--log-level",
        choices=["DEBUG", "INFO", "WARNING", "ERROR"],
        default="INFO",
    )
    selection = subparsers.add_parser(
        "select-tests",
        help="Generate a safe test execution manifest without running tests.",
    )
    selection.add_argument("--app-repo", required=True)
    selection.add_argument("--automation-repo", required=True)
    selection.add_argument("--base", required=True)
    selection.add_argument("--head", required=True)
    selection.add_argument("--mode", choices=["OPTIMAL", "EXTENDED", "FULL"], default="OPTIMAL")
    selection.add_argument("--output")
    selection.add_argument("--database", default="ote-test-inventory.sqlite3")
    selection.add_argument("--no-llm", action="store_true")
    selection.add_argument("--dry-run", action="store_true")
    selection.add_argument(
        "--critical",
        action="append",
        default=[],
        help="Mandatory scenario execution identifier; repeat for multiple scenarios.",
    )
    selection.add_argument(
        "--critical-tag",
        action="append",
        default=[],
        help="Mandatory Cucumber tag such as @critical or critical.",
    )
    selection.add_argument(
        "--log-level",
        choices=["DEBUG", "INFO", "WARNING", "ERROR"],
        default="INFO",
    )
    execute = subparsers.add_parser(
        "execute-tests",
        help="Validate a selection manifest and plan or run existing automation tests.",
    )
    execute.add_argument("--manifest", required=True)
    execute.add_argument("--automation-repo", required=True)
    execute.add_argument(
        "--application-repo",
        "--app-repo",
        dest="application_repo",
        required=True,
        help="Application Git checkout whose HEAD and baseline must match the manifest.",
    )
    execute.add_argument(
        "--application-identity",
        help="Expected application Git origin identity for legacy manifests.",
    )
    execution_mode = execute.add_mutually_exclusive_group()
    execution_mode.add_argument(
        "--dry-run",
        action="store_true",
        help="Generate a plan only (the default).",
    )
    execution_mode.add_argument(
        "--execute",
        action="store_true",
        help="Explicitly run the generated Maven/Cucumber command.",
    )
    execute.add_argument("--timeout", type=float, default=1800)
    execute.add_argument("--output", help="Write the execution report to this JSON file.")
    execute.add_argument("--report-dir", help="Directory for execution artifacts.")
    execute.add_argument("--database", default="ote-test-inventory.sqlite3")
    execute.add_argument(
        "--shadow",
        action="store_true",
        help="Execute the full suite while retaining the manifest selection for comparison.",
    )
    execute.add_argument(
        "--log-level",
        choices=["DEBUG", "INFO", "WARNING", "ERROR"],
        default="INFO",
    )
    integrate = subparsers.add_parser(
        "run-pipeline",
        help="Run pinned cross-repository OTE analysis and dry-run or authorized execution.",
    )
    integrate.add_argument("--app-repo", required=True)
    integrate.add_argument("--app-url", required=True)
    integrate.add_argument("--app-commit", required=True)
    integrate.add_argument("--baseline-commit")
    integrate.add_argument("--automation-repo", required=True)
    integrate.add_argument("--automation-url", required=True)
    integrate.add_argument("--automation-commit", required=True)
    integrate.add_argument(
        "--environment",
        required=True,
        choices=["development", "staging", "production"],
    )
    integrate.add_argument(
        "--mode",
        choices=["OPTIMAL", "EXTENDED", "FULL", "SHADOW"],
        default="OPTIMAL",
    )
    pipeline_execution = integrate.add_mutually_exclusive_group()
    pipeline_execution.add_argument(
        "--dry-run",
        action="store_true",
        default=True,
        help="Generate all analysis and execution reports without running Maven (default).",
    )
    pipeline_execution.add_argument(
        "--execute",
        action="store_true",
        help="Run selected automation tests; also requires --authorize-execution.",
    )
    integrate.add_argument("--authorize-execution", action="store_true")
    integrate.add_argument("--authorize-production", action="store_true")
    integrate.add_argument("--enable-llm", action="store_true")
    integrate.add_argument("--update-baseline", action="store_true")
    integrate.add_argument("--authorize-email", action="store_true")
    integrate.add_argument("--deployment-id")
    integrate.add_argument("--deployment-url")
    integrate.add_argument("--execution-id")
    integrate.add_argument("--timeout", type=float, default=1800)
    integrate.add_argument("--report-dir", default="ote-reports")
    integrate.add_argument("--database", default="ote-test-inventory.sqlite3")
    integrate.add_argument(
        "--log-level",
        choices=["DEBUG", "INFO", "WARNING", "ERROR"],
        default="INFO",
    )
    validation = subparsers.add_parser(
        "validate-selection",
        help="Run synthetic controlled validation or plan a safe shadow comparison.",
    )
    validation.add_argument(
        "--mode",
        choices=["controlled", "shadow"],
        required=True,
    )
    validation.add_argument(
        "--dry-run",
        action="store_true",
        default=True,
        help="Never execute automation from this validation command (default).",
    )
    validation.add_argument("--manifest")
    validation.add_argument("--app-repo")
    validation.add_argument("--automation-repo")
    validation.add_argument(
        "--execution-report",
        help="Optional prior explicit SHADOW execution report to compare outcomes.",
    )
    validation.add_argument("--output")
    validation.add_argument(
        "--log-level",
        choices=["DEBUG", "INFO", "WARNING", "ERROR"],
        default="INFO",
    )
    return parser


def validate_report(report: dict) -> None:
    required = {
        "schema_version",
        "baseline_commit",
        "target_commit",
        "repository",
        "changed_files",
        "analysis_status",
        "warnings",
    }
    missing = required.difference(report)
    if missing:
        raise OTEError(
            "Generated change report failed validation; missing: "
            + ", ".join(sorted(missing))
        )
    if not isinstance(report["changed_files"], list):
        raise OTEError("Generated change report has a non-list changed_files field.")


def validate_inventory(inventory: dict) -> None:
    required = {
        "schema_version",
        "repository",
        "repository_commit",
        "framework",
        "discovery_timestamp",
        "test_count",
        "tests",
    }
    missing = required.difference(inventory)
    if missing:
        raise OTEError(
            "Generated test inventory failed validation; missing: "
            + ", ".join(sorted(missing))
        )
    if not isinstance(inventory["tests"], list):
        raise OTEError("Generated test inventory has a non-list tests field.")


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    logging.basicConfig(
        level=getattr(logging, args.log_level),
        format="%(levelname)s %(name)s: %(message)s",
    )
    logger = logging.getLogger("ote")

    try:
        if args.command == "analyze-changes":
            analyzer = GitChangeAnalyzer(args.repo)
            report = analyzer.analyze(args.base, args.head)
            validate_report(report)
            rendered = json.dumps(report, indent=2, ensure_ascii=False)

            if args.output:
                output = Path(args.output).expanduser().resolve()
                output.parent.mkdir(parents=True, exist_ok=True)
                output.write_text(rendered + "\n", encoding="utf-8")
                logger.info("Wrote change report to %s", output)
            else:
                sys.stdout.write(rendered + "\n")
            return 0
        if args.command == "discover-tests":
            engine = TestDiscoveryEngine(args.repo)
            inventory = engine.discover()
            validate_inventory(inventory)
            store = SQLiteTestKnowledgeBase(args.database)
            run_id = store.refresh(inventory, engine.last_tests)
            logger.info("Persisted test inventory run %s", run_id)
            rendered = json.dumps(inventory, indent=2, ensure_ascii=False)
            if args.output:
                output = Path(args.output).expanduser().resolve()
                output.parent.mkdir(parents=True, exist_ok=True)
                output.write_text(rendered + "\n", encoding="utf-8")
                logger.info("Wrote test inventory to %s", output)
            else:
                sys.stdout.write(rendered + "\n")
            return 0
        if args.command == "build-mappings":
            engine = ImpactMappingEngine(args.app_repo, args.automation_repo)
            report = engine.build_mappings()
            store = SQLiteTestKnowledgeBase(args.database)
            store.persist_mapping_report(report)
            rendered = json.dumps(report, indent=2, ensure_ascii=False)
            if args.output:
                output = Path(args.output).expanduser().resolve()
                output.parent.mkdir(parents=True, exist_ok=True)
                output.write_text(rendered + "\n", encoding="utf-8")
                logger.info("Wrote mapping report to %s", output)
            else:
                sys.stdout.write(rendered + "\n")
            return 0
        if args.command == "review-mappings":
            candidates = ImpactMappingEngine(
                args.app_repo, args.automation_repo
            ).build_mappings()
            report = VerifiedMappingEngine(
                args.app_repo, args.automation_repo
            ).build_review_report(candidates)
            store = SQLiteTestKnowledgeBase(args.database)
            store.persist_mapping_review_report(report)
            rendered = json.dumps(report, indent=2, ensure_ascii=False)
            if args.output:
                output = Path(args.output).expanduser().resolve()
                output.parent.mkdir(parents=True, exist_ok=True)
                output.write_text(rendered + "\n", encoding="utf-8")
                logger.info("Wrote mapping review report to %s", output)
            else:
                sys.stdout.write(rendered + "\n")
            return 0
        if args.command == "approve-mapping":
            try:
                review_report = json.loads(
                    Path(args.review_report).expanduser().resolve().read_text(
                        encoding="utf-8"
                    )
                )
            except (OSError, json.JSONDecodeError) as exc:
                raise OTEError(f"Could not load mapping review report: {exc}") from exc
            engine = VerifiedMappingEngine(
                args.app_repo, args.automation_repo
            )
            approval = engine.approve_mapping(
                review_report,
                args.stable_scenario_id,
                args.component_id,
                args.reviewer,
                args.evidence_reference,
            )
            store = SQLiteTestKnowledgeBase(args.database)
            store.persist_mapping_approval(review_report, approval)
            result = {"review_report": review_report, "approval": approval}
            rendered = json.dumps(result, indent=2, ensure_ascii=False)
            if args.output:
                output = Path(args.output).expanduser().resolve()
                output.parent.mkdir(parents=True, exist_ok=True)
                output.write_text(rendered + "\n", encoding="utf-8")
                logger.info("Wrote mapping approval to %s", output)
            else:
                sys.stdout.write(rendered + "\n")
            return 0
        if args.command == "analyze-impact":
            change_report = GitChangeAnalyzer(args.app_repo).analyze(
                args.base,
                args.head,
            )
            engine = ImpactMappingEngine(args.app_repo, args.automation_repo)
            report = engine.analyze_impact(change_report)
            mapping_report = engine.build_mappings()
            store = SQLiteTestKnowledgeBase(args.database)
            store.persist_mapping_report(mapping_report)
            rendered = json.dumps(report, indent=2, ensure_ascii=False)
            if args.output:
                output = Path(args.output).expanduser().resolve()
                output.parent.mkdir(parents=True, exist_ok=True)
                output.write_text(rendered + "\n", encoding="utf-8")
                logger.info("Wrote impact report to %s", output)
            else:
                sys.stdout.write(rendered + "\n")
            return 0
        if args.command == "analyze-semantic-impact":
            change_report = GitChangeAnalyzer(args.app_repo).analyze(
                args.base,
                args.head,
            )
            context = SemanticContextBuilder(
                args.app_repo,
                args.automation_repo,
            ).build(change_report)

            if args.dry_run:
                rendered = json.dumps(
                    {
                        "schema_version": "1.0",
                        "dry_run": True,
                        "llm_call": False,
                        "prepared_context": context,
                    },
                    indent=2,
                    ensure_ascii=False,
                )
                if args.output:
                    output = Path(args.output).expanduser().resolve()
                    output.parent.mkdir(parents=True, exist_ok=True)
                    output.write_text(rendered + "\n", encoding="utf-8")
                    logger.info("Wrote dry-run semantic context to %s", output)
                else:
                    sys.stdout.write(rendered + "\n")
                return 0

            llm_config = LLMConfig.from_environment(
                provider=args.provider,
                model=args.model,
            )
            analyzer = SemanticImpactAnalyzer(
                args.app_repo,
                args.automation_repo,
                llm_config=llm_config,
            )
            report = analyzer.analyze(
                change_report,
                no_llm=args.no_llm,
            )
            store = SQLiteTestKnowledgeBase(args.database)
            store.persist_semantic_analysis(report)
            rendered = json.dumps(report, indent=2, ensure_ascii=False)
            if args.output:
                output = Path(args.output).expanduser().resolve()
                output.parent.mkdir(parents=True, exist_ok=True)
                output.write_text(rendered + "\n", encoding="utf-8")
                logger.info("Wrote semantic impact report to %s", output)
            else:
                sys.stdout.write(rendered + "\n")
            return 0
        if args.command == "select-tests":
            change_report = GitChangeAnalyzer(args.app_repo).analyze(
                args.base,
                args.head,
            )
            inventory_engine = TestDiscoveryEngine(args.automation_repo)
            inventory = inventory_engine.discover()
            candidate_report = ImpactMappingEngine(
                args.app_repo,
                args.automation_repo,
            ).build_mappings()
            automation_root = Path(args.automation_repo).expanduser().resolve()
            candidate_projects = [
                automation_root,
                *(
                    path.parent
                    for path in automation_root.glob("*/pom.xml")
                    if path.is_file()
                ),
            ]
            has_cucumber_contract = any(
                (project / "pom.xml").is_file()
                and (
                    project
                    / "src"
                    / "test"
                    / "java"
                    / "testRunners"
                    / "TestRunner.java"
                ).is_file()
                and (
                    project
                    / "src"
                    / "test"
                    / "resources"
                    / "Config.properties"
                ).is_file()
                for project in candidate_projects
            )
            if has_cucumber_contract:
                review_report = VerifiedMappingEngine(
                    args.app_repo, args.automation_repo
                ).build_review_report(candidate_report)
                mapping_report = {
                    **review_report,
                    "scenario_mappings": [
                        {
                            "scenario_id": item["scenario_id"],
                            "scenario_name": item["scenario_name"],
                            "mapping_type": (
                                "DIRECT"
                                if item["classification"] == "DIRECT_VERIFIED"
                                else item["classification"]
                            ),
                            "evidence": item["evidence"],
                            "reason": item["verification_explanation"],
                        }
                        for item in review_report["proposed_mappings"]
                    ],
                    "unresolved_dependencies": [
                        *review_report["dependency_analysis"][
                            "unresolved_relationships"
                        ],
                        *review_report["dependency_analysis"][
                            "dynamic_dependencies"
                        ],
                        *review_report["unresolved_step_definitions"],
                    ],
                    "dependency_cycles": review_report["dependency_analysis"][
                        "cycles"
                    ],
                }
            else:
                # Unsupported automation contracts remain candidates only; they
                # cannot contribute verified evidence or justify exclusions.
                candidate_mappings = candidate_report.get("scenario_mappings", [])
                mapping_report = {
                    **candidate_report,
                    "scenario_mappings": [
                        {
                            **item,
                            "mapping_type": (
                                "INFERRED"
                                if item.get("mapping_type") == "DIRECT"
                                else item.get("mapping_type", "UNKNOWN")
                            ),
                        }
                        for item in candidate_mappings
                    ],
                    "optimal_readiness": {
                        "optimal_ready": False,
                        "blocking_reasons": [
                            "Automation repository does not expose a supported "
                            "Cucumber/Maven execution contract for mapping verification."
                        ],
                    },
                }

            semantic_report = None
            if not args.dry_run:
                semantic_report = SemanticImpactAnalyzer(
                    args.app_repo,
                    args.automation_repo,
                ).analyze(
                    change_report,
                    no_llm=args.no_llm or True,
                )

            selector = TestSelectionEngine(
                args.app_repo,
                args.automation_repo,
                mandatory_scenario_ids=args.critical,
                critical_tags=args.critical_tag,
            )
            manifest = selector.select(
                change_report,
                inventory,
                mapping_report,
                semantic_report,
                requested_mode=args.mode,
            )

            if not args.dry_run:
                store = SQLiteTestKnowledgeBase(args.database)
                store.persist_selection(manifest)

            rendered = json.dumps(manifest, indent=2, ensure_ascii=False)
            if args.output:
                output = Path(args.output).expanduser().resolve()
                output.parent.mkdir(parents=True, exist_ok=True)
                output.write_text(rendered + "\n", encoding="utf-8")
                logger.info("Wrote test selection manifest to %s", output)
            else:
                sys.stdout.write(rendered + "\n")
            return 0
        if args.command == "execute-tests":
            orchestrator = ExecutionOrchestrator(
                args.automation_repo,
                application_repository=args.application_repo,
                application_identity=args.application_identity,
            )
            if args.execute:
                report = orchestrator.execute(
                    args.manifest,
                    timeout_seconds=args.timeout,
                    report_dir=args.report_dir,
                    shadow=args.shadow,
                )
            else:
                report = orchestrator.plan(args.manifest, shadow=args.shadow)
                report["dry_run"] = True
                if args.report_dir:
                    report["report_directory"] = str(
                        Path(args.report_dir).expanduser().resolve()
                    )
            if args.execute:
                report["dry_run"] = False

            output_path = (
                Path(args.output).expanduser().resolve()
                if args.output
                else Path(args.report_dir).expanduser().resolve() / "execution-report.json"
                if args.report_dir
                else None
            )
            if output_path:
                report["ote_report_path"] = str(output_path)
                output_path.parent.mkdir(parents=True, exist_ok=True)
            SQLiteTestKnowledgeBase(args.database).persist_execution(report)
            rendered = json.dumps(report, indent=2, ensure_ascii=False)
            if output_path:
                output_path.write_text(rendered + "\n", encoding="utf-8")
                logger.info("Wrote execution report to %s", output_path)
            else:
                sys.stdout.write(rendered + "\n")
            return 0 if report["execution_status"] in {
                "NOT_EXECUTED",
                "NO_TESTS_SELECTED",
                "COMPLETED",
            } else 1
        if args.command == "run-pipeline":
            request = IntegrationRequest(
                application_repository=Path(args.app_repo).expanduser().resolve(),
                application_repository_url=args.app_url,
                application_commit=args.app_commit,
                baseline_commit=args.baseline_commit,
                automation_repository=Path(
                    args.automation_repo
                ).expanduser().resolve(),
                automation_repository_url=args.automation_url,
                automation_commit=args.automation_commit,
                deployment_environment=args.environment,
                requested_mode=args.mode,
                execute=args.execute,
                authorize_execution=args.authorize_execution,
                authorize_production=args.authorize_production,
                enable_llm=args.enable_llm,
                update_baseline=args.update_baseline,
                authorize_email=args.authorize_email,
                deployment_id=args.deployment_id,
                deployment_url=args.deployment_url,
                execution_id=args.execution_id,
                timeout_seconds=args.timeout,
                report_directory=Path(args.report_dir),
                database=Path(args.database),
            )
            report = OTEIntegrationOrchestrator(request).run()
            logger.info(
                "Wrote OTE integration report to %s",
                report["reports"]["integration_report"],
            )
            return (
                0
                if report["summary"]["execution_status"]
                in {"NOT_EXECUTED", "NO_TESTS_SELECTED", "COMPLETED"}
                and report["baseline_update"]["status"] != "failed"
                and report["email_notification"]["status"] != "failed"
                else 1
            )
        if args.command == "validate-selection":
            if args.mode == "controlled":
                report = run_controlled_validation()
            else:
                if not args.manifest or not args.app_repo or not args.automation_repo:
                    raise OTEError(
                        "Shadow planning requires --manifest, --app-repo, and "
                        "--automation-repo."
                    )
                orchestrator = ExecutionOrchestrator(
                    args.automation_repo,
                    application_repository=args.app_repo,
                )
                manifest = orchestrator.load_manifest(args.manifest)
                plan = orchestrator.plan(args.manifest, shadow=True)
                prior_report = None
                if args.execution_report:
                    try:
                        prior_report = json.loads(
                            Path(args.execution_report)
                            .expanduser()
                            .resolve()
                            .read_text(encoding="utf-8")
                        )
                    except (OSError, json.JSONDecodeError) as exc:
                        raise OTEError(
                            f"Could not load shadow execution report: {exc}"
                        ) from exc
                report = build_shadow_validation_report(
                    manifest,
                    plan,
                    prior_report,
                )
            rendered = json.dumps(report, indent=2, ensure_ascii=False)
            if args.output:
                output = Path(args.output).expanduser().resolve()
                output.parent.mkdir(parents=True, exist_ok=True)
                output.write_text(rendered + "\n", encoding="utf-8")
                logger.info("Wrote selection validation report to %s", output)
            else:
                sys.stdout.write(rendered + "\n")
            return 0
    except OTEError as exc:
        logger.error("%s", exc)
        return 2
    except (OSError, ValueError) as exc:
        logger.error("Unexpected I/O or validation failure: %s", exc)
        return 3
    except Exception as exc:
        logger.error("Unhandled analysis failure: %s", exc)
        return 4


if __name__ == "__main__":
    raise SystemExit(main())
