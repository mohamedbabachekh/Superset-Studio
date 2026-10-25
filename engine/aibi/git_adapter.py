"""Git, as the engine uses it: one repository in the service's own volume.

  repos/bi-projects  what each BI project is: its specification, its assets, its reports — one commit per
                     version, one tag per promotion. It is the release record of every version that goes Live.

There is no remote, so nothing here can push anywhere.
"""
from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import Optional


class GitError(Exception):
    pass


class GitRepo:
    def __init__(self, path: Path, author: str = "SharpSight AI BI", email: str = "ai-bi@sharpsight.local"):
        self.path = path
        self._env = {
            **os.environ,
            "GIT_AUTHOR_NAME": author, "GIT_AUTHOR_EMAIL": email,
            "GIT_COMMITTER_NAME": author, "GIT_COMMITTER_EMAIL": email,
            "GIT_TERMINAL_PROMPT": "0",
            # no user or system configuration: the result must not depend on whose container this is
            "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull,
        }

    def git(self, *args: str, cwd: Optional[Path] = None, check: bool = True) -> str:
        done = subprocess.run(["git", "-c", "safe.directory=*", "-c", "core.autocrlf=false", *args],
                              cwd=str(cwd or self.path), env=self._env, capture_output=True, text=True)
        if check and done.returncode != 0:
            raise GitError(f"git {' '.join(args[:2])}: {done.stderr.strip() or done.stdout.strip()}")
        return done.stdout.strip()

    def ensure(self) -> None:
        if (self.path / ".git").exists():
            return
        self.path.mkdir(parents=True, exist_ok=True)
        self.git("init", "--initial-branch=main")
        self.git("commit", "--allow-empty", "-m", "Repository created by the SharpSight AI BI service")

    def head(self, cwd: Optional[Path] = None) -> str:
        return self.git("rev-parse", "HEAD", cwd=cwd)

    def commit_all(self, message: str, cwd: Optional[Path] = None) -> Optional[str]:
        """Commit everything that changed. Returns the new commit, or None when nothing did."""
        self.git("add", "-A", cwd=cwd)
        if not self.git("status", "--porcelain", cwd=cwd):
            return None
        self.git("commit", "-m", message, cwd=cwd)
        return self.head(cwd=cwd)

    def tag(self, name: str, message: str, ref: str = "HEAD") -> None:
        self.git("tag", "-f", "-a", name, "-m", message, ref)

    def branch_exists(self, name: str) -> bool:
        return bool(self.git("branch", "--list", name))

    def log(self, limit: int = 20, path: Optional[str] = None) -> list[dict[str, str]]:
        args = ["log", f"-{limit}", "--pretty=format:%H%x1f%ad%x1f%s", "--date=iso-strict"]
        if path:
            args += ["--", path]
        out = self.git(*args, check=False)
        return [dict(zip(("commit", "date", "subject"), line.split("\x1f"))) for line in out.splitlines() if line]


class GitAdapter:
    def __init__(self, state_dir: Path):
        self.projects = GitRepo(state_dir / "repos" / "bi-projects")

    # ── BI projects ─────────────────────────────────────────────────────────────────────────────────────────
    def project_dir(self, project_id: str) -> Path:
        self.projects.ensure()
        path = self.projects.path / project_id
        path.mkdir(parents=True, exist_ok=True)
        return path

    def commit_project(self, project_id: str, message: str) -> str:
        commit = self.projects.commit_all(message)
        return commit or self.projects.head()

    def tag_project(self, project_id: str, version: str, suffix: str, message: str) -> str:
        name = f"{project_id}/v{version}" + (f"-{suffix}" if suffix else "")
        self.projects.tag(name, message)
        return name
