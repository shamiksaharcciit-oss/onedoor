"""The release gate's own packaging-parity step. ``python -m scripts.packaging_parity_gate``

Two tests check what actually ships, one per artifact
(``tests/test_check_shipped_text.py::test_the_ships_classifier_agrees_with_a_real_built_sdist``
for the sdist, ``tests/templates/test_pack.py::test_the_pack_is_in_the_built_wheel``
for the wheel), and both SKIP rather than fail when their own artifact is
absent -- the right behaviour for the ordinary dev loop, where neither has
been built and there is nothing real to compare the classifier against. At
release time that same skip would mean the one check built for exactly
this moment never actually ran, and a release could ship having "passed" a
check that silently did nothing. This script is what a release gate runs
instead of a bare ``pytest``: it builds both artifacts fresh first, so
each test always has something to check, then turns a skip of EITHER --
not just a failure -- into a non-zero exit.
"""

from __future__ import annotations

import io
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SDIST_PARITY_TEST = (
    "tests/test_check_shipped_text.py::test_the_ships_classifier_agrees_with_a_real_built_sdist"
)
WHEEL_PARITY_TEST = "tests/templates/test_pack.py::test_the_pack_is_in_the_built_wheel"


def exit_code_for(pytest_stdout: str, pytest_returncode: int) -> int:
    """The gate's own verdict from pytest's raw result -- a pure function so
    the "a skip is a failure" rule is testable without a real build and a
    real subprocess every time. A skip is not a failure pytest's own exit
    code reports (0, same as a pass): caught here by the one word pytest's
    summary line uses for it, nowhere else this contract needs to look."""
    if "skipped" in pytest_stdout:
        return 1
    return pytest_returncode


def export_staged_tree(dest: Path) -> None:
    """Write the STAGED tree -- what the next commit will hold -- into `dest`:
    `git write-tree` names the index as a tree object (no ref moves) and
    `git archive` exports exactly that. Never `HEAD` (this gate runs before the
    commit it checks) and never the working tree: a working tree carries
    whatever an earlier build, an editable install from another venv, or an
    unstaged edit left behind (`build/`, `*.egg-info`, untracked files), and a
    build run inside it can depend on any of that."""
    tree = subprocess.run(
        ["git", "write-tree"], cwd=ROOT, capture_output=True, text=True, check=True
    ).stdout.strip()
    archive = subprocess.run(
        ["git", "archive", "--format=tar", tree], cwd=ROOT, capture_output=True, check=True
    ).stdout
    with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
        tar.extractall(dest, filter="data")


def main() -> int:
    # No `--sdist`/`--wheel` flag: plain `python -m build` makes both, the
    # one invocation this gate needs for both parity tests below. Built in a
    # clean export of the staged tree, written to this repository's own
    # `dist/`, where both parity tests look.
    with tempfile.TemporaryDirectory(prefix="onedoor-parity-") as tmp:
        source = Path(tmp) / "src"
        source.mkdir()
        export_staged_tree(source)
        build = subprocess.run(
            [sys.executable, "-m", "build", "--outdir", str(ROOT / "dist")],
            cwd=source,
            capture_output=True,
            text=True,
            check=False,
        )
    if build.returncode != 0:
        sys.stdout.write(build.stdout)
        sys.stderr.write(build.stderr)
        print(
            "packaging-parity gate FAIL: `python -m build` did not succeed",
            file=sys.stderr,
        )
        return build.returncode

    result = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-rs", SDIST_PARITY_TEST, WHEEL_PARITY_TEST],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    verdict = exit_code_for(result.stdout, result.returncode)
    if verdict == 0:
        # Deliberately NOT pytest's own "2 passed" line: that exact shape is
        # also the `tests` gate's own contract (`[1-9]\d* passed`), and this
        # gate's job is to be a distinct, unambiguous signal -- the same
        # "one gate's words must not satisfy another's contract" rule this
        # whole table is already built around (`test_gate_discipline.py`).
        print(
            "PACKAGING PARITY OK: a fresh sdist and wheel were built and both "
            "real-artifact classifier checks passed."
        )
        return 0
    sys.stdout.write(result.stdout)
    sys.stderr.write(result.stderr)
    if "skipped" in result.stdout:
        print(
            "packaging-parity gate FAIL: a parity test SKIPPED even after building fresh "
            "artifacts -- it could not find the one it needed. A skip here is a gate "
            "failure, not a pass.",
            file=sys.stderr,
        )
    return verdict


if __name__ == "__main__":
    raise SystemExit(main())
