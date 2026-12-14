"""Commit and push the vault after a batch of changes (when vault.git_autopush is on)."""

from __future__ import annotations

import subprocess
from pathlib import Path


def _git(root: Path, *args: str, timeout: int = 60) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=timeout)


def commit_and_push(root: Path, message: str, enabled: bool = True) -> str:
    """Returns a one-line status for the console."""
    if not enabled:
        return "Vault not pushed (vault.git_autopush is off)."
    if not (Path(root) / ".git").exists():
        return "Vault is not a git repo, so nothing was pushed."
    try:
        _git(root, "add", "-A")
        res = _git(root, "commit", "-m", message)
        if res.returncode not in (0, 1):
            return "Commit failed: " + (res.stderr or res.stdout).strip()[:200]
        push = _git(root, "push", timeout=180)
        if push.returncode != 0:
            return "Saved and committed, but the push failed (it will go up next time): " + \
                (push.stderr or push.stdout).strip()[:200]
        return "Vault committed and pushed."
    except (OSError, subprocess.TimeoutExpired) as e:
        return f"Git step skipped: {e}"
