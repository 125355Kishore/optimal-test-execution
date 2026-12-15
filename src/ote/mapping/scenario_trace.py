from __future__ import annotations

import re
import os
import shutil
from dataclasses import asdict, dataclass, field
from pathlib import Path

from ote.errors import OTEError


@dataclass
class ScenarioTrace:
    scenario_name: str
    feature_file: str
    scenario_line: int
    steps: list[str] = field(default_factory=list)
    step_definitions: list[dict] = field(default_factory=list)
    page_object_methods: list[dict] = field(default_factory=list)
    page_objects: list[str] = field(default_factory=list)
    ui_elements: list[str] = field(default_factory=list)
    apis: list[str] = field(default_factory=list)
    unresolved_steps: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return asdict(self)


class CucumberScenarioTraceAnalyzer:
    def __init__(self, automation_repository: str | Path):
        self.repository = Path(automation_repository).expanduser().resolve()

    def analyze(self) -> dict:
        java_files = [
            path for path in self.repository.rglob("*.java")
            if ".git" not in path.parts
            and "target" not in path.parts
        ]
        step_methods: list[dict] = []
        page_methods: dict[str, list[dict]] = {}

        for java_file in java_files:
            content = java_file.read_text(encoding="utf-8", errors="replace")
            rel = java_file.relative_to(self.repository).as_posix()
            if "/pageObject/" in f"/{rel}/":
                class_match = re.search(r"\b(?:class|interface)\s+([A-Z][A-Za-z0-9_]*)", content)
                class_name = class_match.group(1) if class_match else Path(java_file).stem
                methods = re.findall(
                    r"(?:public|protected|private)\s+(?:static\s+)?[\w.<>\[\], ?]+\s+"
                    r"([A-Za-z_$][\w$]*)\s*\([^)]*\)",
                    content,
                )
                page_methods[class_name] = [
                    {
                        "name": name,
                        "source_file": rel,
                        "line": content.count("\n", 0, content.find(name)) + 1,
                    }
                    for name in methods
                    if not name.startswith(("equals", "hashCode"))
                ]

            for match in re.finditer(
                r"@(Given|When|Then|And|But)\s*\(\s*[\"']([^\"']+)[\"']"
                r"\s*\)\s*(?:public\s+)?(?:static\s+)?[\w<>\[\], ?]+\s+"
                r"([A-Za-z_$][\w$]*)\s*\([^)]*\)",
                content,
                re.DOTALL,
            ):
                line = content.count("\n", 0, match.start()) + 1
                step_methods.append({
                    "annotation": match.group(2),
                    "keyword": match.group(1),
                    "method": match.group(3),
                    "source_file": rel,
                    "line": line,
                })

        traces: list[ScenarioTrace] = []
        unresolved_steps: list[str] = []
        for feature_file in sorted(self.repository.rglob("*.feature")):
            if ".git" in feature_file.parts:
                continue
            content = feature_file.read_text(encoding="utf-8", errors="replace")
            rel = feature_file.relative_to(self.repository).as_posix()
            matches = list(
                re.finditer(
                    r"(?m)^[ \t]*Scenario(?: Outline)?:[ \t]*(.+?)[ \t]*$",
                    content,
                )
            )
            for index, match in enumerate(matches):
                name = match.group(1).strip()
                line = content.count("\n", 0, match.start()) + 1
                end = matches[index + 1].start() if index + 1 < len(matches) else len(content)
                block = content[match.end():end]
                steps = [
                    re.sub(r"^\s*(?:Given|When|Then|And|But)\s+", "", item.strip())
                    for item in block.splitlines()
                    if re.match(r"^\s*(?:Given|When|Then|And|But)\b", item)
                ]

                step_definitions: list[dict] = []
                page_object_methods: list[dict] = []
                page_objects: set[str] = set()
                ui_elements: set[str] = set()
                apis: set[str] = set()
                unresolved: list[str] = []

                for step_text in steps:
                    apis.update(
                        re.findall(
                            r"https?://[^\s\"']+|/api(?:/[A-Za-z0-9_.{}:-]+)+",
                            step_text,
                        )
                    )

                for step in steps:
                    resolved = self._resolve_step(step, step_methods)
                    if not resolved:
                        unresolved.append(step)
                        continue
                    step_definitions.append(resolved)

                    step_file = self.repository / resolved["source_file"]
                    if step_file.is_file():
                        step_source = step_file.read_text(
                            encoding="utf-8", errors="replace"
                        )
                        method_body = self._method_body(
                            step_source,
                            resolved["method"],
                        )
                        step_content = method_body if method_body is not None else step_source
                        imported_pages = set(
                            re.findall(
                                r"(?m)^\s*import\s+(?:static\s+)?[\w.]+\.([A-Z][A-Za-z0-9]*Page)\s*;",
                                step_source,
                            )
                        )
                        for page_name in re.findall(r"\b([A-Z][A-Za-z0-9]*Page)\b", step_content):
                            page_objects.add(page_name)
                        for page_name, methods in page_methods.items():
                            if (
                                page_name in imported_pages
                                or re.search(rf"\b{re.escape(page_name)}\b", step_content)
                            ):
                                page_objects.add(page_name)
                                for method in methods:
                                    if re.search(
                                        rf"\b{re.escape(method['name'])}\s*\(",
                                        step_content,
                                    ):
                                        page_object_methods.append({**method, "page_object": page_name})

                        apis.update(re.findall(r"https?://[^\s\"']+|/api(?:/[A-Za-z0-9_.{}:-]+)+", step_content))
                        apis.update(re.findall(r"https?://[^\s\"']+|/api(?:/[A-Za-z0-9_.{}:-]+)+", step))

                        for element in re.findall(
                            r"(?:heading|button|field|tab|status|field)\w*",
                            step_content,
                            re.IGNORECASE,
                        ):
                            ui_elements.add(element.lower())

                trace = ScenarioTrace(
                    scenario_name=name,
                    feature_file=rel,
                    scenario_line=line,
                    steps=steps,
                    step_definitions=step_definitions,
                    page_object_methods=page_object_methods,
                    page_objects=sorted(page_objects),
                    ui_elements=sorted(set(ui_elements)),
                    apis=sorted(apis),
                    unresolved_steps=sorted(set(unresolved)),
                )
                traces.append(trace)
                unresolved_steps.extend(f"{rel}:{line}:{item}" for item in unresolved)

        return {
            "schema_version": "1.0",
            "repository": str(self.repository),
            "repository_commit": self._repository_commit(),
            "scenarios": [trace.to_dict() for trace in traces],
            "unresolved_steps": sorted(set(unresolved_steps)),
        }

    def _resolve_step(self, step: str, step_methods: list[dict]) -> dict | None:
        step_norm = re.sub(r"[^a-z0-9]+", " ", step.lower()).strip()
        for method in step_methods:
            expression = re.sub(r"\{[^}]+\}", " placeholder ", method["annotation"].lower())
            expression_norm = re.sub(r"[^a-z0-9]+", " ", expression).strip()
            words = set(expression_norm.split())
            if expression_norm and expression_norm in step_norm:
                return method
            if len(words) >= 3 and words.issubset(set(step_norm.split())):
                return method

            expression_parts = re.split(r"(\{[^}]+\})", method["annotation"])
            cucumber_expression = ""
            for part in expression_parts:
                if re.fullmatch(r"\{[^}]+\}", part):
                    cucumber_expression += ".+?"
                else:
                    cucumber_expression += re.escape(part)
            if re.fullmatch(cucumber_expression, step, re.IGNORECASE):
                return method
        return None

    def _method_body(self, content: str, method_name: str) -> str | None:
        match = re.search(
            r"\b" + re.escape(method_name) + r"\s*\([^)]*\)\s*(?:throws\s+[^{]+)?\{",
            content,
        )
        if not match:
            return None
        opening = content.find("{", match.start())
        if opening < 0:
            return None
        depth = 1
        for index in range(opening + 1, len(content)):
            if content[index] == "{":
                depth += 1
            elif content[index] == "}":
                depth -= 1
                if depth == 0:
                    return content[opening + 1:index]
        return content[opening + 1:]

    def _repository_commit(self) -> str:
        import subprocess
        git = shutil.which("git")
        if not git:
            local_app_data = os.environ.get("LOCALAPPDATA")
            candidates = []
            if local_app_data:
                candidates.append(
                    Path(local_app_data) / "Programs/Git/cmd/git.exe"
                )
            candidates.append(
                Path(os.environ.get("ProgramFiles", "C:/Program Files"))
                / "Git/cmd/git.exe"
            )
            git = next(
                (str(candidate) for candidate in candidates if candidate.is_file()),
                "",
            )
        if not git:
            raise OTEError(
                "Git executable was not found. Install Git and ensure 'git' is on PATH."
            )
        result = subprocess.run(
            [git, "rev-parse", "HEAD"],
            cwd=self.repository,
            capture_output=True,
            text=True,
            shell=False,
            check=False,
        )
        return result.stdout.strip() if result.returncode == 0 else "unknown"
