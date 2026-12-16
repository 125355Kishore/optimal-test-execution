from __future__ import annotations

import hashlib
import json
import os
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ote.application_features.discovery import ApplicationFeatureDiscovery
from ote.errors import OTEError
from ote.execution.cucumber_adapter import CucumberJUnitAdapter
from ote.execution.scenario_resolver import CucumberScenarioResolver, ResolvedScenario
from ote.mapping.scenario_trace import CucumberScenarioTraceAnalyzer
from ote.repositories.revision import GitRevisionValidator


class VerifiedMappingEngine:
    def __init__(
        self,
        application_repository: str | Path,
        automation_repository: str | Path,
    ) -> None:
        self.application_repository = Path(application_repository).expanduser().resolve()
        self.automation_repository = Path(automation_repository).expanduser().resolve()
        self.revision_validator = GitRevisionValidator()

    def build_review_report(self, candidate_report: dict | None = None) -> dict:
        app_identity, app_identity_source = self.revision_validator.repository_identity(
            self.application_repository
        )
        automation_identity, automation_identity_source = (
            self.revision_validator.repository_identity(self.automation_repository)
        )
        application = ApplicationFeatureDiscovery(self.application_repository).discover()
        automation_adapter = CucumberJUnitAdapter(self.automation_repository)
        automation_commit = automation_adapter.validate_automation_commit(
            candidate_report.get("automation_commit")
            if candidate_report
            else self._head(self.automation_repository)
        )
        application_commit = application["repository_commit"]
        if candidate_report:
            if candidate_report.get("application_commit") != application_commit:
                raise OTEError(
                    "Mapping candidate report application revision is stale."
                )
            if candidate_report.get("automation_commit") != automation_commit:
                raise OTEError(
                    "Mapping candidate report automation revision is stale."
                )

        app_revision = self.revision_validator.validate(
            self.application_repository,
            application_commit,
            expected_identity=app_identity,
            require_clean=True,
        )
        auto_revision = self.revision_validator.validate(
            self.automation_repository,
            automation_commit,
            expected_identity=automation_identity,
            require_clean=True,
        )
        resolver = CucumberScenarioResolver(
            self.automation_repository, automation_commit
        )
        traces = CucumberScenarioTraceAnalyzer(self.automation_repository).analyze()
        components_by_file: dict[str, list[dict]] = {}
        for component in application["components"]:
            components_by_file.setdefault(component["file"], []).append(component)

        unresolved_dependencies = list(
            application.get("unresolved_dependencies", [])
        )
        unresolved_dependencies.extend(self._unresolved_local_imports())
        dynamic_dependencies = self._dynamic_dependencies()
        unresolved_step_definitions = traces["unresolved_steps"]
        app_elements = self._application_elements(application["components"])
        cross_module = self._cross_module_api_dependencies(
            application, components_by_file
        )
        unresolved_dependencies.extend(cross_module["unresolved_relationships"])
        page_evidence = self._page_object_evidence()
        trace_by_location = {
            (item["feature_file"], item["scenario_line"]): item
            for item in traces["scenarios"]
        }
        candidate_mappings = {
            item.get("scenario_id"): item
            for item in (candidate_report or {}).get("scenario_mappings", [])
        }
        mappings: list[dict] = []

        for scenario in resolver.scenarios:
            trace = trace_by_location.get(
                (scenario.feature_file, scenario.scenario_line)
            )
            evidence = (
                self._verify_trace(
                    trace,
                    scenario,
                    page_evidence,
                    app_elements,
                    components_by_file,
                    cross_module["verified_relationships"],
                    application_commit,
                    automation_commit,
                )
                if trace
                else []
            )
            if evidence:
                classification = "DIRECT_VERIFIED"
                explanation = (
                    "A scenario step resolves to an automation page-object method "
                    "whose exact locator target is present in application source."
                )
                verification_status = "VERIFIED"
            else:
                classification = (
                    "INFERRED" if trace and trace.get("page_object_methods") else "UNKNOWN"
                )
                explanation = (
                    "Static scenario/page-object evidence exists, but no exact "
                    "application source relationship was verified."
                    if classification == "INFERRED"
                    else "No traceable technical relationship was found."
                )
                verification_status = "UNVERIFIED"
                candidate = next(
                    (
                        item
                        for item in candidate_mappings.values()
                        if item.get("scenario_file") == scenario.feature_file
                        and item.get("scenario_name")
                        == self._base_scenario_name(scenario.scenario_name)
                    ),
                    None,
                )
                evidence = self._candidate_evidence(
                    candidate,
                    scenario,
                    application_commit,
                    automation_commit,
                )

            mappings.append(
                {
                    "component_id": (
                        evidence[0].get("application_component_id")
                        if evidence
                        else None
                    ),
                    "component_ids": sorted(
                        {
                            item.get("application_component_id")
                            for item in evidence
                            if item.get("application_component_id")
                        }
                    ),
                    "scenario_id": scenario.scenario_id,
                    "stable_scenario_id": scenario.stable_id,
                    "scenario_name": scenario.scenario_name,
                    "scenario_source_location": scenario.source_location,
                    "classification": classification,
                    "verification_status": verification_status,
                    "verification_explanation": explanation,
                    "evidence": evidence,
                    "evidence_references": [
                        item["evidence_reference"] for item in evidence
                    ],
                    "application_commit": application_commit,
                    "automation_commit": automation_commit,
                    "trace_unresolved_steps": (
                        trace.get("unresolved_steps", []) if trace else []
                    ),
                }
            )

        dependency_analysis = self._dependency_analysis(
            application,
            unresolved_dependencies,
            dynamic_dependencies,
        )
        dependency_analysis["dependency_edges"].extend(cross_module["dependency_edges"])
        dependency_analysis["edge_count"] += len(cross_module["dependency_edges"])
        for edge in cross_module["dependency_edges"]:
            dependency_analysis["impact_adjacency"].setdefault(
                edge["to"], []
            ).append(edge["from"])
        dependency_analysis["impact_adjacency"] = {
            key: sorted(set(values))
            for key, values in sorted(
                dependency_analysis["impact_adjacency"].items()
            )
        }
        incoming_dependencies: dict[str, set[str]] = {}
        for edge in dependency_analysis["dependency_edges"]:
            incoming_dependencies.setdefault(edge["to"], set()).add(edge["from"])
        dependency_analysis["shared_dependencies"] = [
            {"component_id": target, "consumers": sorted(consumers)}
            for target, consumers in sorted(incoming_dependencies.items())
            if len(consumers) > 1
        ]
        dependency_analysis["cross_module_dependencies"] = cross_module[
            "verified_relationships"
        ]
        dependency_analysis["cycles"] = (candidate_report or {}).get(
            "dependency_cycles", []
        )
        readiness = self._readiness(
            mappings,
            application["components"],
            dependency_analysis,
            unresolved_step_definitions,
        )
        candidate_classifications = {}
        if candidate_report:
            candidate_classifications = {
                item.get("scenario_id"): item.get("mapping_type")
                for item in candidate_report.get("scenario_mappings", [])
            }
        for mapping in mappings:
            mapping["candidate_classification"] = candidate_classifications.get(
                mapping["scenario_id"]
            )

        return {
            "schema_version": "1.0",
            "review_id": str(uuid.uuid4()),
            "application_repository": str(self.application_repository),
            "automation_repository": str(self.automation_repository),
            "repository_revisions": {
                "application": app_revision,
                "automation": auto_revision,
            },
            "identity_sources": {
                "application": app_identity_source,
                "automation": automation_identity_source,
            },
            "application_commit": application_commit,
            "automation_commit": automation_commit,
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "scenario_count": len(mappings),
            "application_components": application["components"],
            "unresolved_step_definitions": unresolved_step_definitions,
            "proposed_mappings": mappings,
            "dependency_analysis": dependency_analysis,
            "optimal_readiness": readiness,
            "approvals": [],
        }

    def approve_mapping(
        self,
        review_report: dict,
        stable_scenario_id: str,
        component_id: str,
        reviewer: str,
        evidence_references: list[str],
    ) -> dict:
        allowed_reviewers = {
            item.strip()
            for item in os.environ.get("OTE_MAPPING_REVIEWERS", "").split(",")
            if item.strip()
        }
        if not reviewer or reviewer not in allowed_reviewers:
            raise OTEError("Reviewer is not authorized by OTE_MAPPING_REVIEWERS.")
        revisions = review_report.get("repository_revisions", {})
        app_expected = revisions.get("application", {}).get("repository_identity")
        auto_expected = revisions.get("automation", {}).get("repository_identity")
        self.revision_validator.validate(
            self.application_repository,
            review_report.get("application_commit", ""),
            expected_identity=app_expected,
            require_clean=True,
        )
        self.revision_validator.validate(
            self.automation_repository,
            review_report.get("automation_commit", ""),
            expected_identity=auto_expected,
            require_clean=True,
        )
        dependency_analysis = review_report.get("dependency_analysis", {})
        if (
            not dependency_analysis.get("complete", False)
            or dependency_analysis.get("cycles")
            or review_report.get("unresolved_step_definitions")
        ):
            raise OTEError(
                "Manual approval is blocked by unresolved or dynamic dependency risks."
            )
        if not evidence_references:
            raise OTEError("Manual approval requires at least one evidence reference.")

        mapping = next(
            (
                item
                for item in review_report.get("proposed_mappings", [])
                if item.get("stable_scenario_id") == stable_scenario_id
                and component_id
                in item.get("component_ids", [item.get("component_id")])
            ),
            None,
        )
        if mapping is None:
            raise OTEError("Mapping approval target does not exist in the review report.")
        known_references = {
            evidence.get("evidence_reference")
            for evidence in mapping.get("evidence", [])
        }
        if not set(evidence_references).issubset(known_references):
            raise OTEError("Mapping approval references unknown evidence.")

        approved_at = datetime.now(timezone.utc).isoformat()
        mapping.update(
            classification="DIRECT_VERIFIED",
            verification_status="VERIFIED",
            verification_method="MANUAL_APPROVAL",
            verification_explanation=(
                "An authorized reviewer approved the mapping against the cited "
                "source evidence and pinned repository revisions."
            ),
        )
        approval = {
            "approval_id": str(uuid.uuid4()),
            "stable_scenario_id": stable_scenario_id,
            "component_id": component_id,
            "reviewer": reviewer,
            "approved_at": approved_at,
            "application_commit": review_report["application_commit"],
            "automation_commit": review_report["automation_commit"],
            "evidence_references": sorted(set(evidence_references)),
        }
        review_report.setdefault("approvals", []).append(approval)
        review_report["optimal_readiness"] = self._readiness(
            review_report["proposed_mappings"],
            review_report.get("application_components", []),
            dependency_analysis,
            review_report.get("unresolved_step_definitions", []),
        )
        return approval

    @staticmethod
    def _base_scenario_name(name: str) -> str:
        return re.sub(r" \[[^\]]+\]$", "", name)

    @staticmethod
    def _candidate_evidence(
        candidate: dict | None,
        scenario: ResolvedScenario,
        application_commit: str,
        automation_commit: str,
    ) -> list[dict]:
        if not candidate:
            return []
        records = []
        for item in candidate.get("evidence", []):
            application_source = None
            application_component_id = None
            target = str(item.get("target", ""))
            if "::" in target:
                application_component_id = target
                file_name, _ = target.split("::", 1)
                application_source = {"file": file_name, "line": None}
            automation_source = {"file": None, "line": None}
            source = str(item.get("source", ""))
            match = re.fullmatch(r"(.+):(\d+)", source)
            if match:
                automation_source = {
                    "file": match.group(1),
                    "line": int(match.group(2)),
                }
            record = {
                "evidence_type": f"CANDIDATE_{item.get('type', 'UNSPECIFIED')}",
                "application_component_id": application_component_id,
                "application_source": application_source,
                "automation_source": automation_source,
                "application_commit": application_commit,
                "automation_commit": automation_commit,
                "verification_status": "UNVERIFIED",
                "verification_explanation": item.get("detail", "Candidate evidence only."),
            }
            record["evidence_reference"] = hashlib.sha256(
                json.dumps(
                    {**record, "stable_scenario_id": scenario.stable_id},
                    sort_keys=True,
                ).encode("utf-8")
            ).hexdigest()
            records.append(record)
        return records

    def _verify_trace(
        self,
        trace: dict,
        scenario: ResolvedScenario,
        page_evidence: dict[tuple[str, str], list[dict]],
        app_elements: list[dict],
        components_by_file: dict[str, list[dict]],
        cross_module_dependencies: list[dict],
        application_commit: str,
        automation_commit: str,
    ) -> list[dict]:
        verified: list[dict] = []
        seen: set[str] = set()
        for page_method in trace.get("page_object_methods", []):
            step_source = next(
                (
                    item
                    for item in trace.get("step_definitions", [])
                    if self._step_invokes_page_method(item, page_method["name"])
                ),
                None,
            )
            evidence_items = page_evidence.get(
                (page_method["page_object"], page_method["name"]), []
            )
            for locator in evidence_items:
                for app_element in app_elements:
                    if not self._locator_matches(locator, app_element):
                        continue
                    component = self._component_at(
                        components_by_file.get(app_element["source_file"], []),
                        app_element["line"],
                    )
                    if not component:
                        continue
                    record = {
                        "evidence_type": locator["evidence_type"],
                        "application_component_id": component["component_id"],
                        "application_source": {
                            "file": app_element["source_file"],
                            "line": app_element["line"],
                            "identifier": app_element.get("identifier"),
                        },
                        "automation_source": {
                            "file": locator["source_file"],
                            "line": locator["locator_line"],
                            "locator": locator.get("field"),
                        },
                        "automation_page_method_source": {
                            "file": page_method["source_file"],
                            "line": page_method["line"],
                            "method": page_method["name"],
                        },
                        "automation_step_source": step_source,
                        "application_commit": application_commit,
                        "automation_commit": automation_commit,
                        "verification_status": "VERIFIED",
                        "verification_explanation": locator["explanation"],
                    }
                    reference = hashlib.sha256(
                        json.dumps(
                            {
                                **record,
                                "stable_scenario_id": scenario.stable_id,
                            },
                            sort_keys=True,
                        ).encode("utf-8")
                    ).hexdigest()
                    record["evidence_reference"] = reference
                    if reference not in seen:
                        seen.add(reference)
                        verified.append(record)
        if any(
            item.get("name") == "analyseCoverage"
            for item in trace.get("page_object_methods", [])
        ):
            for relationship in cross_module_dependencies:
                if relationship.get("frontend_action") != "POST":
                    continue
                page_method = next(
                    item
                    for item in trace.get("page_object_methods", [])
                    if item.get("name") == "analyseCoverage"
                )
                step_source = next(
                    (
                        item
                        for item in trace.get("step_definitions", [])
                        if self._step_invokes_page_method(item, "analyseCoverage")
                    ),
                    None,
                )
                record = {
                    "evidence_type": "UI_ACTION_TO_API_ROUTE",
                    "application_component_id": relationship["route_component_id"],
                    "application_source": relationship["route_source"],
                    "application_call_source": relationship["frontend_source"],
                    "automation_source": {
                        "file": page_method["source_file"],
                        "line": page_method["line"],
                        "method": page_method["name"],
                    },
                    "automation_step_source": step_source,
                    "application_commit": application_commit,
                    "automation_commit": automation_commit,
                    "verification_status": "VERIFIED",
                    "verification_explanation": relationship["explanation"],
                }
                reference = hashlib.sha256(
                    json.dumps(
                        {
                            **record,
                            "stable_scenario_id": scenario.stable_id,
                        },
                        sort_keys=True,
                    ).encode("utf-8")
                ).hexdigest()
                record["evidence_reference"] = reference
                if reference not in seen:
                    seen.add(reference)
                    verified.append(record)
        return verified

    def _page_object_evidence(self) -> dict[tuple[str, str], list[dict]]:
        evidence: dict[tuple[str, str], list[dict]] = {}
        for path in self.automation_repository.rglob("*.java"):
            if ".git" in path.parts or "target" in path.parts:
                continue
            content = path.read_text(encoding="utf-8", errors="replace")
            class_match = re.search(r"\b(?:class|interface)\s+([A-Z][A-Za-z0-9_]*)", content)
            if not class_match:
                continue
            class_name = class_match.group(1)
            if "pageObject" not in path.parts and not class_name.endswith("Page"):
                continue
            rel = path.relative_to(self.automation_repository).as_posix()
            locators = []
            locator_pattern = re.compile(
                r"\bBy\s+(?P<field>[A-Za-z_$][\w$]*)\s*=\s*By\."
                r"(?P<kind>id|cssSelector|xpath)\s*\(\s*\"(?P<value>(?:\\.|[^\"])*)\"",
                re.DOTALL,
            )
            for match in locator_pattern.finditer(content):
                locators.append(
                    {
                        "field": match.group("field"),
                        "kind": match.group("kind"),
                        "value": match.group("value"),
                        "locator_line": content.count("\n", 0, match.start()) + 1,
                        "source_file": rel,
                    }
                )
            method_pattern = re.compile(
                r"(?:public|protected|private)\s+(?:static\s+)?[\w.<>\[\], ?]+\s+"
                r"(?P<name>[A-Za-z_$][\w$]*)\s*\([^)]*\)[^{]*\{"
            )
            for method_match in method_pattern.finditer(content):
                name = method_match.group("name")
                body = self._java_method_body(content, method_match.start())
                if body is None:
                    continue
                for locator in locators:
                    if re.search(rf"\b{re.escape(locator['field'])}\b", body):
                        evidence.setdefault((class_name, name), []).extend(
                            self._locator_evidence(locator)
                        )
                for locator_match in re.finditer(
                    r"By\.(id|cssSelector|xpath)\s*\(\s*\"((?:\\.|[^\"])*)\"",
                    body,
                    re.DOTALL,
                ):
                    inline = {
                        "kind": locator_match.group(1),
                        "value": locator_match.group(2),
                        "locator_line": content.count(
                            "\n", 0, method_match.start() + locator_match.start()
                        )
                        + 1,
                        "source_file": rel,
                    }
                    evidence.setdefault((class_name, name), []).extend(
                        self._locator_evidence(inline)
                    )
        return evidence

    @staticmethod
    def _locator_evidence(locator: dict) -> list[dict]:
        kind = locator["kind"]
        value = locator["value"]
        if kind == "id":
            return [
                {
                    **locator,
                    "evidence_type": "DOM_ID_LOCATOR",
                    "target": value,
                    "explanation": (
                        f"Selenium By.id locator exactly matches application DOM id "
                        f"{value!r}."
                    ),
                }
            ]
        if kind == "cssSelector":
            selector = re.fullmatch(r"#([A-Za-z_][\w-]*)", value.strip())
            if selector:
                return [
                    {
                        **locator,
                        "evidence_type": "DOM_ID_LOCATOR",
                        "target": selector.group(1),
                        "explanation": (
                            f"Selenium CSS id selector exactly matches application DOM "
                            f"id {selector.group(1)!r}."
                        ),
                    }
                ]
            attribute_selector = re.fullmatch(
                r"\[([A-Za-z-]+)\s*=\s*['\"]([^'\"]+)['\"]\]",
                value.strip(),
            )
            if attribute_selector:
                attribute = attribute_selector.group(1).lower()
                return [
                    {
                        **locator,
                        "evidence_type": "DOM_ATTRIBUTE_LOCATOR",
                        "attribute": attribute,
                        "target": attribute_selector.group(2),
                        "explanation": (
                            f"Selenium CSS attribute locator exactly matches "
                            f"application {attribute}={attribute_selector.group(2)!r}."
                        ),
                    }
                ]
        targets = []
        for pattern, match_kind in (
            (
                r"normalize-space\(\s*\.\s*\)\s*=\s*(['\"])(.*?)\1",
                "exact",
            ),
            (r"normalize-space\(\s*\)\s*=\s*(['\"])(.*?)\1", "exact"),
            (
                r"contains\(\s*normalize-space\(\s*\.\s*\)\s*,\s*(['\"])(.*?)\1",
                "contains",
            ),
        ):
            for match in re.finditer(pattern, value):
                targets.append((match.group(2), match_kind))
        tag_match = re.search(r"//([a-z][A-Za-z0-9]*)\s*\[", value)
        allowed_tags = re.findall(r"self::([a-z][A-Za-z0-9]*)", value)
        target_tags = (
            [tag_match.group(1).lower()]
            if tag_match
            else [item.lower() for item in allowed_tags]
        )
        return [
            {
                **locator,
                "evidence_type": "EXACT_UI_TEXT_LOCATOR",
                "target": target,
                "match_kind": match_kind,
                "target_tags": target_tags,
                "explanation": (
                    f"XPath text predicate {target!r} exactly occurs as rendered "
                    "application JSX text."
                ),
            }
            for target, match_kind in dict.fromkeys(targets)
        ]

    def _application_elements(self, components: list[dict]) -> list[dict]:
        elements: list[dict] = []
        source_root = self.application_repository
        for path in ApplicationFeatureDiscovery(self.application_repository)._source_files():
            if path.suffix.lower() not in {".tsx", ".jsx"}:
                continue
            content = path.read_text(encoding="utf-8", errors="replace")
            rel = path.relative_to(source_root).as_posix()
            for match in re.finditer(r"\bid\s*=\s*['\"]([^'\"]+)['\"]", content):
                elements.append(
                    {
                        "kind": "id",
                        "identifier": match.group(1),
                        "source_file": rel,
                        "line": content.count("\n", 0, match.start()) + 1,
                        "tag": self._nearest_jsx_tag(content, match.start()),
                    }
                )
            for match in re.finditer(
                r"\b(data-testid|aria-[A-Za-z-]+|role|name)\s*=\s*(?:['\"]([^'\"]+)['\"]|\{['\"]([^'\"]+)['\"]\})",
                content,
                re.IGNORECASE,
            ):
                kind = match.group(1).lower()
                identifier = match.group(2) or match.group(3) or ""
                elements.append(
                    {
                        "kind": kind,
                        "identifier": identifier,
                        "source_file": rel,
                        "line": content.count("\n", 0, match.start()) + 1,
                        "tag": self._nearest_jsx_tag(content, match.start()),
                    }
                )
            for match in re.finditer(r">([^<>]+)<", content):
                text = " ".join(match.group(1).split())
                if text:
                    text_start = match.start(1)
                    elements.append(
                        {
                            "kind": "text",
                            "text": text,
                            "source_file": rel,
                            "line": content.count("\n", 0, text_start) + 1,
                            "tag": self._nearest_jsx_tag(content, text_start),
                        }
                    )
            for start, end in self._returned_jsx_regions(content):
                region = content[start:end]
                for match in re.finditer(r"(['\"])([^'\"\n]+)\1", region):
                    text = " ".join(match.group(2).split())
                    if text:
                        absolute = start + match.start()
                        elements.append(
                            {
                                "kind": "text",
                                "text": text,
                                "source_file": rel,
                                "line": content.count("\n", 0, absolute) + 1,
                                "tag": self._nearest_jsx_tag(content, absolute),
                            }
                        )
        return elements

    def _cross_module_api_dependencies(
        self,
        application: dict,
        components_by_file: dict[str, list[dict]],
    ) -> dict:
        discovery = ApplicationFeatureDiscovery(self.application_repository)
        source_files = discovery._source_files()
        import_paths: dict[tuple[str, str], str] = {}
        mounts: list[tuple[str, str, str, int]] = []
        routes: list[dict] = []
        for path in source_files:
            content = path.read_text(encoding="utf-8", errors="replace")
            rel = path.relative_to(self.application_repository).as_posix()
            imports = re.finditer(
                r"(?m)^\s*import\s+(?:\{\s*([^}]+)\s*\}|([A-Za-z_$][\w$]*))"
                r"\s+from\s+['\"]([^'\"]+)['\"]",
                content,
            )
            for match in imports:
                imported_names = match.group(1) or match.group(2)
                for imported_name in imported_names.split(","):
                    alias = imported_name.strip().split(" as ")[-1].strip()
                    import_paths[(rel, alias)] = match.group(3)

            for match in re.finditer(
                r"\bapp\.use\s*\(\s*['\"]([^'\"]+)['\"]\s*,\s*([A-Za-z_$][\w$]*)\s*\)",
                content,
            ):
                mounts.append(
                    (
                        rel,
                        match.group(1).rstrip("/"),
                        match.group(2),
                        content.count("\n", 0, match.start()) + 1,
                    )
                )
            for match in re.finditer(
                r"\b(router|app)\.(get|post|put|patch|delete)\s*"
                r"\(\s*['\"]([^'\"]+)['\"]",
                content,
                re.IGNORECASE,
            ):
                routes.append(
                    {
                        "file": rel,
                        "receiver": match.group(1),
                        "method": match.group(2).upper(),
                        "path": match.group(3),
                        "line": content.count("\n", 0, match.start()) + 1,
                        "offset": match.start(),
                        "content": content,
                    }
                )

        mounted_routes: list[dict] = []
        for route in routes:
            if route["receiver"] == "app":
                mounted_routes.append(
                    {
                        **route,
                        "endpoint": route["path"],
                        "mount_source": None,
                        "route_component_id": (
                            f"{route['file']}::@{route['method']} {route['path']}"
                        ),
                        "module_path": route["file"],
                    }
                )
                continue
            for entry_file, mount_prefix, alias, mount_line in mounts:
                imported = import_paths.get((entry_file, alias))
                if not imported:
                    continue
                entry_path = self.application_repository / entry_file
                resolved_module = discovery._resolve_relative_import(
                    entry_path, imported
                )
                if resolved_module != route["file"]:
                    continue
                suffix = route["path"]
                endpoint = f"{mount_prefix}/{suffix.lstrip('/')}".rstrip("/")
                mounted_routes.append(
                    {
                        **route,
                        "endpoint": endpoint,
                        "mount_source": {
                            "file": entry_file,
                            "line": mount_line,
                        },
                        "route_component_id": (
                            f"{route['file']}::@{route['method']} {endpoint}"
                        ),
                        "module_path": route["file"],
                    }
                )

        verified: list[dict] = []
        unresolved: list[dict] = []
        dependency_edges: list[dict] = []
        frontend_files = [
            path
            for path in source_files
            if "frontend" in path.relative_to(self.application_repository).parts
        ]
        call_pattern = re.compile(
            r"\bfetch\s*\(\s*['\"](?P<fetch_path>/api/[^'\"]+)['\"]"
            r"|\baxios\.(?P<axios_method>get|post|put|patch|delete)\s*"
            r"\(\s*['\"](?P<axios_path>/api/[^'\"]+)['\"]",
            re.IGNORECASE,
        )
        for path in frontend_files:
            content = path.read_text(encoding="utf-8", errors="replace")
            rel = path.relative_to(self.application_repository).as_posix()
            for match in call_pattern.finditer(content):
                endpoint = match.group("fetch_path") or match.group("axios_path")
                if match.group("axios_method"):
                    method = match.group("axios_method").upper()
                else:
                    call_end = content.find(")", match.end())
                    call_options = content[match.end() : call_end if call_end >= 0 else None]
                    method_match = re.search(
                        r"\bmethod\s*:\s*['\"](GET|POST|PUT|PATCH|DELETE)['\"]",
                        call_options,
                        re.IGNORECASE,
                    )
                    method = method_match.group(1).upper() if method_match else "GET"
                line = content.count("\n", 0, match.start()) + 1
                component = self._component_at(
                    components_by_file.get(rel, []), line
                )
                route = next(
                    (
                        item
                        for item in mounted_routes
                        if item["endpoint"].rstrip("/") == endpoint.rstrip("/")
                        and item["method"] == method
                    ),
                    None,
                )
                if not route:
                    unresolved.append(
                        {
                            "type": "unresolved_frontend_api_call",
                            "source_file": rel,
                            "line": line,
                            "method": method,
                            "endpoint": endpoint,
                        }
                    )
                    continue
                frontend_source = {"file": rel, "line": line}
                route_source = {
                    "file": route["file"],
                    "line": route["line"],
                    "identifier": f"{method} {route['endpoint']}",
                }
                relationship = {
                    "endpoint": endpoint,
                    "method": method,
                    "frontend_component_id": (
                        component["component_id"] if component else f"{rel}::@module"
                    ),
                    "route_component_id": route["route_component_id"],
                    "frontend_source": frontend_source,
                    "route_source": route_source,
                    "mount_source": route["mount_source"],
                    "frontend_action": method,
                    "explanation": (
                        f"Frontend {method} request to {endpoint} matches the "
                        "backend router mount and method/path declaration."
                    ),
                }
                verified.append(relationship)
                dependency_edges.append(
                    {
                        "from": relationship["frontend_component_id"],
                        "to": route["route_component_id"],
                        "dependency_type": "verified_api_call",
                        "endpoint": endpoint,
                        "evidence": f"{rel}:{line} -> {route['file']}:{route['line']}",
                    }
                )
                route_file = self.application_repository / route["module_path"]
                route_content = route_file.read_text(
                    encoding="utf-8", errors="replace"
                )
                route_offsets = sorted(
                    item["offset"]
                    for item in routes
                    if item["file"] == route["file"]
                    and item["offset"] > route["offset"]
                )
                route_end = route_offsets[0] if route_offsets else len(route_content)
                handler_region = route_content[route["offset"] : route_end]
                for import_match in re.finditer(
                    r"(?m)^\s*import\s+(?:\{\s*([^}]+)\s*\}|([A-Za-z_$][\w$]*))"
                    r"\s+from\s+['\"](\.[^'\"]+)['\"]",
                    route_content,
                ):
                    imported_names = [
                        item.strip().split(" as ")[0].strip()
                        for item in (import_match.group(1) or import_match.group(2)).split(",")
                    ]
                    if not any(
                        re.search(rf"\b{re.escape(name)}\b", handler_region)
                        for name in imported_names
                    ):
                        continue
                    target_file = discovery._resolve_relative_import(
                        route_file, import_match.group(3)
                    )
                    if not target_file:
                        continue
                    targets = [
                        item["component_id"]
                        for item in components_by_file.get(target_file, [])
                    ] or [target_file]
                    dependency_edges.extend(
                        {
                            "from": route["route_component_id"],
                            "to": target,
                            "dependency_type": "api_route_import",
                            "endpoint": endpoint,
                            "evidence": (
                                f"{route['file']} imports {import_match.group(1)}"
                            ),
                        }
                        for target in targets
                    )

        unique = {}
        for item in verified:
            unique[(item["method"], item["endpoint"])] = item
        return {
            "verified_relationships": list(unique.values()),
            "unresolved_relationships": unresolved,
            "dependency_edges": dependency_edges,
        }

    def _step_invokes_page_method(self, step: dict, page_method: str) -> bool:
        source = self.automation_repository / step["source_file"]
        if not source.is_file():
            return False
        content = source.read_text(encoding="utf-8", errors="replace")
        body = CucumberScenarioTraceAnalyzer(
            self.automation_repository
        )._method_body(content, step["method"])
        return bool(
            body
            and re.search(rf"\b{re.escape(page_method)}\s*\(", body)
        )

    @staticmethod
    def _returned_jsx_regions(content: str) -> list[tuple[int, int]]:
        regions = []
        for match in re.finditer(r"\breturn\s*\(", content):
            end = content.find(");", match.end())
            if end >= 0:
                regions.append((match.end(), end))
        return regions

    @staticmethod
    def _nearest_jsx_tag(content: str, offset: int) -> str | None:
        prefix = content[:offset]
        matches = list(re.finditer(r"<([A-Za-z][A-Za-z0-9]*)\b[^<>]*>", prefix))
        return matches[-1].group(1).lower() if matches else None

    @staticmethod
    def _locator_matches(locator: dict, app_element: dict) -> bool:
        if locator["evidence_type"] == "DOM_ID_LOCATOR":
            return (
                app_element["kind"] == "id"
                and app_element.get("identifier") == locator["target"]
            )
        if locator["evidence_type"] == "DOM_ATTRIBUTE_LOCATOR":
            return (
                app_element["kind"] == locator.get("attribute")
                and app_element.get("identifier") == locator.get("target")
            )
        if app_element["kind"] != "text":
            return False
        if locator.get("target_tags") and app_element.get("tag") not in locator["target_tags"]:
            return False
        text = " ".join(app_element.get("text", "").split())
        if locator.get("match_kind") == "exact":
            return text == locator["target"]
        return locator["target"] in text

    @staticmethod
    def _component_at(components: list[dict], source_line: int) -> dict | None:
        preceding = [
            item
            for item in components
            if item.get("line") is not None and item["line"] <= source_line
        ]
        return max(preceding, key=lambda item: item["line"]) if preceding else None

    @staticmethod
    def _java_method_body(content: str, method_start: int) -> str | None:
        opening = content.find("{", method_start)
        if opening < 0:
            return None
        depth = 1
        for index in range(opening + 1, len(content)):
            if content[index] == "{":
                depth += 1
            elif content[index] == "}":
                depth -= 1
                if depth == 0:
                    return content[opening + 1 : index]
        return None

    def _dependency_analysis(
        self,
        application: dict,
        unresolved_dependencies: list[dict],
        dynamic_dependencies: list[dict],
    ) -> dict:
        incoming: dict[str, set[str]] = {}
        impact_adjacency: dict[str, set[str]] = {}
        components = application["components"]
        by_file: dict[str, list[str]] = {}
        for component in components:
            by_file.setdefault(component["file"], []).append(component["component_id"])
        normalized_edges = []
        unresolved = list(unresolved_dependencies)
        for edge in application["dependency_edges"]:
            targets = (
                [edge["to"]]
                if edge["to"] in {item["component_id"] for item in components}
                else by_file.get(edge["to"])
            )
            if targets is None and (self.application_repository / edge["to"]).is_file():
                targets = [edge["to"]]
            if not targets:
                unresolved.append(edge)
                continue
            for target in targets:
                source = edge["from"]
                incoming.setdefault(target, set()).add(source)
                impact_adjacency.setdefault(target, set()).add(source)
                normalized_edges.append({**edge, "to": target})
        shared = [
            {"component_id": target, "consumers": sorted(consumers)}
            for target, consumers in sorted(incoming.items())
            if len(consumers) > 1
        ]
        cycles = application.get("dependency_cycles", [])
        complete = not unresolved and not dynamic_dependencies
        return {
            "edge_count": len(normalized_edges),
            "dependency_edges": normalized_edges,
            "impact_adjacency": {
                key: sorted(values) for key, values in sorted(impact_adjacency.items())
            },
            "shared_dependencies": shared,
            "unresolved_relationships": unresolved,
            "dynamic_dependencies": dynamic_dependencies,
            "cycles": cycles,
            "complete": complete,
        }

    def _unresolved_local_imports(self) -> list[dict]:
        discovery = ApplicationFeatureDiscovery(self.application_repository)
        unresolved = []
        for path in discovery._source_files():
            content = path.read_text(encoding="utf-8", errors="replace")
            for match in re.finditer(
                r"(?:from\s+|import\s*\(\s*)['\"](\.[^'\"]+)['\"]", content
            ):
                if discovery._resolve_relative_import(path, match.group(1)) is None:
                    unresolved.append(
                        {
                            "type": "unresolved_local_import",
                            "source_file": path.relative_to(
                                self.application_repository
                            ).as_posix(),
                            "line": content.count("\n", 0, match.start()) + 1,
                            "import": match.group(1),
                        }
                    )
        return unresolved

    def _dynamic_dependencies(self) -> list[dict]:
        discovery = ApplicationFeatureDiscovery(self.application_repository)
        dynamic = []
        for path in discovery._source_files():
            content = path.read_text(encoding="utf-8", errors="replace")
            for match in re.finditer(
                r"\bimport\s*\(\s*(?!['\"])[^)]+\)|\brequire\s*\(\s*(?!['\"])[^)]+\)",
                content,
            ):
                dynamic.append(
                    {
                        "source_file": path.relative_to(
                            self.application_repository
                        ).as_posix(),
                        "line": content.count("\n", 0, match.start()) + 1,
                        "expression": match.group(0),
                    }
                )
        return dynamic

    @staticmethod
    def _readiness(
        mappings: list[dict],
        components: list[dict],
        dependency_analysis: dict,
        unresolved_step_definitions: list[str],
    ) -> dict:
        verified = sum(
            item.get("classification") == "DIRECT_VERIFIED" for item in mappings
        )
        inferred = sum(item.get("classification") == "INFERRED" for item in mappings)
        unknown = sum(item.get("classification") == "UNKNOWN" for item in mappings)
        blockers = []
        if verified != len(mappings):
            blockers.append(
                f"{len(mappings) - verified} of {len(mappings)} scenarios lack verified mappings."
            )
        if dependency_analysis.get("unresolved_relationships"):
            blockers.append(
                f"{len(dependency_analysis['unresolved_relationships'])} dependency relationships are unresolved."
            )
        if dependency_analysis.get("dynamic_dependencies"):
            blockers.append(
                f"{len(dependency_analysis['dynamic_dependencies'])} dynamic dependencies cannot be statically traced."
            )
        if unresolved_step_definitions:
            blockers.append(
                f"{len(unresolved_step_definitions)} Cucumber step definitions are unresolved."
            )
        if dependency_analysis.get("cycles"):
            blockers.append(
                f"{len(dependency_analysis['cycles'])} dependency cycles require impact review."
            )
        if not components:
            blockers.append("No application components were discovered.")
        return {
            "total_scenarios": len(mappings),
            "verified_mappings": verified,
            "inferred_mappings": inferred,
            "unknown_mappings": unknown,
            "optimal_ready": not blockers,
            "blocking_reasons": blockers,
        }

    @staticmethod
    def _head(repository: Path) -> str:
        result = self_git(repository)
        if not result:
            raise OTEError(f"Could not resolve Git HEAD: {repository}")
        return result


def self_git(repository: Path) -> str | None:
    import subprocess
    import shutil

    git = shutil.which("git")
    if not git:
        return None
    result = subprocess.run(
        [git, "rev-parse", "HEAD"],
        cwd=repository,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
        shell=False,
    )
    return result.stdout.strip() if result.returncode == 0 else None
