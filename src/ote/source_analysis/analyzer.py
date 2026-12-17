from __future__ import annotations

import ast
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ote.change_analysis.git_analyzer import GitChangeAnalyzer, ChangedFile


@dataclass(frozen=True)
class Symbol:
    name: str
    type: str
    change_type: str
    line: int | None = None
    signature: str | None = None

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass(frozen=True)
class ImportReference:
    name: str
    source: str
    line: int | None = None

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass(frozen=True)
class ApiRoute:
    method: str
    path: str
    framework: str
    line: int | None = None

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class SourceAnalysisResult:
    symbols: list[Symbol] = field(default_factory=list)
    imports: list[ImportReference] = field(default_factory=list)
    routes: list[ApiRoute] = field(default_factory=list)
    status: str = "completed"
    warnings: list[str] = field(default_factory=list)


class SourceCodeAnalyzer:
    SUPPORTED_SUFFIXES = {
        ".py": "python",
        ".ts": "typescript",
        ".tsx": "typescript-react",
        ".js": "javascript",
        ".jsx": "javascript-react",
        ".java": "java",
        ".json": "json",
        ".yaml": "yaml",
        ".yml": "yaml",
        ".xml": "xml",
        ".properties": "properties",
        ".toml": "toml",
    }

    def __init__(self, git_analyzer: "GitChangeAnalyzer") -> None:
        self.git = git_analyzer

    def analyze_changed_file(
        self,
        changed: "ChangedFile",
        baseline: str,
        target: str,
    ) -> SourceAnalysisResult:
        suffix = Path(changed.path).suffix.lower()
        language = self.SUPPORTED_SUFFIXES.get(suffix)

        if changed.change_type == "deleted":
            old_content = self.git.read_file_at_commit(baseline, changed.path)
            if old_content is None:
                return SourceAnalysisResult(
                    status="unsupported",
                    warnings=[f"Could not read deleted file from baseline: {changed.path}"],
                )
            before = self.extract_symbols(changed.path, old_content)
            after = SourceAnalysisResult()
            return self._compare(before, after, added_deleted_only="deleted")

        if changed.change_type == "added":
            new_content = self.git.read_file_at_commit(target, changed.path)
            if new_content is None:
                return SourceAnalysisResult(
                    status="unsupported",
                    warnings=[f"Could not read added file from target: {changed.path}"],
                )
            before = SourceAnalysisResult()
            after = self.extract_symbols(changed.path, new_content)
            return self._compare(before, after, added_deleted_only="added")

        if not language:
            return SourceAnalysisResult(
                status="unsupported",
                warnings=[
                    f"Semantic source analysis is unsupported for {suffix or 'files without an extension'}."
                ],
            )
        if suffix in {".json", ".yaml", ".yml", ".xml", ".properties", ".toml"}:
            before = self.extract_symbols(
                changed.path,
                self.git.read_file_at_commit(baseline, changed.path) or "",
            )
            after = self.extract_symbols(
                changed.path,
                self.git.read_file_at_commit(target, changed.path) or "",
            )
            return self._compare(before, after)

        before_content = self.git.read_file_at_commit(baseline, changed.path)
        after_content = self.git.read_file_at_commit(target, changed.path)
        if before_content is None:
            before_content = ""
        if after_content is None:
            after_content = ""
        before = self.extract_symbols(changed.path, before_content)
        after = self.extract_symbols(changed.path, after_content)
        result = self._compare(before, after)
        if (
            changed.change_type == "modified"
            and not result.symbols
            and before_content != after_content
            and result.status == "completed"
        ):
            component = Path(changed.path).stem
            result.symbols.append(
                Symbol(
                    f"{component}:source-content-change",
                    "source-change",
                    "modified",
                    1,
                    "Modified source content could not be normalized to an exact symbol.",
                )
            )
            result.warnings.append(
                "Source comparison found content changes outside exact symbol extraction; "
                "impact remains conservative."
            )
        return result

    def extract_symbols(self, path: str, content: str) -> SourceAnalysisResult:
        if not content:
            return SourceAnalysisResult()
        suffix = Path(path).suffix.lower()
        if suffix == ".py":
            return self._extract_python(path, content)
        if suffix in {".ts", ".tsx", ".js", ".jsx"}:
            return self._extract_typescript(path, content)
        if suffix == ".java":
            return self._extract_java(path, content)
        if suffix in {".json", ".yaml", ".yml", ".xml", ".properties", ".toml"}:
            return self._extract_config(path, content)
        return SourceAnalysisResult(
            status="unsupported",
            warnings=[f"Semantic source analysis is unsupported for {suffix}."],
        )

    def _extract_python(self, path: str, content: str) -> SourceAnalysisResult:
        try:
            tree = ast.parse(content)
        except SyntaxError as exc:
            return SourceAnalysisResult(
                status="partial",
                warnings=[f"Python syntax could not be parsed: {exc.msg} (line {exc.lineno})."],
            )

        result = SourceAnalysisResult()
        for parent in ast.walk(tree):
            for child in ast.iter_child_nodes(parent):
                setattr(child, "parent", parent)

        for node in ast.walk(tree):
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                if isinstance(node, ast.Import):
                    for alias in node.names:
                        result.imports.append(
                            ImportReference(alias.name, alias.name, getattr(node, "lineno", None))
                        )
                else:
                    module = node.module or ""
                    for alias in node.names:
                        result.imports.append(
                            ImportReference(
                                f"{module}.{alias.name}" if module else alias.name,
                                module,
                                getattr(node, "lineno", None),
                            )
                        )
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                signature = self._python_signature(node)
                result.symbols.append(
                    Symbol(
                        name=node.name,
                        type="method" if isinstance(node.parent, ast.ClassDef) else "function",
                        change_type="unknown",
                        line=node.lineno,
                        signature=signature,
                    )
                )
            elif isinstance(node, ast.ClassDef):
                result.symbols.append(
                    Symbol(
                        name=node.name,
                        type="class",
                        change_type="unknown",
                        line=node.lineno,
                        signature=f"class {node.name}",
                    )
                )
        return result

    @staticmethod
    def _python_signature(node: ast.FunctionDef | ast.AsyncFunctionDef) -> str:
        arguments = ast.unparse(node.args) if hasattr(ast, "unparse") else ""
        prefix = "async def" if isinstance(node, ast.AsyncFunctionDef) else "def"
        return f"{prefix} {node.name}({arguments})"

    def _extract_typescript(self, path: str, content: str) -> SourceAnalysisResult:
        result = SourceAnalysisResult()
        source_lines = content.splitlines()

        import_pattern = re.compile(
            r"^\s*import\s+(?:.+?\s+from\s+)?['\"]([^'\"]+)['\"]",
            re.MULTILINE,
        )
        for match in import_pattern.finditer(content):
            result.imports.append(
                ImportReference(match.group(0).strip(), match.group(1), content.count("\n", 0, match.start()) + 1)
            )

        # Capture React/JavaScript behavior that is not represented by a
        # declaration signature (tabs, handlers, accessible attributes, and
        # state transitions).
        for match in re.finditer(
            r"\buseState(?:<[^;]+>)?\s*\(\s*([^)\n]+)\)",
            content,
        ):
            line = content.count("\n", 0, match.start()) + 1
            preceding = content[max(0, match.start() - 180):match.start()]
            state_match = re.search(
                r"\[\s*([A-Za-z_$][\w$]*)\s*,",
                preceding,
            )
            if state_match:
                name = state_match.group(1)
                result.symbols.append(
                    Symbol(
                        name,
                        "state",
                        "unknown",
                        line,
                        f"useState({match.group(1).strip()})",
                    )
                )

        for match in re.finditer(
            r"\bon([A-Z][A-Za-z0-9]*)\s*=\s*(\{[^}]*\}|['\"][^'\"]*['\"])",
            content,
            re.DOTALL,
        ):
            line = content.count("\n", 0, match.start()) + 1
            expression = re.sub(r"\s+", " ", match.group(2).strip())
            component = self._owning_react_component(content, match.start())
            name = f"{component}.{match.group(1)}" if component else f"on{match.group(1)}"
            result.symbols.append(
                Symbol(
                    name,
                    "event-handler",
                    "unknown",
                    line,
                    f"{match.group(0).strip()}::{expression}",
                )
            )

        for match in re.finditer(
            r"\b(data-testid|aria-[A-Za-z-]+|role)\s*=\s*(?:['\"]([^'\"]+)['\"]|\{['\"]([^'\"]+)['\"]\})",
            content,
            re.IGNORECASE,
        ):
            attribute = match.group(1)
            value = match.group(2) or match.group(3) or ""
            line = content.count("\n", 0, match.start()) + 1
            result.symbols.append(
                Symbol(
                    f"{attribute}:{value}",
                    "accessibility",
                    "unknown",
                    line,
                    match.group(0).strip(),
                )
            )

        # Capture JSX attributes with dynamic expressions and attributes
        # that are absent in one revision. Static-only regexes miss both cases.
        for tag_match in re.finditer(
            r"<([A-Za-z][A-Za-z0-9.-]*)([^<>]*?)>",
            content,
            re.DOTALL,
        ):
            tag = tag_match.group(1)
            attributes = tag_match.group(2)
            for attribute_match in re.finditer(
                r"(?:^|\s)([A-Za-z_:][A-Za-z0-9_.:-]*)"
                r"\s*=\s*(\{[^{}]*(?:\{[^{}]*\}[^{}]*)*\}|\"[^\"]*\"|'[^']*')",
                attributes,
                re.DOTALL,
            ):
                attribute = attribute_match.group(1)
                expression = re.sub(r"\s+", " ", attribute_match.group(2).strip())
                absolute_offset = tag_match.start() + tag_match.group(0).find(
                    attribute_match.group(0)
                )
                line = content.count("\n", 0, absolute_offset) + 1
                component = self._owning_react_component(content, tag_match.start())
                name = (
                    f"{component}.{tag}.{attribute}:{expression}"
                    if component
                    else f"{tag}.{attribute}:{expression}"
                )
                result.symbols.append(
                    Symbol(
                        name,
                        "jsx-attribute",
                        "unknown",
                        line,
                        f"<{tag} {attribute}={expression}>",
                    )
                )

        for match in re.finditer(
            r"</?([A-Z][A-Za-z0-9]*|[a-z][A-Za-z0-9-]*)\b",
            content,
        ):
            line = content.count("\n", 0, match.start()) + 1
            name = match.group(1)
            result.symbols.append(
                Symbol(
                    name,
                    "jsx-element",
                    "unknown",
                    line,
                    f"<{name}>",
                )
            )

        class_pattern = re.compile(r"\b(?:export\s+(?:default\s+)?)?(?:abstract\s+)?class\s+([A-Za-z_$][\w$]*)")
        for match in class_pattern.finditer(content):
            result.symbols.append(
                Symbol(match.group(1), "class", "unknown", content.count("\n", 0, match.start()) + 1, match.group(0).strip())
            )

        function_pattern = re.compile(
            r"(?m)^[\t ]*(?:export\s+(?:default\s+)?)?(?:async\s+)?function\s+([A-Za-z_$][\w$]*)\s*\(([^)]*)\)",
        )
        arrow_pattern = re.compile(
            r"(?m)^[\t ]*(?:export\s+(?:default\s+)?)?(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*(?::\s*[^{=]+)?=\s*(?:async\s*)?(?:\([^)]*\)|[A-Za-z_$][\w$]*)\s*=>",
        )
        nested_arrow_pattern = re.compile(
            r"(?m)^[\t ]*(?:export\s+(?:default\s+)?)?"
            r"(?:const|let|var)\s+([A-Za-z_$][\w$]*)"
            r"\s*(?::\s*[^{=]+)?=\s*(?:async\s*)?"
            r"(?:\([^;{}]*\)|[A-Za-z_$][\w$]*)\s*=>",
        )
        component_pattern = re.compile(
            r"(?m)^[\t ]*(?:export\s+(?:default\s+)?)?(?:const|function)\s+([A-Z][A-Za-z0-9_$]*)",
        )

        seen: set[tuple[str, str]] = set()
        for pattern, symbol_type in (
            (function_pattern, "function"),
            (nested_arrow_pattern, "function"),
            (component_pattern, "component"),
        ):
            for match in pattern.finditer(content):
                name = match.group(1)
                key = (name, symbol_type)
                if key in seen:
                    continue
                seen.add(key)
                line = content.count("\n", 0, match.start()) + 1
                signature = match.group(0).strip()
                if pattern is nested_arrow_pattern:
                    signature = self._typescript_arrow_signature(content, match)
                result.symbols.append(
                    Symbol(name, symbol_type, "unknown", line, signature)
                )

        class_header_pattern = re.compile(
            r"\b(?:export\s+(?:default\s+)?)?(?:abstract\s+)?class\s+[A-Za-z_$][\w$]*"
            r"(?:\s+extends\s+[A-Za-z_$][\w$]*)?\s*\{"
        )
        method_pattern = re.compile(
            r"\b([A-Za-z_$][\w$]*)\s*\(([^)]*)\)\s*(?::\s*[^{]+)?\{([^}]*)\}"
        )
        for class_match in class_header_pattern.finditer(content):
            opening_brace = class_match.end() - 1
            depth = 1
            closing_brace = len(content)
            for index in range(opening_brace + 1, len(content)):
                if content[index] == "{":
                    depth += 1
                elif content[index] == "}":
                    depth -= 1
                    if depth == 0:
                        closing_brace = index
                        break
            body = content[opening_brace + 1:closing_brace]
            body_offset = opening_brace + 1
            for method_match in method_pattern.finditer(body):
                name = method_match.group(1)
                if name in {"if", "for", "while", "switch", "catch"}:
                    continue
                key = (name, "method")
                if key in seen:
                    continue
                seen.add(key)
                line = content.count("\n", 0, body_offset + method_match.start()) + 1
                signature = (
                    f"{method_match.group(1)}({method_match.group(2)}) "
                    f"{{{method_match.group(3).strip()}}}"
                )
                result.symbols.append(
                    Symbol(
                        name,
                        "method",
                        "unknown",
                        line,
                        signature,
                    )
                )

        route_pattern = re.compile(
            r"\b([A-Za-z_$][\w$]*(?:\.[A-Za-z_$][\w$]*)*)\.(get|post|put|patch|delete)\s*\(\s*['\"]([^'\"]+)['\"]",
            re.IGNORECASE,
        )
        framework_routes = {"get", "post", "put", "patch", "delete"}
        for match in route_pattern.finditer(content):
            method = match.group(2).lower()
            if method not in framework_routes:
                continue
            result.routes.append(
                ApiRoute(
                    method.upper(),
                    match.group(3),
                    "express",
                    content.count("\n", 0, match.start()) + 1,
                )
            )
        return result

    @staticmethod
    def _owning_react_component(content: str, offset: int) -> str | None:
        declarations = list(
            re.finditer(
                r"\b(?:export\s+(?:default\s+)?)?"
                r"(?:function\s+([A-Z][A-Za-z0-9_$]*)"
                r"|(?:const|let|var)\s+([A-Z][A-Za-z0-9_$]*)"
                r"\s*(?::[^=]+)?=)",
                content[:offset],
            )
        )
        if not declarations:
            return None
        match = declarations[-1]
        return match.group(1) or match.group(2)

    @staticmethod
    def _typescript_arrow_signature(content: str, match: re.Match) -> str:
        prefix = match.group(0).strip()
        arrow = content.find("=>", match.start(), match.end() + 256)
        if arrow < 0:
            return prefix
        brace = content.find("{", arrow, arrow + 512)
        if brace < 0:
            return prefix
        depth = 1
        for index in range(brace + 1, len(content)):
            if content[index] == "{":
                depth += 1
            elif content[index] == "}":
                depth -= 1
                if depth == 0:
                    body = re.sub(r"\s+", " ", content[match.start():index + 1].strip())
                    return body
        return prefix

    def _extract_java(self, path: str, content: str) -> SourceAnalysisResult:
        result = SourceAnalysisResult()

        for match in re.finditer(r"^\s*import\s+([^;]+);", content, re.MULTILINE):
            line = content.count("\n", 0, match.start()) + 1
            result.imports.append(ImportReference(match.group(1).strip(), match.group(1).strip(), line))

        class_pattern = re.compile(
            r"\b(?:public\s+|protected\s+|private\s+)?(?:abstract\s+|final\s+)?(?:class|interface|enum)\s+([A-Za-z_$][\w$]*)"
        )
        for match in class_pattern.finditer(content):
            result.symbols.append(
                Symbol(match.group(1), "class", "unknown", content.count("\n", 0, match.start()) + 1, match.group(0).strip())
            )

        method_pattern = re.compile(
            r"(?m)^\s*(?:public|protected|private)\s+(?:(?:static)\s+)?(?:<[^>]+>\s+)?"
            r"([\w.<>\[\], ?]+)\s+([A-Za-z_$][\w$]*)\s*\(([^)]*)\)\s*(?:throws\s+[^{]+)?\{"
        )
        for match in method_pattern.finditer(content):
            name = match.group(2)
            signature = match.group(0).strip().rstrip("{").strip()
            result.symbols.append(
                Symbol(name, "method", "unknown", content.count("\n", 0, match.start()) + 1, signature)
            )

        mapping_pattern = re.compile(
            r"@(?:Get|Post|Put|Patch|Delete)Mapping(?:\s*\(\s*(?:value\s*=|path\s*=)?\s*[\"']([^\"']*)[\"'])?",
            re.IGNORECASE,
        )
        for match in mapping_pattern.finditer(content):
            annotation = match.group(0).lower()
            method = next(
                (word for word in ("get", "post", "put", "patch", "delete") if f"@{word}" in annotation),
                "ANY",
            )
            result.routes.append(
                ApiRoute(
                    method.upper(),
                    match.group(1) or "",
                    "java-spring",
                    content.count("\n", 0, match.start()) + 1,
                )
            )
        return result

    def _extract_config(self, path: str, content: str) -> SourceAnalysisResult:
        result = SourceAnalysisResult()
        suffix = Path(path).suffix.lower()
        name = Path(path).name.lower()
        keys: list[tuple[str, int]] = []

        if suffix == ".json":
            try:
                import json
                value = json.loads(content)
                if isinstance(value, dict):
                    for key in value:
                        keys.append((str(key), 1))
            except json.JSONDecodeError as exc:
                return SourceAnalysisResult(
                    status="partial",
                    warnings=[f"JSON configuration could not be parsed: {exc.msg} (line {exc.lineno})."],
                )
        else:
            for line_number, line in enumerate(content.splitlines(), start=1):
                stripped = line.strip()
                if not stripped or stripped.startswith("#"):
                    continue
                if suffix in {".yaml", ".yml"}:
                    match = re.match(r"^([A-Za-z0-9_.-]+)\s*:", stripped)
                elif suffix == ".xml":
                    match = re.match(r"<([A-Za-z0-9_.:-]+)", stripped)
                elif suffix == ".properties":
                    match = re.match(r"^([^=!:#]+?)\s*[=:]", stripped)
                else:
                    match = re.match(r"^([A-Za-z0-9_.-]+)\s*=|^\[([^\]]+)\]", stripped)
                if match:
                    keys.append((next((group for group in match.groups() if group), ""), line_number))

        for key, line in keys:
            result.symbols.append(Symbol(key, "configuration", "unknown", line, f"{name}:{key}"))
        return result

    def _compare(
        self,
        before: SourceAnalysisResult,
        after: SourceAnalysisResult,
        added_deleted_only: str | None = None,
    ) -> SourceAnalysisResult:
        before_symbols = {
            (item.type, item.name): item for item in before.symbols
        }
        after_symbols = {
            (item.type, item.name): item for item in after.symbols
        }
        changed_symbols: list[Symbol] = []

        for key, old in before_symbols.items():
            if key not in after_symbols:
                if added_deleted_only == "added":
                    continue
                changed_symbols.append(
                    Symbol(old.name, old.type, "deleted", old.line, old.signature)
                )

        for key, new in after_symbols.items():
            if key not in before_symbols:
                if added_deleted_only == "deleted":
                    continue
                changed_symbols.append(
                    Symbol(new.name, new.type, "added", new.line, new.signature)
                )
            else:
                old = before_symbols[key]
                if old.signature != new.signature:
                    changed_symbols.append(
                        Symbol(new.name, new.type, "modified", new.line, new.signature)
                    )

        imports = after.imports if after.imports else before.imports
        routes = after.routes if after.routes else before.routes
        status = "completed"
        warnings = list(dict.fromkeys([*before.warnings, *after.warnings]))
        if before.status == "partial" or after.status == "partial":
            status = "partial"
        if before.status == "unsupported" or after.status == "unsupported":
            status = "unsupported"

        return SourceAnalysisResult(
            symbols=changed_symbols,
            imports=imports,
            routes=routes,
            status=status,
            warnings=warnings,
        )
