from __future__ import annotations

import re
import os
import shutil
import subprocess
from pathlib import Path
from urllib.parse import urlparse

from ote.errors import OTEError


FULL_SHA_PATTERN = re.compile(r"^[0-9a-fA-F]{40,64}$")


def canonical_repository_identity(identity: str) -> str:
    value = identity.strip()
    if not value:
        raise OTEError("Repository identity must not be empty.")
    if re.fullmatch(r"[^/@:]+@[^:]+:.+", value):
        user_host, repo_path = value.split(":", 1)
        _, host = user_host.split("@", 1)
        value = f"https://{host}/{repo_path}"
    parsed = urlparse(value)
    if parsed.scheme in {"http", "https", "ssh", "git"} and parsed.netloc:
        path = parsed.path.rstrip("/")
        if path.lower().endswith(".git"):
            path = path[:-4]
        return f"https://{parsed.netloc.lower()}{path}".lower()
    return str(Path(value).expanduser().resolve()).casefold()


class GitRevisionValidator:
    def __init__(self, git_executable: str | None = None) -> None:
        self.git = git_executable or shutil.which("git")
        if not self.git:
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
            self.git = next(
                (str(candidate) for candidate in candidates if candidate.is_file()),
                None,
            )
        if not self.git:
            raise OTEError("Git executable was not found.")

    def _run(self, repository: Path, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [self.git, *args],
            cwd=repository,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
            shell=False,
        )

    def repository_identity(self, repository: str | Path) -> tuple[str, str]:
        root = Path(repository).expanduser().resolve()
        if not root.is_dir():
            raise OTEError(f"Git repository path is invalid: {root}")
        remote = self._run(root, "remote", "get-url", "origin")
        if remote.returncode == 0 and remote.stdout.strip():
            return canonical_repository_identity(remote.stdout.strip()), "origin"
        top_level = self._run(root, "rev-parse", "--show-toplevel")
        if top_level.returncode != 0:
            raise OTEError(f"Not a Git work tree: {root}")
        actual_root = Path(top_level.stdout.strip()).resolve()
        if actual_root != root:
            raise OTEError(f"Repository path is not the Git root: {root}")
        return canonical_repository_identity(str(root)), "local_path"

    def validate(
        self,
        repository: str | Path,
        expected_commit: str,
        *,
        expected_identity: str | None,
        baseline_commit: str | None = None,
        require_clean: bool = True,
    ) -> dict:
        root = Path(repository).expanduser().resolve()
        if not root.is_dir():
            raise OTEError(f"Git repository path is invalid: {root}")
        if not FULL_SHA_PATTERN.fullmatch(expected_commit or ""):
            raise OTEError("Expected repository revision must be a full Git commit SHA.")

        top_level = self._run(root, "rev-parse", "--show-toplevel")
        if top_level.returncode != 0:
            raise OTEError(f"Not a Git work tree: {root}")
        actual_root = Path(top_level.stdout.strip()).resolve()
        if actual_root != root:
            raise OTEError(f"Repository path must identify the Git root: {root}")

        actual_commit = self._run(root, "rev-parse", "HEAD")
        head = actual_commit.stdout.strip().lower()
        if actual_commit.returncode != 0 or head != expected_commit.lower():
            raise OTEError(
                f"Repository HEAD mismatch: expected={expected_commit}, "
                f"actual={head or 'unresolved'}"
            )
        commit_exists = self._run(
            root, "cat-file", "-e", f"{expected_commit}^{{commit}}"
        )
        if commit_exists.returncode != 0:
            raise OTEError(f"Expected commit is unavailable: {expected_commit}")

        actual_identity, identity_source = self.repository_identity(root)
        if not expected_identity:
            raise OTEError(
                "Expected repository identity is required; a SHA alone is insufficient."
            )
        expected = canonical_repository_identity(expected_identity)
        if actual_identity != expected:
            raise OTEError(
                f"Repository identity mismatch: expected={expected}, actual={actual_identity}"
            )

        baseline_available = None
        baseline_is_ancestor = None
        if baseline_commit is not None:
            if not FULL_SHA_PATTERN.fullmatch(baseline_commit):
                raise OTEError("Baseline revision must be a full Git commit SHA.")
            baseline = self._run(
                root, "cat-file", "-e", f"{baseline_commit}^{{commit}}"
            )
            if baseline.returncode != 0:
                raise OTEError(f"Baseline commit is unavailable: {baseline_commit}")
            baseline_available = True
            ancestry = self._run(
                root,
                "merge-base",
                "--is-ancestor",
                baseline_commit,
                expected_commit,
            )
            if ancestry.returncode not in {0, 1}:
                raise OTEError("Could not establish baseline commit ancestry.")
            baseline_is_ancestor = ancestry.returncode == 0

        status = self._run(root, "status", "--porcelain", "--untracked-files=all")
        if status.returncode != 0:
            raise OTEError("Could not validate repository worktree state.")
        is_clean = not status.stdout.strip()
        if require_clean and not is_clean:
            raise OTEError("Repository worktree is not clean.")

        return {
            "repository": str(root),
            "repository_identity": actual_identity,
            "identity_source": identity_source,
            "head": head,
            "expected_commit": expected_commit.lower(),
            "baseline_available": baseline_available,
            "baseline_is_ancestor": baseline_is_ancestor,
            "worktree_clean": is_clean,
        }
