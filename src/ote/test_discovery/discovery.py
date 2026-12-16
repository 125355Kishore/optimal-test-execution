from __future__ import annotations

import ast
import hashlib
import os
import re
import shutil
import subprocess
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Iterable

from ote.errors import GitRepositoryError


@dataclass(frozen=True)
class MappingEvidence:
    evidence_type: str
    evidence: str
    source_file: str
    line: int | None = None

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class DiscoveredTest:
    test_id: str | None
    test_name: str
    test_file: str
    framework: str
    description: str | None
    feature: str | None
    execution_identifier: str
    discovery_timestamp: str
    repository_commit: str
    tags: list[str] = field(default_factory=list)
    referenced_page_objects: list[str] = field(default_factory=list)
    referenced_apis: list[str] = field(default_factory=list)
    dependencies: list[str] = field(default_factory=list)
    fixtures: list[str] = field(default_factory=list)
    mapping_status: str = "unknown"
    mapping_evidence: list[MappingEvidence] = field(default_factory=list)
    source_line: int | None = None
    parameterized: bool = False
    example_line: int | None = None
    stable_scenario_id: str | None = None

    def to_dict(self) -> dict:
        value = asdict(self)
        value["mapping_evidence"] = [
            evidence.to_dict() if hasattr(evidence, "to_dict") else evidence
            for evidence in self.mapping_evidence
        ]
        value["referenced_page_objects"] = self.referenced_page_objects
        value["related_apis"] = self.referenced_apis
        return value


