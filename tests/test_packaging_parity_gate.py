"""`scripts.packaging_parity_gate`: the release gate's own step that builds a
fresh sdist and fails -- never skips -- the packaging-parity check.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from scripts import packaging_parity_gate as gate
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


def test_the_nested_run_leaves_the_outer_sessions_temp_files_alone(tmp_path: Path) -> None:
    """`main()` runs the parity tests in a nested pytest from the repository root,
    which shares this session's `--basetemp=.pytest-tmp`. If anything in that nested
    run asks for a temp path, pytest deletes the whole basetemp first: on Windows the
    delete fails on a file this session holds open (WinError 32) and the step goes
    red; elsewhere the file silently disappears. Both are caught here: a file held
    open in this test's own temp directory, through a real run of the step."""
    held = tmp_path / "held-open.db"
    with held.open("wb") as handle:
        handle.write(b"held by the outer session")
        handle.flush()
        assert main() == 0
        assert held.exists()


def test_the_export_holds_the_staged_tree_and_no_build_leftovers(tmp_path: Path) -> None:
    """Exactly the index: every staged path, and nothing a working tree can carry
    besides -- no `build/`, no `*.egg-info`, no `dist/`, no untracked file."""
    gate.export_staged_tree(tmp_path)
    exported = {p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("*") if p.is_file()}
    staged = set(
        subprocess.run(
            ["git", "ls-files", "--cached"],
            cwd=gate.ROOT,
            capture_output=True,
            text=True,
            check=True,
        ).stdout.splitlines()
    )
    assert exported == staged
    for leftover in ("build", "dist"):
        assert not (tmp_path / leftover).exists()
    assert not list(tmp_path.glob("*.egg-info"))


def test_the_build_runs_in_the_export_not_the_working_tree(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The build step's own cwd, recorded: a clean export, never the shared
    working tree, whose `build/` and `*.egg-info` another venv may have left."""
    real_run = subprocess.run
    seen: dict[str, Path] = {}

    def recording_run(args, *a, **kw):  # type: ignore[no-untyped-def]
        if list(args[1:3]) == ["-m", "build"]:
            cwd = Path(kw["cwd"])
            seen["cwd"] = cwd
            seen["has_pyproject"] = (cwd / "pyproject.toml").is_file()  # type: ignore[assignment]
            seen["has_build_dir"] = (cwd / "build").exists()  # type: ignore[assignment]
            return subprocess.CompletedProcess(args, 1, "", "stopped by the test")
        return real_run(args, *a, **kw)

    monkeypatch.setattr(gate.subprocess, "run", recording_run)
    assert main() == 1
    assert seen["cwd"].resolve() != gate.ROOT.resolve()
    assert seen["has_pyproject"] is True
    assert seen["has_build_dir"] is False
