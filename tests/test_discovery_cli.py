from __future__ import annotations

import json
import subprocess
from pathlib import Path

from ote.cli import main
from tests.git_helper import git_executable


GIT = git_executable()


def test_discover_tests_cli(tmp_path: Path):
    repo = tmp_path / "automation"
    repo.mkdir()
    subprocess.run([GIT, "init"], cwd=repo, check=True, capture_output=True)
    subprocess.run([GIT, "config", "user.name", "OTE Test"], cwd=repo, check=True)
    subprocess.run([GIT, "config", "user.email", "ote@example.invalid"], cwd=repo, check=True)
    (repo / "login.feature").write_text(
        "Feature: Authentication\n"
        "  Scenario: valid login\n"
        "    Given login is ready\n",
        encoding="utf-8",
    )
    subprocess.run([GIT, "add", "-A"], cwd=repo, check=True)
    subprocess.run([GIT, "commit", "-m", "test"], cwd=repo, check=True, capture_output=True)
    output = tmp_path / "inventory.json"
    database = tmp_path / "inventory.sqlite3"

    exit_code = main(
        [
            "discover-tests",
            "--repo",
            str(repo),
            "--output",
            str(output),
            "--database",
            str(database),
        ]
    )

    assert exit_code == 0
    inventory = json.loads(output.read_text(encoding="utf-8"))
    assert inventory["test_count"] == 1
    assert inventory["tests"][0]["test_name"] == "valid login"
    assert database.is_file()
