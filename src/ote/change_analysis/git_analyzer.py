from __future__ import annotations

import json
import os
import shutil
import subprocess
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Iterable, Sequence

from ote.errors import GitRepositoryError, InvalidCommitError, MissingBaselineError
from ote.source_analysis.analyzer import SourceCodeAnalyzer


MAX_DIFF_BYTES = 2 * 1024 * 1024


@dataclass(frozen=True)
class CommitMetadata:
    sha: str
    parents: list[str]
    author_name: str
    author_email: str
    authored_at: str
    subject: str

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class DiffHunk:
    header: str
    lines: list[str]

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class ChangedFile:
    path: str
    change_type: str
    old_path: str | None = None
    is_binary: bool = False
    is_source: bool = False
    is_configuration: bool = False
    added_lines: int = 0
    deleted_lines: int = 0
    diff_hunks: list[DiffHunk] = field(default_factory=list)
    changed_symbols: list[dict] = field(default_factory=list)
    imports: list[dict] = field(default_factory=list)
    api_routes: list[dict] = field(default_factory=list)
    analysis_status: str = "completed"
    analysis_warnings: list[str] = field(default_factory=list)


class GitChangeAnalyzer:
    def __init__(
        self,
        repository: str | os.PathLike[str],
        git_executable: str | None = None,
        max_diff_bytes: int = MAX_DIFF_BYTES,
    ) -> None:
        self.repository = Path(repository).expanduser().resolve()
        self.max_diff_bytes = max_diff_bytes
        self.git_executable = git_executable or shutil.which("git")
        if not self.git_executable:
            candidates = []
            local_app_data = os.environ.get("LOCALAPPDATA")
            if local_app_data:
                candidates.append(
                    Path(local_app_data) / "Programs" / "Git" / "cmd" / "git.exe"
                )
            candidates.extend(
                (
                    Path(os.environ.get("ProgramFiles", "C:/Program Files"))
                    / "Git" / "cmd" / "git.exe",
                    Path(os.environ.get("ProgramFiles(x86)", "C:/Program Files (x86)"))
                    / "Git" / "cmd" / "git.exe",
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

    def run_git(
        self,
        arguments: Sequence[str],
        *,
        capture_output: bool = True,
        text: bool = True,
        check: bool = True,
    ) -> subprocess.CompletedProcess:
        command = [self.git_executable, *arguments]
        try:
            return subprocess.run(
                command,
                cwd=self.repository,
                capture_output=capture_output,
                text=text,
                encoding="utf-8" if text else None,
                errors="replace" if text else None,
                check=check,
                shell=False,
            )
        except subprocess.CalledProcessError as exc:
            stderr = exc.stderr.strip() if exc.stderr else ""
            raise GitRepositoryError(
                f"Git command failed: {' '.join(arguments)}"
                + (f"\n{stderr}" if stderr else "")
            ) from exc
        except OSError as exc:
            raise GitRepositoryError(f"Unable to execute Git: {exc}") from exc

    def validate_repository(self) -> None:
        if not self.repository.is_dir():
            raise GitRepositoryError(
                f"Repository path does not exist or is not a directory: {self.repository}"
            )
        result = self.run_git(
            ["rev-parse", "--is-inside-work-tree"],
            check=False,
        )
        if result.returncode != 0 or result.stdout.strip() != "true":
            raise GitRepositoryError(
                f"Not a Git repository or work tree: {self.repository}"
            )

    def resolve_commit(self, reference: str, label: str) -> str:
        if not reference or not reference.strip():
            if label == "baseline":
                raise MissingBaselineError("Baseline commit reference is required.")
            raise InvalidCommitError("Target commit reference is required.")
        if "\x00" in reference or "\n" in reference or "\r" in reference:
            raise InvalidCommitError(f"Invalid {label} commit reference.")
        result = self.run_git(
            ["rev-parse", "--verify", f"{reference}^{{commit}}"],
            check=False,
        )
        if result.returncode != 0:
            if label == "baseline":
                raise MissingBaselineError(
                    f"Baseline commit does not exist or is not reachable: {reference}"
                )
            raise InvalidCommitError(
                f"Target commit does not exist or is not reachable: {reference}"
            )
        sha = result.stdout.strip()
        if not sha:
            raise InvalidCommitError(f"Could not resolve {label} commit: {reference}")
        return sha

    def is_shallow(self) -> bool:
        result = self.run_git(["rev-parse", "--is-shallow-repository"], check=False)
        return result.returncode == 0 and result.stdout.strip() == "true"

    def analyze(self, baseline: str, target: str) -> dict:
        self.validate_repository()
        baseline_sha = self.resolve_commit(baseline, "baseline")
        target_sha = self.resolve_commit(target, "target")

        warnings: list[str] = []
        if self.is_shallow():
            warnings.append(
                "Repository is shallow; multiple-commit history may be incomplete."
            )

        merge_bases = self.run_git(
            ["merge-base", baseline_sha, target_sha], check=False
        )
        if merge_bases.returncode != 0:
            warnings.append(
                "Baseline and target do not share a merge base; diff may be unreliable."
            )

        commits = self._get_commits(baseline_sha, target_sha, warnings)
        name_status = self.run_git(
            [
                "diff",
                "--name-status",
                "-z",
                "--find-renames",
                "--find-copies",
                baseline_sha,
                target_sha,
                "--",
            ]
        ).stdout
        numstat = self._get_numstat(baseline_sha, target_sha)

        changed_files = self._parse_name_status(name_status)
        source_analyzer = SourceCodeAnalyzer(self)

        for changed in changed_files:
            counts = numstat.get((changed.old_path or changed.path, changed.path), (0, 0))
            changed.added_lines, changed.deleted_lines = counts

            if changed.is_binary:
                changed.analysis_status = "binary"
                changed.analysis_warnings.append(
                    "Binary file; source and diff analysis is not applicable."
                )
                continue

            hunks = self._get_diff_hunks(changed, baseline_sha, target_sha)
            changed.diff_hunks = hunks
            if self._diff_would_be_large(changed, baseline_sha, target_sha):
                changed.analysis_status = "partial"
                changed.analysis_warnings.append(
                    f"Diff exceeds {self.max_diff_bytes} bytes; hunks were truncated."
                )

            symbol_result = source_analyzer.analyze_changed_file(
                changed,
                baseline_sha,
                target_sha,
            )
            changed.changed_symbols = [item.to_dict() for item in symbol_result.symbols]
            changed.imports = [item.to_dict() for item in symbol_result.imports]
            changed.api_routes = [item.to_dict() for item in symbol_result.routes]
            if symbol_result.status != "completed":
                changed.analysis_status = symbol_result.status
                changed.analysis_warnings.extend(symbol_result.warnings)

        return {
            "schema_version": "1.0",
            "baseline_commit": baseline_sha,
            "target_commit": target_sha,
            "baseline_reference": baseline,
            "target_reference": target,
            "repository": str(self.repository),
            "is_shallow": self.is_shallow(),
            "commit_count": len(commits),
            "commits": [commit.to_dict() for commit in commits],
            "changed_files": [self._changed_file_to_dict(file) for file in changed_files],
            "analysis_status": "completed",
            "warnings": warnings,
        }

    def _parse_name_status(self, raw: str) -> list[ChangedFile]:
        if not raw:
            return []
        tokens = raw.split("\0")
        index = 0
        result: list[ChangedFile] = []
        while index < len(tokens):
            status = tokens[index]
            if not status:
                index += 1
                continue
            code = status[:1]
            if code in {"R", "C"}:
                old_path = tokens[index + 1] if index + 1 < len(tokens) else None
                path = tokens[index + 2] if index + 2 < len(tokens) else old_path
                index += 3
                change_type = "renamed" if code == "R" else "copied"
            else:
                old_path = None
                path = tokens[index + 1] if index + 1 < len(tokens) else ""
                index += 2
                change_type = {
                    "A": "added",
                    "M": "modified",
                    "D": "deleted",
                    "T": "modified",
                    "U": "modified",
                }.get(code, "modified")
            if not path:
                continue
            binary = self._is_binary_path(path)
            file_type = self._classify_file(path)
            result.append(
                ChangedFile(
                    path=path,
                    change_type=change_type,
                    old_path=old_path,
                    is_binary=binary,
                    is_source=file_type["is_source"],
                    is_configuration=file_type["is_configuration"],
                )
            )
        return result

    def _get_numstat(self, baseline: str, target: str) -> dict[tuple[str, str], tuple[int, int]]:
        raw = self.run_git(
            ["diff", "--numstat", "-z", "--find-renames", baseline, target, "--"]
        ).stdout
        output: dict[tuple[str, str], tuple[int, int]] = {}
        tokens = raw.split("\0")
        index = 0
        while index < len(tokens):
            record = tokens[index]
            index += 1
            if not record:
                continue
            fields = record.split("\t")
            if len(fields) >= 3:
                added_raw, deleted_raw, path = fields
                try:
                    added = int(added_raw)
                    deleted = int(deleted_raw)
                except ValueError:
                    continue
                output[(path, path)] = (added, deleted)
            elif len(fields) == 2:
                added_raw, deleted_raw = fields
                if index + 1 < len(tokens):
                    old_path = tokens[index]
                    new_path = tokens[index + 1]
                    index += 2
                    try:
                        added = int(added_raw)
                        deleted = int(deleted_raw)
                    except ValueError:
                        continue
                    output[(old_path, new_path)] = (added, deleted)
        return output

    def _get_diff_hunks(
        self,
        changed: ChangedFile,
        baseline: str,
        target: str,
    ) -> list[DiffHunk]:
        if changed.is_binary:
            return []
        path_args = (
            [changed.old_path, changed.path]
            if changed.change_type == "renamed" and changed.old_path
            else [changed.path]
        )
        result = self.run_git(
            [
                "diff",
                "--no-ext-diff",
                "--unified=5",
                "--text",
                baseline,
                target,
                "--",
                *path_args,
            ]
        ).stdout
        if len(result.encode("utf-8", errors="replace")) > self.max_diff_bytes:
            result = result.encode("utf-8", errors="replace")[
                : self.max_diff_bytes
            ].decode("utf-8", errors="replace")

        hunks: list[DiffHunk] = []
        current_header: str | None = None
        current_lines: list[str] = []
        for line in result.splitlines():
            if line.startswith("@@"):
                if current_header is not None:
                    hunks.append(DiffHunk(current_header, current_lines))
                current_header = line
                current_lines = []
            elif current_header is not None:
                if line.startswith(("diff --git", "--- ", "+++ ")):
                    continue
                current_lines.append(line)
        if current_header is not None:
            hunks.append(DiffHunk(current_header, current_lines))
        return hunks

    def _diff_would_be_large(
        self,
        changed: ChangedFile,
        baseline: str,
        target: str,
    ) -> bool:
        path_args = [changed.path]
        if changed.change_type == "renamed" and changed.old_path:
            path_args = [changed.old_path, changed.path]
        result = self.run_git(
            [
                "diff",
                "--no-ext-diff",
                "--unified=5",
                "--text",
                baseline,
                target,
                "--",
                *path_args,
            ],
        ).stdout
        return len(result.encode("utf-8", errors="replace")) > self.max_diff_bytes

    def _get_commits(
        self,
        baseline: str,
        target: str,
        warnings: list[str],
    ) -> list[CommitMetadata]:
        rev_result = self.run_git(
            ["rev-list", "--reverse", f"{baseline}..{target}"], check=False
        )
        if rev_result.returncode != 0:
            warnings.append("Could not enumerate commits between baseline and target.")
            return []
        commits: list[CommitMetadata] = []
        for sha in rev_result.stdout.splitlines():
            if not sha:
                continue
            fields = self.run_git(
                [
                    "show",
                    "-s",
                    "--format=%H%x1f%P%x1f%an%x1f%ae%x1f%aI%x1f%s",
                    sha,
                ]
            ).stdout.strip()
            parts = fields.split("\x1f")
            if len(parts) < 6:
                warnings.append(f"Commit metadata was incomplete for {sha}.")
                continue
            parents = parts[1].split() if parts[1] else []
            if len(parents) > 1:
                warnings.append(
                    f"Merge commit {sha} was included; base-to-target diff is already flattened."
                )
            commits.append(
                CommitMetadata(
                    sha=parts[0],
                    parents=parents,
                    author_name=parts[2],
                    author_email=parts[3],
                    authored_at=parts[4],
                    subject=parts[5],
                )
            )
        return commits

    def read_file_at_commit(self, commit: str, path: str) -> str | None:
        result = self.run_git(
            ["show", f"{commit}:{path}"],
            text=True,
            check=False,
        )
        if result.returncode != 0:
            return None
        return result.stdout

    def _is_binary_path(self, path: str) -> bool:
        suffix = Path(path).suffix.lower()
        binary_suffixes = {
            ".png", ".jpg", ".jpeg", ".gif", ".pdf", ".zip", ".gz", ".tar",
            ".exe", ".dll", ".so", ".dylib", ".class", ".jar", ".woff",
            ".woff2", ".ico", ".mp3", ".mp4", ".bin",
        }
        if suffix in binary_suffixes:
            return True
        return False

    def _classify_file(self, path: str) -> dict:
        suffix = Path(path).suffix.lower()
        source_suffixes = {
            ".ts", ".tsx", ".js", ".jsx", ".java", ".py", ".css",
            ".scss", ".html", ".htm", ".cs", ".go", ".rs",
        }
        config_names = {
            "package.json", "pom.xml", "config.properties", "settings.json",
            ".env", ".env.example",
        }
        config_suffixes = {
            ".json", ".yaml", ".yml", ".toml", ".ini", ".properties",
            ".xml", ".config", ".conf",
        }
        name = Path(path).name.lower()
        return {
            "is_source": suffix in source_suffixes,
            "is_configuration": name in config_names or suffix in config_suffixes,
        }

    def _changed_file_to_dict(self, file: ChangedFile) -> dict:
        return {
            "path": file.path,
            "change_type": file.change_type,
            "old_path": file.old_path,
            "is_binary": file.is_binary,
            "is_source": file.is_source,
            "is_configuration": file.is_configuration,
            "added_lines": file.added_lines,
            "deleted_lines": file.deleted_lines,
            "diff_hunks": [hunk.to_dict() for hunk in file.diff_hunks],
            "changed_symbols": file.changed_symbols,
            "imports": file.imports,
            "api_routes": file.api_routes,
            "analysis_status": file.analysis_status,
            "warnings": file.analysis_warnings,
        }
