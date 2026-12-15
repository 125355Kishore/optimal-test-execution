from __future__ import annotations

import os
import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from ote.errors import OTEError


SCENARIO_ID_PATTERN = re.compile(
    r"^(?P<file>.+)::(?P<name>.+) \(line (?P<line>\d+)\)$"
)
SCENARIO_HEADING_PATTERN = re.compile(
    r"^[ \t]*Scenario(?: Outline)?:[ \t]*(.+?)[ \t]*$"
)
COMMIT_PATTERN = re.compile(r"^[0-9a-fA-F]{40,64}$")


@dataclass(frozen=True)
class ScenarioIdentifier:
    scenario_id: str
    feature_file: str
    name: str
    line: int
    example_line: int | None = None


class CucumberJUnitAdapter:
    def __init__(self, automation_repository: str | Path) -> None:
        self.repository = Path(automation_repository).expanduser().resolve()
        self.project_directory = self._find_project_directory()

    def _find_project_directory(self) -> Path:
        if (self.repository / "pom.xml").is_file():
            return self.repository
        candidates = [
            path.parent
            for path in self.repository.glob("*/pom.xml")
            if path.parent.is_dir()
        ]
        if len(candidates) != 1:
            raise OTEError(
                "Expected exactly one Maven pom.xml at the repository root or "
                f"one directory below it: {self.repository}"
            )
        return candidates[0].resolve()

    @staticmethod
    def _git_executable() -> str:
        git = shutil.which("git")
        if git:
            return git
        local_app_data = os.environ.get("LOCALAPPDATA")
        candidates = []
        if local_app_data:
            candidates.append(Path(local_app_data) / "Programs/Git/cmd/git.exe")
        candidates.extend(
            (
                Path(os.environ.get("ProgramFiles", "C:/Program Files"))
                / "Git/cmd/git.exe",
            )
        )
        fallback = next(
            (candidate for candidate in candidates if candidate.is_file()),
            None,
        )
        if fallback:
            return str(fallback)
        raise OTEError("Git executable was not found.")

    def _git(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [self._git_executable(), *args],
            cwd=self.repository,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
            shell=False,
        )

    def validate_repository(self) -> str:
        if not self.repository.is_dir():
            raise OTEError(f"Automation repository path is invalid: {self.repository}")
        if not (self.repository / ".git").exists():
            raise OTEError(f"Automation repository is not a Git work tree: {self.repository}")
        runner = (
            self.project_directory
            / "src"
            / "test"
            / "java"
            / "testRunners"
            / "TestRunner.java"
        )
        if not runner.is_file():
            raise OTEError(f"Cucumber/JUnit TestRunner was not found: {runner}")
        if not (self.project_directory / "src" / "test" / "resources" / "Config.properties").is_file():
            raise OTEError("Automation Config.properties was not found.")

        status = self._git("status", "--porcelain", "--untracked-files=all")
        if status.returncode != 0:
            raise OTEError("Could not validate automation repository status.")
        if status.stdout.strip():
            raise OTEError("Automation repository has local changes; refusing stale-source execution.")
        head = self._git("rev-parse", "HEAD")
        if head.returncode != 0 or not COMMIT_PATTERN.fullmatch(head.stdout.strip()):
            raise OTEError("Could not resolve a valid automation repository HEAD.")
        return head.stdout.strip().lower()

    def validate_automation_commit(self, expected_commit: str) -> str:
        if not isinstance(expected_commit, str) or not COMMIT_PATTERN.fullmatch(expected_commit):
            raise OTEError("Manifest automation_commit must be a full Git commit SHA.")
        actual = self.validate_repository()
        if actual != expected_commit.lower():
            raise OTEError(
                "Automation repository revision mismatch: "
                f"manifest={expected_commit}, checked_out={actual}"
            )
        cat = self._git("cat-file", "-e", f"{expected_commit}^{{commit}}")
        if cat.returncode != 0:
            raise OTEError(f"Manifest automation commit is not present: {expected_commit}")
        return actual

    def validate_application_commit(
        self,
        application_repository: str | Path | None,
        expected_commit: str,
    ) -> str | None:
        if not isinstance(expected_commit, str) or not COMMIT_PATTERN.fullmatch(expected_commit):
            raise OTEError("Manifest application_commit must be a full Git commit SHA.")
        if application_repository is None:
            return None
        repository = Path(application_repository).expanduser().resolve()
        if not repository.is_dir() or not (repository / ".git").exists():
            raise OTEError(f"Application repository path is not a Git work tree: {repository}")
        git = self._git_executable()
        head = subprocess.run(
            [git, "rev-parse", "HEAD"],
            cwd=repository,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
            shell=False,
        )
        actual = head.stdout.strip().lower()
        if head.returncode != 0 or actual != expected_commit.lower():
            raise OTEError(
                "Application repository revision mismatch: "
                f"manifest={expected_commit}, checked_out={actual or 'unresolved'}"
            )
        return actual

    def _feature_path(self, manifest_path: str) -> tuple[Path, str]:
        if not isinstance(manifest_path, str) or not manifest_path:
            raise OTEError("Scenario feature path must be a non-empty string.")
        normalized = manifest_path.replace("\\", "/")
        relative = PurePosixPath(normalized)
        if relative.is_absolute() or any(part in {"", ".", ".."} for part in relative.parts):
            raise OTEError(f"Scenario feature path is not repository-relative: {manifest_path}")
        if relative.suffix.lower() != ".feature":
            raise OTEError(f"Scenario identifier is not a Cucumber feature: {manifest_path}")

        candidates = [
            (self.repository / Path(*relative.parts), normalized),
            (self.project_directory / Path(*relative.parts), normalized),
        ]
        if relative.parts and relative.parts[0] == self.project_directory.name:
            stripped = PurePosixPath(*relative.parts[1:])
            candidates.append(
                (self.project_directory / Path(*stripped.parts), stripped.as_posix())
            )
        for path, project_relative in candidates:
            resolved = path.resolve()
            if resolved.is_relative_to(self.repository) and resolved.is_file():
                try:
                    project_path = resolved.relative_to(self.project_directory)
                except ValueError:
                    continue
                return resolved, project_path.as_posix()
        raise OTEError(f"Selected scenario feature file does not exist: {manifest_path}")

    def parse_scenario_id(self, scenario_id: str) -> ScenarioIdentifier:
        if not isinstance(scenario_id, str):
            raise OTEError("Scenario identifiers must be strings.")
        match = SCENARIO_ID_PATTERN.fullmatch(scenario_id)
        if not match:
            raise OTEError(f"Invalid Cucumber scenario identifier: {scenario_id}")
        line = int(match.group("line"))
        if line < 1:
            raise OTEError(f"Invalid scenario line number: {scenario_id}")
        feature_path, project_relative = self._feature_path(match.group("file"))
        lines = feature_path.read_text(encoding="utf-8", errors="replace").splitlines()
        if line > len(lines):
            raise OTEError(f"Selected scenario line is outside feature file: {scenario_id}")
        heading = SCENARIO_HEADING_PATTERN.fullmatch(lines[line - 1])
        if not heading:
            raise OTEError(
                f"Selected scenario line does not contain a Scenario heading: {scenario_id}"
            )
        actual_name = heading.group(1).strip()
        scenario_name = match.group("name")
        if scenario_name not in self._names_at_line(lines, line - 1):
            raise OTEError(
                "Scenario identifier name/line mismatch: "
                f"manifest={match.group('name')}, file={actual_name}"
            )
        example_line = self._example_line_at(
            lines, line - 1, scenario_name
        )
        return ScenarioIdentifier(
            scenario_id, project_relative, scenario_name, line, example_line
        )

    def discover_scenarios(self) -> list[ScenarioIdentifier]:
        feature_root = self.project_directory / "src" / "test" / "resources" / "features"
        if not feature_root.is_dir():
            raise OTEError(f"Cucumber feature directory was not found: {feature_root}")
        scenarios: list[ScenarioIdentifier] = []
        for path in sorted(feature_root.rglob("*.feature")):
            relative = path.relative_to(self.repository).as_posix()
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
            for line_number, line in enumerate(lines, start=1):
                heading = SCENARIO_HEADING_PATTERN.fullmatch(line)
                if heading:
                    for name in self._names_at_line(lines, line_number - 1):
                        scenario_id = f"{relative}::{name} (line {line_number})"
                        scenarios.append(
                            ScenarioIdentifier(
                                scenario_id,
                                path.relative_to(self.project_directory).as_posix(),
                                name,
                                line_number,
                                self._example_line_at(lines, line_number - 1, name),
                            )
                        )
        return scenarios

    @staticmethod
    def _names_at_line(lines: list[str], heading_index: int) -> list[str]:
        heading = SCENARIO_HEADING_PATTERN.fullmatch(lines[heading_index])
        if not heading:
            return []
        base_name = heading.group(1).strip()
        if not lines[heading_index].lstrip().startswith("Scenario Outline:"):
            return [base_name]

        data_rows: list[str] = []
        examples_seen = False
        header_seen = False
        for line in lines[heading_index + 1 :]:
            if SCENARIO_HEADING_PATTERN.fullmatch(line):
                break
            stripped = line.strip()
            if re.match(r"^Examples(?:\s*:|\s*$)", stripped):
                examples_seen = True
                header_seen = False
                continue
            if examples_seen and stripped.startswith("|"):
                values = [
                    value.strip()
                    for value in stripped.strip("|").split("|")
                    if value.strip()
                ]
                if not header_seen:
                    header_seen = True
                    continue
                data_rows.append(" | ".join(values))
        return [f"{base_name} [{row}]" for row in data_rows] or [base_name]

    @staticmethod
    def _example_line_at(
        lines: list[str], heading_index: int, scenario_name: str
    ) -> int | None:
        heading = SCENARIO_HEADING_PATTERN.fullmatch(lines[heading_index])
        if not heading or not lines[heading_index].lstrip().startswith(
            "Scenario Outline:"
        ):
            return None
        base_name = heading.group(1).strip()
        if not scenario_name.startswith(f"{base_name} [") or not scenario_name.endswith("]"):
            return None
        expected_row = scenario_name[len(base_name) + 2 : -1]
        in_examples = False
        header_seen = False
        for index in range(heading_index + 1, len(lines)):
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
            if " | ".join(values) == expected_row:
                return index + 1
        return None

    def validate_selected_scenarios(
        self,
        selected_ids: list[str],
    ) -> list[ScenarioIdentifier]:
        identifiers = [self.parse_scenario_id(scenario_id) for scenario_id in selected_ids]
        if len({item.scenario_id for item in identifiers}) != len(identifiers):
            raise OTEError("Duplicate scenario identifiers were found in the manifest.")
        return identifiers

    def validate_full_suite_identifiers(
        self,
        scenario_ids: list[str],
        discovered: list[ScenarioIdentifier],
    ) -> tuple[list[ScenarioIdentifier], bool]:
        discovered_by_id = {item.scenario_id: item for item in discovered}
        validated: list[ScenarioIdentifier] = []
        reconciled = False
        for scenario_id in scenario_ids:
            match = SCENARIO_ID_PATTERN.fullmatch(scenario_id)
            if not match or int(match.group("line")) < 1:
                raise OTEError(f"Invalid Cucumber scenario identifier: {scenario_id}")
            _, project_relative = self._feature_path(match.group("file"))
            exact = discovered_by_id.get(scenario_id)
            if exact:
                validated.append(exact)
                continue
            matches = [
                item
                for item in discovered
                if item.feature_file == project_relative
                and item.name == match.group("name")
            ]
            if len(matches) != 1:
                raise OTEError(
                    "FULL manifest scenario cannot be uniquely matched by feature "
                    f"and name: {scenario_id}"
                )
            validated.append(matches[0])
            reconciled = True
        if len({item.scenario_id for item in validated}) != len(validated):
            raise OTEError("Multiple manifest identifiers resolve to the same scenario.")
        return validated, reconciled

    def validate_environment(self) -> None:
        config_path = self.project_directory / "src" / "test" / "resources" / "Config.properties"
        values: dict[str, str] = {}
        for raw_line in config_path.read_text(encoding="utf-8", errors="replace").splitlines():
            line = raw_line.strip()
            if not line or line.startswith(("#", "!")) or "=" not in line:
                continue
            key, value = line.split("=", 1)
            values[key.strip()] = value.strip()
        app_url = (
            os.environ.get("COVERAGE_APP_URL")
            or values.get("CoverageAppUrl")
            or values.get("AppUrl")
        )
        if not app_url or not re.match(r"^https?://[^/\s]+", app_url):
            raise OTEError(
                "Automation requires a valid HTTP(S) application URL in "
                "COVERAGE_APP_URL or Config.properties."
            )

    def build_command(self, effective_mode: str, scenario_ids: list[str]) -> list[str]:
        if effective_mode not in {"OPTIMAL", "EXTENDED", "FULL", "SHADOW"}:
            raise OTEError(f"Unsupported effective execution mode: {effective_mode}")
        if effective_mode in {"FULL", "SHADOW"}:
            args = ["--batch-mode", "-f", "pom.xml", "-Dtest=TestRunner", "test"]
        else:
            identifiers = self.validate_selected_scenarios(scenario_ids)
            if not identifiers:
                return []
            refs = []
            names = []
            for item in identifiers:
                if any(char in item.feature_file for char in ",\r\n"):
                    raise OTEError("Feature path contains unsupported Cucumber filter characters.")
                source_line = item.example_line or item.line
                refs.append(f"{item.feature_file}:{source_line}")
                scenario_name = item.name
                if item.example_line is not None:
                    scenario_name = scenario_name.rsplit(" [", 1)[0]
                names.append(r"^" + re.escape(scenario_name) + r"$")
            args = [
                "--batch-mode",
                "-f",
                "pom.xml",
                "-Dtest=TestRunner",
                "-Dcucumber.features=" + ",".join(refs),
                "-Dcucumber.filter.name=" + "|".join(names),
                "test",
            ]

        maven = shutil.which("mvn") or shutil.which("mvn.cmd")
        if not maven:
            raise OTEError(
                "Maven executable 'mvn' was not found on the runner PATH."
            )
        return [maven, *args]
