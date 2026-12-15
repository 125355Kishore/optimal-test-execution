from __future__ import annotations

import os
import shutil
from pathlib import Path


def git_executable() -> str:
    executable = shutil.which("git")
    if executable:
        return executable
    local_app_data = os.environ.get("LOCALAPPDATA")
    candidates = []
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
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)
    raise RuntimeError("Git is required for OTE tests.")
