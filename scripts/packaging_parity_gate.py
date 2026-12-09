"""The release gate's own packaging-parity step. ``python -m scripts.packaging_parity_gate``

``tests/test_check_shipped_text.py::test_the_ships_classifier_agrees_with_a_real_built_sdist``
skips when no sdist has been built -- the right behaviour for the ordinary dev
loop, where that check has nothing real to compare the classifier against.
At release time that same skip would mean the one check built for exactly
this moment never actually ran, and a release could ship having "passed" a
check that silently did nothing. This script is what a release gate runs
instead of a bare ``pytest``: it builds a fresh sdist first, so the parity
test always has something to check, then turns a skip -- not just a
failure -- into a non-zero exit.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PARITY_TEST = (
    "tests/test_check_shipped_text.py::test_the_ships_classifier_agrees_with_a_real_built_sdist"
)


def exit_code_for(pytest_stdout: str, pytest_returncode: int) -> int:
    """The gate's own verdict from pytest's raw result -- a pure function so
    the "a skip is a failure" rule is testable without a real build and a
    real subprocess every time. A skip is not a failure pytest's own exit
    code reports (0, same as a pass): caught here by the one word pytest's
    summary line uses for it, nowhere else this contract needs to look."""
    if "skipped" in pytest_stdout:
        return 1
    return pytest_returncode


def main() -> int:
    build = subprocess.run(
        [sys.executable, "-m", "build", "--sdist", "--outdir", "dist"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    if build.returncode != 0:
        sys.stdout.write(build.stdout)
        sys.stderr.write(build.stderr)
        print(
            "packaging-parity gate FAIL: `python -m build --sdist` did not succeed",
            file=sys.stderr,
        )
        return build.returncode

    result = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-rs", PARITY_TEST],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    verdict = exit_code_for(result.stdout, result.returncode)
    if verdict == 0:
        # Deliberately NOT pytest's own "1 passed" line: that exact shape is
        # also the `tests` gate's own contract (`[1-9]\d* passed`), and this
        # gate's job is to be a distinct, unambiguous signal -- the same
        # "one gate's words must not satisfy another's contract" rule this
        # whole table is already built around (`test_gate_discipline.py`).
        print(
            "PACKAGING PARITY OK: a fresh sdist was built and the real-sdist classifier check passed."
        )
        return 0
    sys.stdout.write(result.stdout)
    sys.stderr.write(result.stderr)
    if "skipped" in result.stdout:
        print(
            "packaging-parity gate FAIL: the parity test SKIPPED even after building a "
            "fresh sdist -- it could not find one. A skip here is a gate failure, not a "
            "pass.",
            file=sys.stderr,
        )
    return verdict


if __name__ == "__main__":
    raise SystemExit(main())
