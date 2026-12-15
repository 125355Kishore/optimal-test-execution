from __future__ import annotations

import hashlib
import re
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from ote.errors import OTEError
from ote.execution.cucumber_adapter import (
    SCENARIO_HEADING_PATTERN,
    SCENARIO_ID_PATTERN,
    CucumberJUnitAdapter,
)
from ote.repositories.revision import GitRevisionValidator


@dataclass(frozen=True)
class ResolvedScenario:
    scenario_id: str
    stable_id: str
    feature_file: str
    scenario_name: str
    scenario_kind: str
    scenario_line: int
    example_line: int | None
    example_index: int | None
    duplicate_occurrence: int
    source_location: dict[str, Any]
    automation_commit: str
    resolution: str

    def to_dict(self) -> dict:
        return asdict(self)


class CucumberScenarioResolver:
    def __init__(
        self,
        automation_repository: str | Path,
        expected_automation_commit: str,
    ) -> None:
        self.adapter = CucumberJUnitAdapter(automation_repository)
        revision = self.adapter.validate_automation_commit(expected_automation_commit)
        self.repository = self.adapter.repository
        self.automation_commit = revision
        self.repository_identity, _ = GitRevisionValidator().repository_identity(
            self.repository
        )
        self.scenarios = self._discover()

    def resolve(self, reference: str | dict[str, Any]) -> ResolvedScenario:
        if isinstance(reference, str):
            parsed = self._parse_legacy_id(reference)
        elif isinstance(reference, dict):
            parsed = self._parse_structured_reference(reference)
        else:
            raise OTEError("Scenario references must be strings or objects.")
        reference_commit = parsed.get("automation_commit")
        if reference_commit and reference_commit.lower() != self.automation_commit:
            raise OTEError(
                "Scenario reference automation commit does not match the validated checkout."
            )

        stable_id = parsed.get("stable_id")
        feature_file = parsed.get("feature_file")
        name = parsed.get("scenario_name")
        source_line = parsed.get("line")
        example_line = parsed.get("example_line")
        candidates = self.scenarios
        if feature_file:
            normalized = self._normalize_feature_path(feature_file)
            candidates = [item for item in candidates if item.feature_file == normalized]
        if stable_id:
            matches = [item for item in candidates if item.stable_id == stable_id]
            if len(matches) != 1:
                raise OTEError(f"Stable scenario identifier is unresolved: {stable_id}")
            resolved = matches[0]
            if name and resolved.scenario_name != name:
                raise OTEError("Stable scenario identifier and scenario name disagree.")
            if source_line and source_line == resolved.scenario_line:
                return self._with_resolution(resolved, "stable_id_and_location")
            return self._with_resolution(resolved, "stable_id_reconciled")

        if name:
            candidates = [item for item in candidates if item.scenario_name == name]
        if not candidates:
            raise OTEError(
                f"Scenario reference does not resolve in the automation revision: {reference}"
            )

        exact = [
            item
            for item in candidates
            if source_line == item.scenario_line
            and (example_line is None or example_line == item.example_line)
        ]
        if len(exact) == 1:
            return self._with_resolution(exact[0], "exact_source_location")
        if len(exact) > 1:
            raise OTEError(f"Scenario reference is ambiguous at its source line: {reference}")

        if source_line and feature_file:
            source = self._read_feature(feature_file)
            if source_line <= len(source):
                actual_heading = SCENARIO_HEADING_PATTERN.fullmatch(
                    source[source_line - 1]
                )
                if actual_heading:
                    actual_heading_name = actual_heading.group(1).strip()
                    expected_heading = self._base_scenario_name(name or "")
                    if actual_heading_name != expected_heading:
                        raise OTEError(
                            "Scenario identity mismatch: the referenced source line "
                            f"names a different scenario: {reference}"
                        )

        if len(candidates) != 1:
            raise OTEError(
                "Stale scenario reference is ambiguous; provide a stable scenario ID "
                f"or an exact source location: {reference}"
            )
        return self._with_resolution(candidates[0], "unique_feature_name_reconciled")

    @staticmethod
    def _base_scenario_name(name: str) -> str:
        return re.sub(r" \[[^\]]+\]$", "", name)

    def resolve_many(
        self, references: list[str | dict[str, Any]]
    ) -> list[ResolvedScenario]:
        resolved = [self.resolve(reference) for reference in references]
        stable_ids = [item.stable_id for item in resolved]
        if len(stable_ids) != len(set(stable_ids)):
            raise OTEError("Manifest contains duplicate or overlapping scenario identities.")
        return resolved

    def _discover(self) -> list[ResolvedScenario]:
        feature_root = (
            self.adapter.project_directory
            / "src"
            / "test"
            / "resources"
            / "features"
        )
        if not feature_root.is_dir():
            raise OTEError(f"Cucumber feature directory was not found: {feature_root}")
        discovered: list[ResolvedScenario] = []
        for path in sorted(feature_root.rglob("*.feature")):
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
            repository_path = path.relative_to(self.repository).as_posix()
            duplicate_counts: dict[tuple[str, str], int] = {}
            for index, line in enumerate(lines):
                heading = SCENARIO_HEADING_PATTERN.fullmatch(line)
                if not heading:
                    continue
                kind = "Scenario Outline" if line.lstrip().startswith("Scenario Outline:") else "Scenario"
                base_name = heading.group(1).strip()
                occurrence_key = (kind, base_name)
                occurrence = duplicate_counts.get(occurrence_key, 0)
                duplicate_counts[occurrence_key] = occurrence + 1
                example_rows = self._outline_rows(lines, index) if kind == "Scenario Outline" else []
                instances = (
                    [(f"{base_name} [{value}]", row_line, row_index, value)
                     for row_line, row_index, value in example_rows]
                    if example_rows
                    else [(base_name, None, None, None)]
                )
                for scenario_name, example_line, row_index, row_value in instances:
                    stable_material = "|".join(
                        (
                            self.repository_identity,
                            repository_path,
                            kind,
                            base_name,
                            str(occurrence),
                            str(row_index) if row_index is not None else "",
                            row_value or "",
                        )
                    )
                    stable_id = hashlib.sha256(
                        stable_material.encode("utf-8")
                    ).hexdigest()
                    scenario_id = (
                        f"{repository_path}::{scenario_name} (line {index + 1})"
                    )
                    discovered.append(
                        ResolvedScenario(
                            scenario_id=scenario_id,
                            stable_id=stable_id,
                            feature_file=repository_path,
                            scenario_name=scenario_name,
                            scenario_kind=kind,
                            scenario_line=index + 1,
                            example_line=example_line,
                            example_index=row_index,
                            duplicate_occurrence=occurrence,
                            source_location={
                                "feature_file": repository_path,
                                "scenario_line": index + 1,
                                "example_line": example_line,
                            },
                            automation_commit=self.automation_commit,
                            resolution="discovered",
                        )
                    )
        return discovered

    @staticmethod
    def _outline_rows(
        lines: list[str], scenario_index: int
    ) -> list[tuple[int, int, str]]:
        rows: list[tuple[int, int, str]] = []
        in_examples = False
        header_seen = False
        row_index = 0
        for index in range(scenario_index + 1, len(lines)):
            line = lines[index]
            if SCENARIO_HEADING_PATTERN.fullmatch(line):
                break
            stripped = line.strip()
            if re.match(r"^Examples(?:\s*:|\s*$)", stripped):
                in_examples = True
                header_seen = False
                continue
            if not in_examples or not stripped.startswith("|"):
                continue
            values = [
                value.strip()
                for value in stripped.strip("|").split("|")
                if value.strip()
            ]
            if not header_seen:
                header_seen = True
                continue
            rows.append((index + 1, row_index, " | ".join(values)))
            row_index += 1
        return rows

    @staticmethod
    def _parse_legacy_id(reference: str) -> dict[str, Any]:
        match = SCENARIO_ID_PATTERN.fullmatch(reference)
        if not match:
            raise OTEError(f"Invalid scenario identifier: {reference}")
        return {
            "feature_file": match.group("file"),
            "scenario_name": match.group("name"),
            "line": int(match.group("line")),
        }

    @staticmethod
    def _parse_structured_reference(reference: dict[str, Any]) -> dict[str, Any]:
        location = reference.get("source_location") or {}
        return {
            "feature_file": (
                reference.get("feature_file")
                or reference.get("scenario_file")
                or location.get("feature_file")
            ),
            "scenario_name": (
                reference.get("scenario_name") or reference.get("name")
            ),
            "line": reference.get("line") or location.get("scenario_line"),
            "example_line": (
                reference.get("example_line") or location.get("example_line")
            ),
            "stable_id": (
                reference.get("stable_id")
                or reference.get("stable_scenario_id")
            ),
            "automation_commit": reference.get("automation_commit"),
        }

    def _normalize_feature_path(self, feature_file: str) -> str:
        path, _ = self.adapter._feature_path(feature_file)
        return path.relative_to(self.repository).as_posix()

    def _read_feature(self, feature_file: str) -> list[str]:
        path, _ = self.adapter._feature_path(feature_file)
        return path.read_text(encoding="utf-8", errors="replace").splitlines()

    @staticmethod
    def _with_resolution(
        scenario: ResolvedScenario, method: str
    ) -> ResolvedScenario:
        return ResolvedScenario(
            **{**asdict(scenario), "resolution": method}
        )
