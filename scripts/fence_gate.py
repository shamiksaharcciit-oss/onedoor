"""The release gate's fence stage. ``python -m scripts.fence_gate``

The fence scan reads a list of terms that must not appear in what this repository
publishes. Its tools and term list live in a separate private checkout and are not
vendored here. Until this stage existed the scan ran only in a local pre-push hook, so a
push made from a checkout without that hook (a fresh release clone) was never scanned.

This stage runs the same scan inside the gate, over exactly what the next commit would
hold: the staged tree, from ``git write-tree``, exported the way ``git archive`` exports
it. It passes only when the scan reports no uncovered hit and no stale exception.

It fails closed, never skips. The checkout is named by the ``ONEDOOR_FENCE_CHANNEL``
environment variable; if that is unset, if the directory is missing, or if any of the
scan's three files is not committed, unmodified and present at the checkout's HEAD, the
stage prints one ``FENCE GATE FAIL:`` line and exits 1. A gate that ran nothing would
pass for the person running it and attest nothing.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CHANNEL_ENV = "ONEDOOR_FENCE_CHANNEL"
SCAN = "tools/fence_scan.py"
TERMS = "FENCE_TERMS.txt"
EXCEPTIONS = "tools/onedoor_FENCE_EXCEPTIONS.txt"
TOOL_FILES = (SCAN, TERMS, EXCEPTIONS)

_SCANNED = re.compile(r"^scanned ([1-9]\d*) text files", re.M)
_UNCOVERED_NONE = re.compile(r"^UNCOVERED FENCE HITS: 0$", re.M)
_STALE_NONE = re.compile(r"^STALE EXCEPTIONS: 0$", re.M)


def _clean_env() -> dict[str, str]:
    """git's own variables, set when this runs under a hook or from a linked worktree,
    would override an explicit ``-C``; every git call here runs without them."""
    env = dict(os.environ)
    for name in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"):
        env.pop(name, None)
    return env


def _git(*args: str, cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 - fixed argv, no shell
        ["git", *args],  # noqa: S607 - git from PATH, as the rest of the gate uses it
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        shell=False,
        check=False,
        env=_clean_env(),
    )


def channel_problem(channel: str | None) -> str | None:
    """Why the scan's checkout cannot be trusted, or None when it can."""
    if not channel:
        return f"{CHANNEL_ENV} is not set"
    path = Path(channel)
    if not path.is_dir():
        return f"{CHANNEL_ENV} names no directory"
    for rel in TOOL_FILES:
        last = _git("log", "-1", "--format=%H", "--", rel, cwd=path)
        if last.returncode != 0 or not last.stdout.strip():
            return f"{rel} is not committed in the checkout"
        if _git("status", "--porcelain", "--", rel, cwd=path).stdout.strip():
            return f"{rel} has uncommitted changes in the checkout"
        if _git("cat-file", "-e", f"HEAD:{rel}", cwd=path).returncode != 0:
            return f"{rel} is not present at the checkout's HEAD"
    return None


def verdict(scan_output: str, returncode: int) -> str | None:
    """The stage's pass line from the scan's raw result, or None for a failure. A pure
    function, so the pass rule is testable without the private checkout."""
    scanned = _SCANNED.search(scan_output)
    if returncode != 0 or scanned is None:
        return None
    if not (_UNCOVERED_NONE.search(scan_output) and _STALE_NONE.search(scan_output)):
        return None
    return f"FENCE GATE OK: {scanned.group(1)} text files scanned, 0 uncovered, 0 stale"


def main() -> int:
    problem = channel_problem(os.environ.get(CHANNEL_ENV))
    if problem is not None:
        print(f"FENCE GATE FAIL: the scan's checkout is missing or not clean ({problem})")
        return 1
    tree = _git("write-tree", cwd=ROOT)
    if tree.returncode != 0 or not tree.stdout.strip():
        print(f"FENCE GATE FAIL: git write-tree failed: {tree.stderr.strip()}")
        return 1
    channel = Path(os.environ[CHANNEL_ENV])
    completed = subprocess.run(  # noqa: S603 - fixed argv from constants, no shell
        [
            sys.executable,
            str(channel / SCAN),
            "--repo",
            str(ROOT),
            "--branch",
            tree.stdout.strip(),
            "--terms",
            str(channel / TERMS),
            "--exceptions",
            str(channel / EXCEPTIONS),
            "--require-content-keys",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        shell=False,
        check=False,
        env=_clean_env(),
    )
    output = completed.stdout + completed.stderr
    print(output.rstrip())
    line = verdict(output, completed.returncode)
    if line is None:
        print(
            f"FENCE GATE FAIL: the scan exited {completed.returncode}, "
            "or found an uncovered hit or a stale exception"
        )
        return 1
    print(line)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
