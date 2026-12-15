from __future__ import annotations

import re
import os
import subprocess
import shutil
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Iterable

from ote.errors import GitRepositoryError


@dataclass
class ApplicationComponent:
    component_id: str
    name: str
    component_type: str
    file: str
    line: int | None
    feature: str | None
    evidence: list[str] = field(default_factory=list)
    imports: list[str] = field(default_factory=list)
    routes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class ApplicationFeature:
    name: str
    evidence: list[str]
    components: list[str]

    def to_dict(self) -> dict:
        return asdict(self)


class ApplicationFeatureDiscovery:
    IGNORED = {".git", ".reference", "node_modules", "dist", "build", "coverage", "target"}
    SOURCE_SUFFIXES = {".ts", ".tsx", ".js", ".jsx"}

    def __init__(self, repository: str | Path, git_executable: str | None = None):
        self.repository = Path(repository).expanduser().resolve()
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

    def validate(self) -> None:
        if not self.repository.is_dir():
            raise GitRepositoryError(f"Application repository path is invalid: {self.repository}")
        if not (self.repository / ".git").exists():
            raise GitRepositoryError(f"Not a Git repository: {self.repository}")

    def repository_commit(self) -> str:
        if not self.git_executable:
            raise GitRepositoryError("Git executable was not found.")
        result = subprocess.run(
            [self.git_executable, "rev-parse", "HEAD"],
            cwd=self.repository,
            capture_output=True,
            text=True,
            shell=False,
            check=False,
        )
        if result.returncode != 0:
            raise GitRepositoryError(result.stderr.strip() or "Could not resolve application HEAD.")
        return result.stdout.strip()

    def discover(self) -> dict:
        self.validate()
        commit = self.repository_commit()
        components: list[ApplicationComponent] = []
        dependency_edges: list[dict] = []

        for path in self._source_files():
            rel = path.relative_to(self.repository).as_posix()
            content = path.read_text(encoding="utf-8", errors="replace")
            imports = re.findall(r"(?:from\s+|import\s*\(\s*)['\"]([^'\"]+)['\"]", content)
            routes = re.findall(
                r"\.(?:get|post|put|patch|delete)\s*\(\s*['\"]([^'\"]+)['\"]",
                content,
                re.IGNORECASE,
            )

            declaration_matches: dict[str, re.Match] = {}
            declaration_pattern = re.compile(
                r"\b(?:export\s+(?:default\s+)?)?(?:const|function|class)\s+"
                r"([A-Z][A-Za-z0-9_$]*|[a-zA-Z_$][\w$]*)"
            )
            for match in declaration_pattern.finditer(content):
                line_start = content.rfind("\n", 0, match.start()) + 1
                prefix = content[line_start:match.start()]
                if "export " in match.group(0) or prefix.strip() == "":
                    declaration_matches[match.group(1)] = match

            for name, match in declaration_matches.items():
                declaration_text = match.group(0)
                if re.search(r"\bconst\s+", declaration_text) and name[0].islower():
                    continue
                name = match.group(1)
                line = content.count("\n", 0, match.start()) + 1
                prefix = match.group(0)
                if "class " in prefix:
                    component_type = "class"
                elif re.match(r".*\bconst\s+[A-Z]", prefix):
                    component_type = "component"
                elif name[0].isupper():
                    component_type = "component"
                else:
                    component_type = "function"
                component_id = f"{rel}::{name}"
                evidence = [f"{component_type} declaration in {rel}:{line}"]
                if imports:
                    evidence.append(f"imports: {', '.join(imports)}")
                if routes:
                    evidence.append(f"routes: {', '.join(routes)}")
                feature = self._infer_feature(rel, name, content)
                components.append(
                    ApplicationComponent(
                        component_id=component_id,
                        name=name,
                        component_type=component_type,
                        file=rel,
                        line=line,
                        feature=feature,
                        evidence=evidence,
                        imports=imports,
                        routes=routes,
                    )
                )

            for imported in imports:
                if imported.startswith("."):
                    resolved = self._resolve_relative_import(path, imported)
                    if resolved:
                        for match in re.finditer(
                            r"\b(?:export\s+(?:default\s+)?)?(?:const|function|class)\s+"
                            r"([A-Z][A-Za-z0-9_$]*|[a-zA-Z_$][\w$]*)",
                            content,
                        ):
                            dependency_edges.append({
                                "from": f"{rel}::{match.group(1)}",
                                "to": resolved,
                                "evidence": f"import {imported} in {rel}",
                                "dependency_type": "import",
                            })

        features: dict[str, ApplicationFeature] = {}
        for component in components:
            if component.feature:
                feature = features.setdefault(
                    component.feature,
                    ApplicationFeature(component.feature, [], []),
                )
                feature.components.append(component.component_id)
                feature.evidence.append(
                    f"{component.component_id}:{','.join(component.evidence)}"
                )

        return {
            "schema_version": "1.0",
            "repository": str(self.repository),
            "repository_commit": commit,
            "components": [component.to_dict() for component in components],
            "features": [feature.to_dict() for feature in features.values()],
            "dependency_edges": dependency_edges,
            "unresolved_dependencies": [],
            "warnings": [],
        }

    def _source_files(self) -> list[Path]:
        files: list[Path] = []
        for path in self.repository.rglob("*"):
            if not path.is_file() or path.suffix.lower() not in self.SOURCE_SUFFIXES:
                continue
            try:
                rel_parts = path.relative_to(self.repository).parts
            except ValueError:
                rel_parts = path.parts
            if any(part in self.IGNORED for part in rel_parts):
                continue
            files.append(path)
        return sorted(files)

    def _resolve_relative_import(self, source: Path, import_name: str) -> str | None:
        base = source.parent / import_name
        candidates = [
            base,
            base.with_suffix(".ts"),
            base.with_suffix(".tsx"),
            base.with_suffix(".js"),
            base.with_suffix(".jsx"),
            base / "index.ts",
            base / "index.tsx",
            base / "index.js",
        ]
        for candidate in candidates:
            resolved = candidate.resolve()
            if not resolved.is_file():
                continue
            try:
                relative = resolved.relative_to(self.repository)
            except ValueError:
                continue
            return relative.as_posix()
        return None

    def _infer_feature(self, rel: str, name: str, content: str) -> str | None:
        haystack = f"{rel} {name} {content}".lower()
        if any(token in haystack for token in ("auth", "login", "password")):
            return "authentication"
        if any(token in haystack for token in ("coverage", "analyser", "analyze", "heatmap")):
            return "test-coverage-analysis"
        if any(token in haystack for token in ("export", "download", "json")):
            return "analysis-result-export"
        if "statusbanner" in rel.lower() or "status" in name.lower():
            return "application-status"
        return None
