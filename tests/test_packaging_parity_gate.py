"""`scripts.packaging_parity_gate`: the release gate's own step that builds a
fresh sdist and fails -- never skips -- the packaging-parity check.
"""

from __future__ import annotations

from scripts.packaging_parity_gate import exit_code_for, main


def test_a_skip_is_a_failure_even_though_pytest_itself_exits_0() -> None:
    """The rule this whole script exists for, as a pure function: pytest's
    own exit code for a lone skipped test is 0 -- the same as a pass -- so
    the word in its summary line is the only thing that can tell them
    apart."""
    assert exit_code_for("1 skipped in 0.01s", 0) != 0


def test_a_real_pass_is_a_pass() -> None:
    assert exit_code_for("1 passed in 0.01s", 0) == 0


def test_a_real_failure_stays_a_failure() -> None:
    assert exit_code_for("1 failed in 0.01s", 1) == 1


def test_main_builds_a_real_sdist_and_the_parity_check_really_passes() -> None:
    """End to end, for real: no mocks on `python -m build` or on pytest --
    this is the actual release-gate step, run exactly as `scripts.gate`'s
    own `packaging_parity` entry runs it."""
    assert main() == 0
