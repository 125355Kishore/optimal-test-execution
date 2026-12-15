from __future__ import annotations

import re
from collections import deque
from dataclasses import asdict, dataclass, field
from pathlib import Path

from ote.application_features.discovery import ApplicationFeatureDiscovery
from ote.mapping.scenario_trace import CucumberScenarioTraceAnalyzer


@dataclass
class ImpactMapping:
    scenario_id: str
    scenario_name: str
    scenario_file: str
    mapping_type: str
    reason: str
    evidence: list[dict] = field(default_factory=list)
    affected_features: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)


class ImpactMappingEngine:
    def __init__(
        self,
        app_repository: str | Path,
        automation_repository: str | Path,
    ):
        self.app_repository = Path(app_repository).expanduser().resolve()
        self.automation_repository = Path(automation_repository).expanduser().resolve()

    def build_mappings(self) -> dict:
        app = ApplicationFeatureDiscovery(self.app_repository).discover()
        scenario_trace = CucumberScenarioTraceAnalyzer(
            self.automation_repository
        ).analyze()

        app_components = app["components"]
        dependency_edges = app["dependency_edges"]
        for edge in dependency_edges:
            target_file = edge["to"]
            matching = [
                component["component_id"]
                for component in app_components
                if component["file"] == target_file
            ]
            if len(matching) == 1:
                edge["to"] = matching[0]
        traces = scenario_trace["scenarios"]

        mappings: list[dict] = []
        unknown_mappings: list[dict] = []
        direct_count = 0
        inferred_count = 0
        unresolved_dependencies: list[dict] = []

        components_by_feature: dict[str, list[dict]] = {}
        for component in app_components:
            if component["feature"]:
                components_by_feature.setdefault(component["feature"], []).append(component)

        for trace in traces:
            mapping = self._map_scenario(trace, app_components, components_by_feature)
            mapping["automation_commit"] = scenario_trace["repository_commit"]
            mapping["application_commit"] = app["repository_commit"]
            if mapping["mapping_type"] == "DIRECT":
                direct_count += 1
            elif mapping["mapping_type"] == "INFERRED":
                inferred_count += 1
            else:
                unknown_mappings.append({
                    "scenario_id": mapping["scenario_id"],
                    "scenario_name": mapping["scenario_name"],
                    "reason": "Insufficient technical evidence links this scenario to an application component.",
                })
            mappings.append(mapping)

        for edge in dependency_edges:
            if not edge["to"]:
                unresolved_dependencies.append(edge)

        for trace in traces:
            if trace["unresolved_steps"]:
                unresolved_dependencies.append({
                    "type": "cucumber_step",
                    "scenario": trace["scenario_name"],
                    "steps": trace["unresolved_steps"],
                })

        return {
            "schema_version": "1.0",
            "application_repository": str(self.app_repository),
            "automation_repository": str(self.automation_repository),
            "application_commit": app["repository_commit"],
            "automation_commit": scenario_trace["repository_commit"],
            "application_features": app["features"],
            "application_components": app_components,
            "dependency_edges": dependency_edges,
            "dependency_cycles": self._find_cycles(dependency_edges),
            "scenario_mappings": mappings,
            "direct_mappings": direct_count,
            "inferred_mappings": inferred_count,
            "unknown_mappings": unknown_mappings,
            "unknown_mapping_count": len(unknown_mappings),
            "unresolved_dependencies": unresolved_dependencies,
            "unresolved_step_definitions": scenario_trace["unresolved_steps"],
            "generation_timestamp": self._utc_now(),
        }

    def analyze_impact(
        self,
        change_report: dict,
        mappings: dict | None = None,
    ) -> dict:
        mappings = mappings or self.build_mappings()
        changed_components: list[str] = []

        for changed_file in change_report.get("changed_files", []):
            path = changed_file["path"]
            if changed_file["change_type"] == "deleted":
                changed_components.append(path)
            for symbol in changed_file.get("changed_symbols", []):
                changed_components.append(f"{path}::{symbol['name']}")
            if not changed_file.get("changed_symbols"):
                changed_components.append(path)

        component_map = {
            component["component_id"]: component
            for component in mappings["application_components"]
        }
        dependency_impacts = self._dependency_impacts(
            changed_components,
            mappings["dependency_edges"],
            mappings["application_components"],
        )
        changed_components.extend(dependency_impacts)

        affected_features: set[str] = set()
        for changed_component in changed_components:
            exact = component_map.get(changed_component)
            if exact and exact.get("feature"):
                affected_features.add(exact["feature"])
                continue
            prefix = changed_component.split("::", 1)[0]
            affected_features.update(
                component["feature"]
                for component in mappings["application_components"]
                if component["file"] == prefix and component.get("feature")
            )

        impacted = [
            mapping
            for mapping in mappings["scenario_mappings"]
            if set(mapping.get("affected_features", [])).intersection(
                affected_features
            )
        ]
        unique_impacted = {
            mapping["scenario_id"]: mapping for mapping in impacted
        }
        return {
            "schema_version": "1.0",
            "baseline_commit": change_report.get("baseline_commit"),
            "target_commit": change_report.get("target_commit"),
            "application_commit": change_report.get("target_commit")
            or mappings["application_commit"],
            "automation_commit": mappings["automation_commit"],
            "changed_components": sorted(set(changed_components)),
            "affected_features": sorted(affected_features),
            "impacted_scenarios": [
                {
                    "scenario_id": mapping["scenario_id"],
                    "scenario_name": mapping["scenario_name"],
                    "scenario_file": mapping["scenario_file"],
                    "mapping_type": mapping["mapping_type"],
                    "reason": mapping["reason"],
                    "evidence": mapping["evidence"],
                }
                for mapping in unique_impacted.values()
            ],
            "unresolved_impacts": mappings["unknown_mappings"],
            "unknown_mappings": mappings["unknown_mappings"],
            "unresolved_dependencies": mappings["unresolved_dependencies"],
            "analysis_status": "completed",
            "generation_timestamp": self._utc_now(),
        }

    def _map_scenario(
        self,
        trace: dict,
        app_components: list[dict],
        components_by_feature: dict[str, list[dict]],
    ) -> dict:
        evidence: list[dict] = []
        affected_features: set[str] = set()
        direct = False

        scenario_text = " ".join([
            trace["scenario_name"],
            *trace["steps"],
            *trace["page_objects"],
            *trace["ui_elements"],
            *trace["apis"],
        ]).lower()

        for api in trace["apis"]:
            for component in app_components:
                if api in component["routes"]:
                    direct = True
                    if component["feature"]:
                        affected_features.add(component["feature"])
                    evidence.append({
                        "type": "API_ROUTE",
                        "source": trace["feature_file"],
                        "target": f"{component['file']}::{component['name']}",
                        "detail": f"Scenario/API evidence {api} matches application route.",
                    })

        for method in trace["page_object_methods"]:
            method_name = method["name"].lower()
            for component in app_components:
                haystack = " ".join([
                    component["name"].lower(),
                    component["file"].lower(),
                    " ".join(component["evidence"]).lower(),
                ])
                overlap = []
                for token in re.findall(r"[a-z][a-z0-9]+", method_name):
                    if len(token) >= 4 and token in haystack:
                        overlap.append(token)
                if overlap:
                    affected_features.add(component["feature"] or "test-coverage-analysis")
                    evidence.append({
                        "type": "PAGE_METHOD",
                        "source": f"{method['source_file']}:{method['line']}",
                        "target": f"{component['file']}::{component['name']}",
                        "detail": f"Page method {method['name']} shares evidence tokens {sorted(set(overlap))}.",
                    })

        for feature, components in components_by_feature.items():
            feature_tokens = set(re.findall(r"[a-z][a-z0-9]+", feature.replace("-", " ")))
            scenario_tokens = set(re.findall(r"[a-z][a-z0-9]+", scenario_text))
            if len(feature_tokens.intersection(scenario_tokens)) >= 2:
                affected_features.add(feature)
                evidence.append({
                    "type": "FEATURE_TEXT",
                    "source": trace["feature_file"],
                    "target": feature,
                    "detail": "Scenario steps and feature heading share explicit feature terminology.",
                })

        if not evidence and trace["page_objects"]:
            page_name = trace["page_objects"][0]
            evidence.append({
                "type": "PAGE_OBJECT",
                "source": trace["feature_file"],
                "target": page_name,
                "detail": "Scenario references a shared page object, but its individual application component is unresolved.",
            })

        if direct:
            mapping_type = "DIRECT"
        elif evidence:
            mapping_type = "INFERRED"
        else:
            mapping_type = "UNKNOWN"

        reason = {
            "DIRECT": "Technical API or route evidence links the scenario to an application component.",
            "INFERRED": "Static UI, page-object, or feature evidence suggests a relationship.",
            "UNKNOWN": "Insufficient technical evidence to relate this scenario to an application component.",
        }[mapping_type]

        return {
            "scenario_id": f"{trace['feature_file']}::{trace['scenario_name']} (line {trace['scenario_line']})",
            "scenario_name": trace["scenario_name"],
            "scenario_file": trace["feature_file"],
            "mapping_type": mapping_type,
            "reason": reason,
            "evidence": evidence,
            "affected_features": sorted(affected_features),
        }

    def _dependency_impacts(
        self,
        changed_components: list[str],
        dependency_edges: list[dict],
        app_components: list[dict],
    ) -> list[str]:
        adjacency: dict[str, set[str]] = {}
        for edge in dependency_edges:
            source = edge.get("from")
            dependency = edge.get("to")
            if source and dependency:
                adjacency.setdefault(dependency, set()).add(source)

        changed = set(changed_components)
        starts = set(changed_components)
        for component in app_components:
            component_id = component.get("component_id")
            if component_id in changed or component.get("file") in changed:
                if component_id:
                    starts.add(component_id)

        impacted: set[str] = set()
        queue = deque(starts)
        while queue:
            current = queue.popleft()
            for dependent in adjacency.get(current, set()):
                if dependent not in impacted and dependent not in changed:
                    impacted.add(dependent)
                    queue.append(dependent)

        return sorted(impacted - changed)

    def _find_cycles(self, dependency_edges: list[dict]) -> list[list[str]]:
        adjacency: dict[str, set[str]] = {}
        nodes: set[str] = set()
        for edge in dependency_edges:
            from_node = edge["from"].split("::", 1)[0]
            to_node = edge["to"].split("::", 1)[0]
            nodes.update([from_node, to_node])
            adjacency.setdefault(from_node, set()).add(to_node)

        cycles: list[list[str]] = []
        for start in nodes:
            stack = [(start, [start])]
            while stack:
                node, path = stack.pop()
                for neighbor in adjacency.get(node, set()):
                    if neighbor == start:
                        cycles.append(path)
                    elif neighbor not in path:
                        stack.append((neighbor, path + [neighbor]))
        unique = []
        keys = set()
        for cycle in cycles:
            key = tuple(sorted(cycle))
            if key not in keys:
                keys.add(key)
                unique.append(cycle)
        return unique

    @staticmethod
    def _utc_now() -> str:
        from datetime import datetime, timezone
        return datetime.now(timezone.utc).isoformat()
