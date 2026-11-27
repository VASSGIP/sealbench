"""Thin wrappers around the git command line."""

from __future__ import annotations

import subprocess
from pathlib import Path

from .errors import DirtyTreeError, SealError


def _git(repo: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    proc = subprocess.run(["git", "-C", str(repo), *args],
                          capture_output=True, text=False)
    if check and proc.returncode != 0:
        raise SealError(f"git {' '.join(args)} failed: "
                        f"{proc.stderr.decode(errors='replace').strip()}")
    return proc


def repo_root(path: str | Path) -> Path:
    proc = _git(Path(path), "rev-parse", "--show-toplevel", check=False)
    if proc.returncode != 0:
        raise SealError(f"not inside a git repository: {path}")
    return Path(proc.stdout.decode().strip()).resolve()


def head_commit(repo: Path) -> str:
    proc = _git(repo, "rev-parse", "--verify", "HEAD", check=False)
    if proc.returncode != 0:
        raise SealError("repository has no commits yet; commit the protocol files first")
    return proc.stdout.decode().strip()


def is_detached(repo: Path) -> bool:
    return _git(repo, "symbolic-ref", "-q", "HEAD", check=False).returncode != 0


def dirty_entries(repo: Path) -> list[str]:
    proc = _git(repo, "status", "--porcelain=v1", "--untracked-files=all")
    return [ln for ln in proc.stdout.decode(errors="replace").splitlines() if ln.strip()]


def require_clean(repo: Path, step: str) -> None:
    entries = dirty_entries(repo)
    if entries:
        shown = "\n  ".join(entries[:20])
        more = "" if len(entries) <= 20 else f"\n  ... and {len(entries) - 20} more"
        raise DirtyTreeError(
            f"{step}: git working tree is not clean; commit or remove these first:\n  "
            f"{shown}{more}")


def is_tracked(repo: Path, relpath: str) -> bool:
    return _git(repo, "ls-files", "--error-unmatch", "--", relpath,
                check=False).returncode == 0


def show_head(repo: Path, relpath: str) -> bytes | None:
    proc = _git(repo, "show", f"HEAD:{relpath}", check=False)
    if proc.returncode != 0:
        return None
    return proc.stdout


def commit_paths(repo: Path, paths: list[str], message: str) -> str:
    _git(repo, "add", "--", *paths)
    _git(repo, "commit", "-q", "-m", message)
    return head_commit(repo)