class TestDiscoveryEngine:
    IGNORED_DIRECTORIES = {
        ".git", ".reference", "node_modules", "target", "build",
        "dist", "coverage", "__pycache__", ".pytest_cache", "venv", ".venv",
    }
    API_PATTERN = re.compile(
        r"(?:https?://[^\s\"'<>]+|(?:/api(?:/[A-Za-z0-9_.{}:-]+)+|/[A-Za-z][A-Za-z0-9_-]*))",
        re.IGNORECASE,
    )

    def __init__(self, repository: str | Path, git_executable: str | None = None) -> None:
        self.repository = Path(repository).expanduser().resolve()
        self.last_tests: list[DiscoveredTest] = []
        self.git_executable = git_executable or shutil.which("git")
        if not self.git_executable:
            local_app_data = os.environ.get("LOCALAPPDATA")
            candidates = []
            if local_app_data:
                candidates.append(Path(local_app_data) / "Programs/Git/cmd/git.exe")
            candidates.extend(
                (
                    Path(os.environ.get("ProgramFiles", "C:/Program Files"))
                    / "Git/cmd/git.exe",
                    Path(os.environ.get("ProgramFiles(x86)", "C:/Program Files (x86)"))
                    / "Git/cmd/git.exe",
                )
            )
            self.git_executable = next(
                (str(candidate) for candidate in candidates if candidate.is_file()),
                None,
            )
        if not self.git_executable:
            raise GitRepositoryError(
                "Git executable was not found. Install Git and ensure 'git' is on PATH."
            )

    def validate_repository(self) -> None:
        if not self.repository.is_dir():
            raise GitRepositoryError(
                f"Automation repository path does not exist or is not a directory: {self.repository}"
            )
        marker = self.repository / ".git"
        if not marker.exists():
            marker = self._find_git_marker(self.repository)
        if marker is None:
            raise GitRepositoryError(
                f"Not a Git repository or repository work tree: {self.repository}"
            )

    def _find_git_marker(self, start: Path) -> Path | None:
        for directory in (start, *start.parents):
            if (directory / ".git").exists():
                return directory / ".git"
        return None

    def repository_commit(self) -> str:
        if not self.git_executable:
            raise GitRepositoryError(
                "Git executable was not found. Install Git and ensure 'git' is on PATH."
            )
        try:
            result = subprocess.run(
                [self.git_executable, "rev-parse", "HEAD"],
                cwd=self.repository,
                capture_output=True,
                text=True,
                check=False,
                shell=False,
            )
        except OSError as exc:
            raise GitRepositoryError(f"Unable to execute Git: {exc}") from exc
        if result.returncode != 0:
            raise GitRepositoryError(
                "Could not determine automation repository commit.\n"
                + (result.stderr.strip() if result.stderr else "")
            )
        return result.stdout.strip()

    def discover(self) -> dict:
        self.validate_repository()
        commit = self.repository_commit()
        from datetime import datetime, timezone
        timestamp = datetime.now(timezone.utc).isoformat()

        tests: list[DiscoveredTest] = []
        frameworks: set[str] = set()

        cucumber_tests = self._discover_cucumber(commit, timestamp)
        if cucumber_tests:
            frameworks.add("cucumber-junit")
            tests.extend(cucumber_tests)

        pytest_tests = self._discover_pytest(commit, timestamp)
        if pytest_tests:
            frameworks.add("pytest")
            tests.extend(pytest_tests)

        junit_tests = self._discover_junit(commit, timestamp)
        if junit_tests:
            frameworks.add("junit")
            tests.extend(junit_tests)

        framework = "+".join(sorted(frameworks)) if frameworks else "unsupported"
        tests.sort(key=lambda item: (item.test_file, item.source_line or 0, item.test_name))
        self.last_tests = tests
        known = sum(test.mapping_status == "inferred" for test in tests)
        unknown = sum(test.mapping_status == "unknown" for test in tests)
        cucumber_tests = [test for test in tests if test.framework == "cucumber-junit"]
        feature_files = sorted({
            test.test_file for test in cucumber_tests
        })
        feature_names = sorted({
            test.feature for test in cucumber_tests if test.feature
        })
        return {
            "schema_version": "1.0",
            "repository": str(self.repository),
            "repository_commit": commit,
            "framework": framework,
            "frameworks": sorted(frameworks),
            "discovery_timestamp": timestamp,
            "test_count": len(tests),
            "feature_file_count": len(feature_files),
            "feature_files": feature_files,
            "unique_feature_count": len(feature_names),
            "feature_names": feature_names,
            "scenario_count": len(cucumber_tests),
            "scenario_outline_example_count": sum(
                test.parameterized for test in cucumber_tests
            ),
            "known_feature_mapping_count": known,
            "unknown_feature_mapping_count": unknown,
            "tests": [test.to_dict() for test in tests],
            "warnings": [] if frameworks else [
                "No supported test framework artifacts were discovered."
            ],
        }

    def _iter_files(self, suffixes: set[str]) -> list[Path]:
        files: list[Path] = []
        for path in self.repository.rglob("*"):
            if not path.is_file():
                continue
            try:
                relative_parts = path.relative_to(self.repository).parts
            except ValueError:
                relative_parts = path.parts
            if any(part in self.IGNORED_DIRECTORIES for part in relative_parts):
                continue
            if path.suffix.lower() in suffixes:
                files.append(path)
        return sorted(files)

    def _relative(self, path: Path) -> str:
        try:
            return path.relative_to(self.repository).as_posix()
        except ValueError:
            return path.as_posix()

    def _read_text(self, path: Path) -> str:
        try:
            return path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            return path.read_text(encoding="utf-8", errors="replace")

    def _extract_apis(self, content: str) -> list[str]:
        values: list[str] = []
        for match in self.API_PATTERN.findall(content):
            value = match.strip()
            if value and value not in values:
                values.append(value)
        return values

    def _discover_cucumber(self, commit: str, timestamp: str) -> list[DiscoveredTest]:
        tests: list[DiscoveredTest] = []
        java_files = self._iter_files({".java"})
        java_by_step: list[tuple[str, int, list[str]]] = []
        page_objects: set[str] = set()

        for java_file in java_files:
            content = self._read_text(java_file)
            rel = self._relative(java_file)
            page_objects.update(
                re.findall(r"\b([A-Z][A-Za-z0-9]*Page)\b", content)
            )
            for match in re.finditer(
                r"@(Given|When|Then|And|But)\s*\(\s*[\"']([^\"']+)[\"']",
                content,
            ):
                line = content.count("\n", 0, match.start()) + 1
                java_by_step.append((match.group(2), line, [rel]))

        for feature_file in self._iter_files({".feature"}):
            content = self._read_text(feature_file)
            rel = self._relative(feature_file)
            feature_match = re.search(r"(?m)^Feature:[^\S\r\n]*(.*?)[^\S\r\n]*$", content)
            feature_name = (
                feature_match.group(1).strip()
                if feature_match and feature_match.group(1).strip()
                else None
            )
            description_match = re.search(
                r"(?ms)^Feature:[^\n]*\n(.*?)(?=\n[ \t]*(?:@[^@\n]+(?:\n|$)|Scenario(?: Outline)?):)",
                content,
            )
            feature_description = (
                re.sub(r"\s+", " ", description_match.group(1)).strip()
                if description_match
                else None
            )

            lines = content.splitlines()
            scenario_matches = list(
                re.finditer(r"(?m)^[ \t]*Scenario(?: Outline)?:[ \t]*(.+?)[ \t]*$", content)
            )
            for scenario_index, match in enumerate(scenario_matches):
                heading = match.group(0).strip()
                is_outline = heading.startswith("Scenario Outline:")
                name = re.sub(
                    r"^Scenario(?: Outline)?:\s*",
                    "",
                    heading,
                ).strip()
                scenario_line = content.count("\n", 0, match.start()) + 1
                block_end = (
                    scenario_matches[scenario_index + 1].start()
                    if scenario_index + 1 < len(scenario_matches)
                    else len(content)
                )
                block = content[match.start():block_end]

                tags: list[str] = []
                previous_index = scenario_line - 2
                while previous_index >= 0:
                    previous = lines[previous_index].strip()
                    if previous.startswith("@"):
                        tags.extend(tag for tag in previous.split() if tag.startswith("@"))
                        previous_index -= 1
                        continue
                    break

                if not is_outline:
                    tests.append(
                        self._build_cucumber_test(
                            commit=commit,
                            timestamp=timestamp,
                            feature_file=rel,
                            feature_name=feature_name,
                            feature_description=feature_description,
                            scenario_name=name,
                            scenario_line=scenario_line,
                            tags=sorted(set(tags)),
                            content=content,
                            java_by_step=java_by_step,
                            page_objects=page_objects,
                        )
                    )
                    continue

                block_lines = block.splitlines()
                data_rows: list[tuple[int, str]] = []
                examples_seen = False
                header_seen = False
                for block_line_index, block_line in enumerate(block_lines):
                    stripped = block_line.strip()
                    if re.match(r"^Examples(?:\s*:|\s*$)", stripped):
                        examples_seen = True
                        header_seen = False
                        continue
                    if examples_seen and stripped.startswith("|"):
                        row_values = [
                            value.strip()
                            for value in stripped.strip("|").split("|")
                            if value.strip()
                        ]
                        if not header_seen:
                            header_seen = True
                            continue
                        absolute_line = scenario_line + block_line_index
                        data_rows.append((absolute_line, " | ".join(row_values)))

                if data_rows:
                    for row_line, row_value in data_rows:
                        tests.append(
                            self._build_cucumber_test(
                                commit=commit,
                                timestamp=timestamp,
                                feature_file=rel,
                                feature_name=feature_name,
                                feature_description=feature_description,
                                scenario_name=f"{name} [{row_value}]",
                                scenario_line=scenario_line,
                                tags=sorted(set(tags)),
                                content=content,
                                java_by_step=java_by_step,
                                page_objects=page_objects,
                                parameterized=True,
                                example_line=row_line,
                            )
                        )
                else:
                    tests.append(
                        self._build_cucumber_test(
                            commit=commit,
                            timestamp=timestamp,
                            feature_file=rel,
                            feature_name=feature_name,
                            feature_description=feature_description,
                            scenario_name=name,
                            scenario_line=scenario_line,
                            tags=sorted(set(tags)),
                            content=content,
                            java_by_step=java_by_step,
                            page_objects=page_objects,
                            parameterized=True,
                            example_line=None,
                        )
                    )
        return tests

    def _build_cucumber_test(
        self,
        *,
        commit: str,
        timestamp: str,
        feature_file: str,
        feature_name: str | None,
        feature_description: str | None,
        scenario_name: str,
        scenario_line: int,
        tags: list[str],
        content: str,
        java_by_step: list[tuple[str, int, list[str]]],
        page_objects: set[str],
        parameterized: bool = False,
        example_line: int | None = None,
    ) -> DiscoveredTest:
        from collections import Counter

        steps: list[str] = []
        for line in content.splitlines()[scenario_line - 1:]:
            stripped = line.strip()
            if re.match(r"^(Given|When|Then|And|But)\b", stripped):
                steps.append(stripped)
            elif re.match(r"^(Scenario|Scenario Outline|Examples|Feature):", stripped):
                if steps:
                    break
        evidence: list[MappingEvidence] = []

        feature_status = "inferred" if feature_name else "unknown"
        feature = feature_name
        if feature_name:
            evidence.append(
                MappingEvidence(
                    "gherkin_feature",
                    f"Feature heading: {feature_name}",
                    feature_file,
                    scenario_line,
                )
            )
        else:
            evidence.append(
                MappingEvidence(
                    "missing_feature",
                    "No Gherkin Feature heading was available.",
                    feature_file,
                    scenario_line,
                )
            )

        evidence.append(
            MappingEvidence(
                "scenario_name",
                f"Scenario name: {scenario_name}",
                feature_file,
                scenario_line,
            )
        )

        referenced_pages: set[str] = set()
        dependencies: set[str] = set()
        for step in steps:
            step_text = re.sub(
                r"^(Given|When|Then|And|But)\s+",
                "",
                step.strip(),
                flags=re.IGNORECASE,
            )
            step_norm = re.sub(r"[^a-z0-9]+", " ", step_text.lower()).strip()
            step_words = set(step_norm.split())
            for annotation, java_line, java_files in java_by_step:
                annotation_norm = re.sub(
                    r"[^a-z0-9]+",
                    " ",
                    annotation.lower(),
                ).strip()
                annotation_words = set(annotation_norm.split())
                exact_match = bool(
                    annotation_norm
                    and (
                        annotation_norm == step_norm
                        or annotation_norm in step_norm
                        or step_norm in annotation_norm
                    )
                )
                placeholder_match = bool(
                    "{" in annotation
                    and annotation_words
                    and len(annotation_words) >= 3
                    and annotation_words.issubset(step_words)
                )
                if exact_match or placeholder_match:
                    for java_file in java_files:
                        dependencies.add(java_file)
                        java_path = self.repository / java_file
                        if java_path.is_file():
                            java_content = self._read_text(java_path)
                            evidence.append(
                                MappingEvidence(
                                    "step_definition",
                                    f"Matched step '{step}' to Java step expression '{annotation}'",
                                    java_file,
                                    java_line,
                                )
                            )
                            for page in page_objects:
                                if re.search(rf"\b{re.escape(page)}\b", java_content):
                                    referenced_pages.add(page)
                        for match in re.finditer(r"\b([A-Z][A-Za-z0-9]*Page)\b", annotation):
                            referenced_pages.add(match.group(1))

        apis: set[str] = set()
        for api in self._extract_apis("\n".join([*steps, content])):
            apis.add(api)

        execution_identifier = f"{feature_file}::{scenario_name}"
        execution_identifier = f"{execution_identifier} (line {scenario_line})"

        stable_material = "|".join(
            (
                commit,
                feature_file,
                scenario_name,
                str(scenario_line),
                str(example_line) if example_line is not None else "",
            )
        )
        stable_scenario_id = hashlib.sha256(
            stable_material.encode("utf-8")
        ).hexdigest()

        return DiscoveredTest(
            test_id=None,
            test_name=scenario_name,
            test_file=feature_file,
            framework="cucumber-junit",
            description=feature_description,
            feature=feature,
            tags=tags,
            referenced_page_objects=sorted(referenced_pages),
            referenced_apis=sorted(apis),
            dependencies=sorted(dependencies),
            fixtures=[],
            execution_identifier=execution_identifier,
            discovery_timestamp=timestamp,
            repository_commit=commit,
            mapping_status=feature_status,
            mapping_evidence=evidence,
            source_line=scenario_line,
            parameterized=parameterized,
            example_line=example_line,
            stable_scenario_id=stable_scenario_id,
        )

    def _discover_pytest(self, commit: str, timestamp: str) -> list[DiscoveredTest]:
        tests: list[DiscoveredTest] = []
        for test_file in self._iter_files({".py"}):
            rel = self._relative(test_file)
            if "/test" not in f"/{rel.lower()}/" and not test_file.name.startswith("test_"):
                continue
            content = self._read_text(test_file)
            try:
                tree = ast.parse(content)
            except SyntaxError:
                continue

            for node in ast.walk(tree):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    is_test = node.name.startswith("test_")
                    if not is_test:
                        continue
                    parent_class = next(
                        (
                            item.name
                            for item in ast.walk(tree)
                            if isinstance(item, ast.ClassDef)
                            and node in list(ast.iter_child_nodes(item))
                        ),
                        None,
                    )
                    identifier = f"{rel}::{parent_class + '.' if parent_class else ''}{node.name}"
                    fixtures = [arg.arg for arg in node.args.args if arg.arg not in {"self", "cls"}]
                    tags: list[str] = []
                    parameterized = False
                    for decorator in node.decorator_list:
                        if isinstance(decorator, ast.Call):
                            decorator_name = ast.unparse(decorator.func)
                        else:
                            decorator_name = ast.unparse(decorator)
                        if "parametrize" in decorator_name:
                            parameterized = True
                            tags.append("pytest:parametrize")
                        if "mark." in decorator_name:
                            marker_match = re.search(r"mark\.([A-Za-z0-9_]+)", decorator_name)
                            if marker_match:
                                tags.append(f"pytest:{marker_match.group(1)}")
                    docstring = ast.get_docstring(node, clean=True)
                    apis = self._extract_apis(content)
                    evidence = [
                        MappingEvidence(
                            "function_name",
                            f"Pytest function name: {node.name}",
                            rel,
                            node.lineno,
                        )
                    ]
                    if docstring:
                        evidence.append(
                            MappingEvidence(
                                "docstring",
                                "Python function docstring is available.",
                                rel,
                                node.lineno,
                            )
                        )
                    feature = self._infer_feature_from_name(node.name)
                    if feature:
                        evidence.append(
                            MappingEvidence(
                                "name_tokens",
                                f"Feature inferred conservatively from test name tokens: {node.name}",
                                rel,
                                node.lineno,
                            )
                        )
                    tests.append(
                        DiscoveredTest(
                            test_id=None,
                            test_name=node.name,
                            test_file=rel,
                            framework="pytest",
                            description=docstring,
                            feature=feature,
                            tags=sorted(set(tags)),
                            referenced_page_objects=[],
                            referenced_apis=apis,
                            dependencies=fixtures,
                            fixtures=fixtures,
                            execution_identifier=identifier,
                            discovery_timestamp=timestamp,
                            repository_commit=commit,
                            mapping_status="inferred" if feature else "unknown",
                            mapping_evidence=evidence,
                            source_line=node.lineno,
                            parameterized=parameterized,
                        )
                    )
        return tests

    def _discover_junit(self, commit: str, timestamp: str) -> list[DiscoveredTest]:
        tests: list[DiscoveredTest] = []
        for test_file in self._iter_files({".java"}):
            rel = self._relative(test_file)
            content = self._read_text(test_file)
            if "@Test" not in content:
                continue

            page_objects = sorted(set(re.findall(r"\b([A-Z][A-Za-z0-9]*Page)\b", content)))
            apis = self._extract_apis(content)
            class_match = re.search(
                r"(?m)^\s*(?:public\s+)?(?:final\s+)?class\s+([A-Za-z_$][\w$]*)",
                content,
            )
            class_name = class_match.group(1) if class_match else None
            method_pattern = re.compile(
                r"(?m)^\s*@Test(?:[^\n]*)\n"
                r"\s*(?:public\s+)?(?:void\s+)?([A-Za-z_$][\w$]*)\s*\([^)]*\)",
            )
            for match in method_pattern.finditer(content):
                name = match.group(1)
                line = content.count("\n", 0, match.start()) + 1
                identifier = f"{rel}::{class_name + '.' if class_name else ''}{name}"
                evidence = [
                    MappingEvidence(
                        "@Test",
                        f"JUnit @Test annotation precedes method {name}",
                        rel,
                        line,
                    )
                ]
                feature = self._infer_feature_from_name(name)
                if feature:
                    evidence.append(
                        MappingEvidence(
                            "name_tokens",
                            f"Feature inferred conservatively from test name: {name}",
                            rel,
                            line,
                        )
                    )
                tests.append(
                    DiscoveredTest(
                        test_id=None,
                        test_name=name,
                        test_file=rel,
                        framework="junit",
                        description=None,
                        feature=feature,
                        tags=["junit:@Test"],
                        referenced_page_objects=page_objects,
                        referenced_apis=apis,
                        dependencies=sorted(set(re.findall(r"import\s+([^\s;]+);", content))),
                        fixtures=[],
                        execution_identifier=identifier,
                        discovery_timestamp=timestamp,
                        repository_commit=commit,
                        mapping_status="inferred" if feature else "unknown",
                        mapping_evidence=evidence,
                        source_line=line,
                        parameterized=False,
                    )
                )
        return tests

    def _infer_feature_from_name(self, name: str) -> str | None:
        normalized = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", name).lower()
        tokens = set(re.findall(r"[a-z][a-z0-9]+", normalized.replace("_", " ")))
        if {"login", "authentication", "auth", "password"} & tokens:
            return "Authentication"
        if {"coverage", "analyser", "analysis"} & tokens:
            return "Test Coverage Analyser"
        if {"export", "download"} & tokens:
            return "Export"
        return None
