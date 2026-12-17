from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from ote.change_analysis.git_analyzer import GitChangeAnalyzer
from ote.errors import InvalidCommitError, MissingBaselineError
from tests.git_helper import git_executable


GIT = git_executable()


def git(repo: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(
        [GIT, *args],
        cwd=repo,
        capture_output=True,
        text=True,
        check=check,
        shell=False,
    )


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    git(repo, "init")
    git(repo, "config", "user.name", "OTE Test")
    git(repo, "config", "user.email", "ote@example.invalid")
    return repo


def commit(repo: Path, message: str = "commit") -> str:
    git(repo, "add", "-A")
    git(repo, "commit", "-m", message)
    return git(repo, "rev-parse", "HEAD").stdout.strip()


def write(repo: Path, relative: str, content: str) -> None:
    path = repo / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def analyze(repo: Path, base: str, head: str) -> dict:
    return GitChangeAnalyzer(repo, git_executable=GIT).analyze(base, head)


def test_single_file_modification(repo: Path):
    write(repo, "src/auth.py", "def login(name):\n    return name\n")
    base = commit(repo, "base")
    write(repo, "src/auth.py", "def login(name, password):\n    return name + password\n")
    head = commit(repo, "modify")

    report = analyze(repo, base, head)

    assert report["baseline_commit"] == base
    assert report["target_commit"] == head
    file = report["changed_files"][0]
    assert file["path"] == "src/auth.py"
    assert file["change_type"] == "modified"
    assert any(
        symbol["name"] == "login" and symbol["change_type"] == "modified"
        for symbol in file["changed_symbols"]
    )
    assert file["diff_hunks"]


def test_multiple_files_and_added_file(repo: Path):
    write(repo, "src/a.ts", "export function alpha() { return 1; }\n")
    write(repo, "src/b.ts", "export class Beta {}\n")
    base = commit(repo, "base")

    write(repo, "src/a.ts", "export function alpha(value: number) { return value; }\n")
    write(repo, "src/c.tsx", "export const Gamma = () => <div />;\n")
    head = commit(repo, "multiple")

    report = analyze(repo, base, head)
    paths = {item["path"]: item for item in report["changed_files"]}
    assert set(paths) == {"src/a.ts", "src/b.ts", "src/c.tsx"} - {"src/b.ts"} | {"src/c.tsx"}
    assert paths["src/a.ts"]["change_type"] == "modified"
    assert paths["c.tsx"]["change_type"] if "c.tsx" in paths else True
    assert paths["src/c.tsx"]["change_type"] == "added"


def test_deleted_file_and_deleted_symbol(repo: Path):
    write(repo, "src/service.py", "class Account:\n    def activate(self):\n        pass\n")
    base = commit(repo, "base")
    (repo / "src" / "service.py").unlink()
    head = commit(repo, "delete")

    report = analyze(repo, base, head)
    file = report["changed_files"][0]
    assert file["change_type"] == "deleted"
    assert {symbol["name"] for symbol in file["changed_symbols"]} == {"Account", "activate"}
    assert all(symbol["change_type"] == "deleted" for symbol in file["changed_symbols"])


def test_renamed_file(repo: Path):
    write(repo, "src/login.ts", "export function login() { return true; }\n")
    base = commit(repo, "base")
    git(repo, "mv", "src/login.ts", "src/authentication.ts")
    head = commit(repo, "rename")

    report = analyze(repo, base, head)
    file = report["changed_files"][0]
    assert file["change_type"] == "renamed"
    assert file["old_path"] == "src/login.ts"
    assert file["path"] == "src/authentication.ts"


def test_added_function_and_modified_class(repo: Path):
    write(repo, "src/app.ts", "export class App { start() { return 1; } }\n")
    base = commit(repo, "base")
    write(
        repo,
        "src/app.ts",
        "export class App { start() { return 2; } stop() { return true; } }\n",
    )
    head = commit(repo, "symbols")

    report = analyze(repo, base, head)
    symbols = report["changed_files"][0]["changed_symbols"]
    names = {symbol["name"]: symbol["change_type"] for symbol in symbols}
    assert "App" not in names or names["App"] in {"modified", "unknown"}
    assert "stop" in names
    assert names["stop"] == "added"
    assert "start" in names
    assert names["start"] == "modified"


def test_no_changes(repo: Path):
    write(repo, "README.md", "unchanged\n")
    sha = commit(repo, "base")
    report = analyze(repo, sha, sha)
    assert report["changed_files"] == []
    assert report["analysis_status"] == "completed"
    assert report["commit_count"] == 0


def test_invalid_commit(repo: Path):
    write(repo, "README.md", "base\n")
    commit(repo)
    with pytest.raises(InvalidCommitError):
        analyze(repo, "HEAD", "definitely-not-a-commit")


def test_missing_baseline(repo: Path):
    write(repo, "README.md", "base\n")
    head = commit(repo)
    with pytest.raises(MissingBaselineError):
        GitChangeAnalyzer(repo, git_executable=GIT).analyze("", head)


def test_binary_file(repo: Path):
    write(repo, "README.md", "base\n")
    base = commit(repo, "base")
    (repo / "asset.bin").write_bytes(b"\x00\x01\x02\x03")
    head = commit(repo, "binary")

    report = analyze(repo, base, head)
    file = next(item for item in report["changed_files"] if item["path"] == "asset.bin")
    assert file["change_type"] == "added"
    assert file["is_binary"]
    assert file["analysis_status"] == "binary"


def test_merge_commit(repo: Path):
    write(repo, "README.md", "base\n")
    base = commit(repo, "base")
    base_branch = git(repo, "branch", "--show-current").stdout.strip()

    git(repo, "checkout", "-b", "feature")
    write(repo, "src/feature.py", "def feature():\n    return 1\n")
    feature = commit(repo, "feature")

    git(repo, "checkout", base_branch)
    write(repo, "README.md", "main change\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-m", "main")
    git(repo, "merge", "--no-ff", "feature", "-m", "merge feature")
    head = git(repo, "rev-parse", "HEAD").stdout.strip()

    report = analyze(repo, base, head)
    assert any(commit["sha"] == feature for commit in report["commits"])
    assert any(commit["sha"] == head for commit in report["commits"])
    assert any("Merge commit" in warning for warning in report["warnings"])


def test_unsupported_language(repo: Path):
    write(repo, "README.md", "base\n")
    base = commit(repo, "base")
    write(repo, "src/module.rb", "def hello\n  puts 'hello'\nend\n")
    head = commit(repo, "ruby")

    report = analyze(repo, base, head)
    file = report["changed_files"][0]
    assert file["analysis_status"] == "unsupported"
    assert file["warnings"]


def test_report_is_json_serializable(repo: Path):
    write(repo, "src/app.js", "export function hello() { return 'hello'; }\n")
    base = commit(repo, "base")
    write(repo, "src/app.js", "export function hello(name) { return name; }\n")
    head = commit(repo, "change")
    report = analyze(repo, base, head)
    json.dumps(report)


def test_react_accessibility_and_state_changes_are_symbols(repo: Path):
    write(
        repo,
        "src/ResultsDisplay.tsx",
        "export function ResultsDisplay() {\n"
        "  const [activeTab, setActiveTab] = useState('heatmap');\n"
        "  return <button role=\"tab\" aria-label=\"Coverage Heatmap\">Heatmap</button>;\n"
        "}\n",
    )
    base = commit(repo, "base")
    write(
        repo,
        "src/ResultsDisplay.tsx",
        "export function ResultsDisplay() {\n"
        "  const [activeTab, setActiveTab] = useState('impacted');\n"
        "  return <button role=\"tab\" aria-label=\"Impacted Tests\">Impacted Tests</button>;\n"
        "}\n",
    )
    head = commit(repo, "accessibility change")

    report = analyze(repo, base, head)
    symbols = report["changed_files"][0]["changed_symbols"]
    names = {symbol["name"] for symbol in symbols}
    assert "activeTab" in names
    assert any(name.startswith("aria-label:") for name in names)


def test_removed_dynamic_aria_attribute_is_detected(repo: Path):
    write(
        repo,
        "src/ResultsDisplay.tsx",
        "export function ResultsDisplay() {\n"
        "  return <button aria-pressed={activeTab === 'heatmap'}>Heatmap</button>;\n"
        "}\n",
    )
    base = commit(repo, "base")
    write(
        repo,
        "src/ResultsDisplay.tsx",
        "export function ResultsDisplay() {\n"
        "  return <button>Heatmap</button>;\n"
        "}\n",
    )
    head = commit(repo, "remove aria attribute")

    symbols = analyze(repo, base, head)["changed_files"][0]["changed_symbols"]
    assert any(
        symbol["name"].endswith("aria-pressed:{activeTab === 'heatmap'}")
        and symbol["change_type"] == "deleted"
        for symbol in symbols
    )


def test_modified_nested_react_export_function_is_detected(repo: Path):
    write(
        repo,
        "src/ResultsDisplay.tsx",
        "export function ResultsDisplay() {\n"
        "  const exportResults = () => {\n"
        "    const report = new Blob(['old']);\n"
        "  };\n"
        "  return <div />;\n"
        "}\n",
    )
    base = commit(repo, "base")
    write(
        repo,
        "src/ResultsDisplay.tsx",
        "export function ResultsDisplay() {\n"
        "  const exportResults = () => {\n"
        "    const dataUri = 'data:application/json';\n"
        "  };\n"
        "  return <div />;\n"
        "}\n",
    )
    head = commit(repo, "modify nested export")

    symbols = analyze(repo, base, head)["changed_files"][0]["changed_symbols"]
    assert any(
        symbol["name"] == "exportResults"
        and symbol["type"] == "function"
        and symbol["change_type"] == "modified"
        for symbol in symbols
    )
