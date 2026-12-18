"""Which code is being served? The commit reported in `mark_build_complete` and `report_change_live` must identify it.

The state of the repository is captured ONCE, when the process starts (that is the code Python loaded). A later checkout or edit does not
change what a running worker serves, so it must not change the hash it reports; and a worker that started on uncommitted code reports
nothing rather than a hash that does not describe it.
"""
from __future__ import annotations

import os
import subprocess
from typing import Callable

# what is served: the package and its metadata; data/, evidence/, tests/ and docs/ do not change a delivery's outcome
SERVED_PATHS = ("harness", "pyproject.toml")


class DirtyTree(RuntimeError):
    pass


class ServedCodeMismatch(DirtyTree):
    """The `harness` package this process imported is not part of the repository whose commit would be reported."""


def _git(repo_dir: str, *args: str) -> str:
    return subprocess.run(["git", "-C", repo_dir, *args], capture_output=True, text=True, check=True).stdout.strip()


def snapshot(repo_dir: str, module_file: str | None = None) -> dict:
    """HEAD, the served files that differ from it (tracked changes and untracked files), whether a remote branch contains HEAD, and whether the
    imported `harness` package (module_file, by default this process's own) lies inside that repository's `harness/` directory."""
    if module_file is None:
        import harness
        module_file = harness.__file__
    sha = _git(repo_dir, "rev-parse", "--verify", "HEAD^{commit}")
    top = os.path.realpath(_git(repo_dir, "rev-parse", "--show-toplevel"))
    served = os.path.realpath(module_file)
    mismatch = None if served.startswith(os.path.join(top, "harness") + os.sep) else \
        f"the imported harness package is not inside the repository whose commit would be reported (package: {served}; repository: {top})"
    dirty = [ln for ln in _git(repo_dir, "status", "--porcelain", "--untracked-files=normal", "--", *SERVED_PATHS).splitlines() if ln.strip()]
    try:
        pushed = bool(_git(repo_dir, "branch", "-r", "--contains", sha))
    except subprocess.CalledProcessError:
        pushed = False
    return {"sha": sha, "dirty": dirty, "pushed": pushed, "mismatch": mismatch}


def served_commit(repo_dir: str, allow_dirty: bool = False, on_snapshot: Callable[[dict], None] | None = None,
                  module_file: str | None = None) -> Callable[[], str]:
    """A function returning the commit of the code this process started with; it raises if that code was not a clean checkout of it."""
    try:
        snap, err = snapshot(repo_dir, module_file), None
    except Exception as e:                      # not a git repository, git missing: report nothing rather than a guess
        snap, err = None, e
    if on_snapshot:
        on_snapshot(snap or {"error": f"{type(err).__name__}: {err}"[:200]})

    def commit() -> str:
        if snap is None:
            raise DirtyTree(f"cannot identify the served code: {type(err).__name__}: {err}"[:300])
        if snap["mismatch"]:                       # never overridable: the hash would describe code that is not running
            raise ServedCodeMismatch(snap["mismatch"][:400])
        if snap["dirty"] and not allow_dirty:
            raise DirtyTree(f"the served code differs from commit {snap['sha'][:12]} ({len(snap['dirty'])} changed file(s), e.g. "
                            f"{snap['dirty'][0].strip()[:80]}); commit or discard, then restart the worker")
        return snap["sha"]
    return commit
