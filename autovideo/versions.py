"""Code versions (git commit of each project) recorded with every run, so a reported
video can be traced back to the exact code that produced it."""
from __future__ import annotations

import subprocess
from pathlib import Path

from .config import APP_ROOT, EXTENSIONS_ROOT

PROJECTS = {
    "AutoCreateVideo": APP_ROOT,
    "VideoScript": EXTENSIONS_ROOT / "VideoScript",
}


def _git(repo: Path, *args: str) -> str:
    try:
        return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True,
                              timeout=10, check=True).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def project_version(repo: Path) -> str:
    """'ff6bbca' or 'ff6bbca+chưa commit' (local changes not committed yet)."""
    commit = _git(repo, "rev-parse", "--short", "HEAD")
    if not commit:
        return "không rõ"
    dirty = _git(repo, "status", "--porcelain", "--untracked-files=no")
    return commit + ("+chưa commit" if dirty else "")


def code_versions() -> dict[str, str]:
    return {name: project_version(path) for name, path in PROJECTS.items()}


def version_label(versions: dict[str, str] | None) -> str:
    if not versions:
        return "không rõ (video tạo trước khi ghi phiên bản)"
    return " · ".join(f"{name} {value}" for name, value in versions.items())
