from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

from ote.cli import main
from tests.git_helper import git_executable


GIT = git_executable()


def git(repo: Path, *args: str) -> str:
    return subprocess.run(
        [GIT, *args],
        cwd=repo,
        capture_output=True,
        text=True,
        check=True,
        shell=False,
    ).stdout.strip()


def test_cli_writes_valid_json(tmp_path: Path):
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init")
    git(repo, "config", "user.name", "OTE Test")
    git(repo, "config", "user.email", "ote@example.invalid")
    (repo / "app.py").write_text("def first():\n    return 1\n", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-m", "base")
    base = git(repo, "rev-parse", "HEAD")
    (repo / "app.py").write_text("def first(value):\n    return value\n", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-m", "head")
    head = git(repo, "rev-parse", "HEAD")
    output = tmp_path / "changes.json"

    exit_code = main(
        [
            "analyze-changes",
            "--repo",
            str(repo),
            "--base",
            base,
            "--head",
            head,
            "--output",
            str(output),
        ]
    )

    assert exit_code == 0
    report = json.loads(output.read_text(encoding="utf-8"))
    assert report["baseline_commit"] == base
    assert report["target_commit"] == head
