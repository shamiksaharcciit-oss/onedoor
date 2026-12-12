"""scripts.gate's heavy-run lock: an atomic guard, so a second full gate run
on the same machine refuses at the start instead of silently contending with
the first one for CPU/IO -- structural, rather than a convention a caller has
to remember to follow by hand.

A full run (`--all`) takes it by default, in one file beside the checkout;
ONEDOOR_HEAVY_RUN_LOCK overrides the path and, set, locks a single stage too;
`--no-heavy-run-lock` skips it and says so. A held lock is refused with its
owner named and how to clear it by hand; the gate never clears one itself.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from scripts import gate


@pytest.fixture(autouse=True)
def _clear_lock_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(gate.HEAVY_RUN_LOCK_ENV, raising=False)


def test_unset_env_var_means_no_locking_at_all(tmp_path: Path) -> None:
    lock_path = tmp_path / "HEAVY_RUN.lock"
    assert gate.main(["lint"]) == 0
    assert not lock_path.exists()


def test_a_successful_run_acquires_then_releases_the_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lock_path = tmp_path / "HEAVY_RUN.lock"
    monkeypatch.setenv(gate.HEAVY_RUN_LOCK_ENV, str(lock_path))
    assert gate.main(["lint"]) == 0
    assert not lock_path.exists(), "the lock must be released once the run finishes"


def test_a_held_lock_refuses_a_second_run_at_the_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    lock_path = tmp_path / "HEAVY_RUN.lock"
    lock_path.write_text(
        "gate.py pid=999999 started=2026-01-01T00:00:00+00:00 run=other\n",
        encoding="utf-8",
    )
    monkeypatch.setenv(gate.HEAVY_RUN_LOCK_ENV, str(lock_path))
    result = gate.main(["lint"])
    assert result != 0
    out = capsys.readouterr().out
    assert "pid=999999" in out
    assert lock_path.read_text(encoding="utf-8").startswith("gate.py pid=999999"), (
        "a lock this run does not own must be left exactly as found"
    )


def test_the_lock_releases_even_when_the_gate_itself_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lock_path = tmp_path / "HEAVY_RUN.lock"
    monkeypatch.setenv(gate.HEAVY_RUN_LOCK_ENV, str(lock_path))
    failing = gate.Gate(
        name="lint",
        command=("python", "-c", "import sys; sys.exit(1)"),
        expect="anything",
        distribution="ruff",
    )
    monkeypatch.setattr(gate, "GATES", (failing,))
    result = gate.main(["lint"])
    assert result != 0
    assert not lock_path.exists(), "the lock must release even when the gate itself fails"


def test_a_second_run_after_the_first_releases_is_not_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Not just "released" -- released in a way the NEXT run, at the SAME
    path, can actually use, rather than leaving some trace the next
    acquisition trips over."""
    lock_path = tmp_path / "HEAVY_RUN.lock"
    monkeypatch.setenv(gate.HEAVY_RUN_LOCK_ENV, str(lock_path))
    assert gate.main(["lint"]) == 0
    assert gate.main(["lint"]) == 0


# --- the default lock for a full run (--all) -----------------------------------------------


def _quiet_full_run(monkeypatch: pytest.MonkeyPatch, seen: list[bool], lock: Path) -> None:
    """A full run with every stage replaced: records whether `lock` exists
    while the stages run, and touches nothing real."""
    monkeypatch.setattr(gate, "tree_state", lambda: "HEAD the-head-commit  tree clean")
    monkeypatch.setattr(gate, "untracked_shipped_files", lambda: [])

    def fake_run(g: gate.Gate, **kw: object) -> bool:
        seen.append(lock.exists())
        return True

    monkeypatch.setattr(gate, "run", fake_run)


def test_the_real_default_is_one_file_beside_the_checkout() -> None:
    root = Path(gate.__file__).resolve().parent.parent
    assert gate.DEFAULT_HEAVY_RUN_LOCK == root.parent / "HEAVY_RUN.lock"


def test_a_full_run_takes_the_default_lock_and_releases_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    default = tmp_path / "HEAVY_RUN.lock"
    monkeypatch.setattr(gate, "DEFAULT_HEAVY_RUN_LOCK", default)
    seen: list[bool] = []
    _quiet_full_run(monkeypatch, seen, default)
    assert gate.main(["--all"]) == 0
    assert seen and all(seen), "the lock must be held while every stage runs"
    assert not default.exists()
    assert f"heavy-run lock  acquired  {default}" in capsys.readouterr().out


def test_the_environment_variable_overrides_the_default_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    default = tmp_path / "default.lock"
    override = tmp_path / "override.lock"
    monkeypatch.setattr(gate, "DEFAULT_HEAVY_RUN_LOCK", default)
    monkeypatch.setenv(gate.HEAVY_RUN_LOCK_ENV, str(override))
    seen: list[bool] = []
    _quiet_full_run(monkeypatch, seen, override)
    assert gate.main(["--all"]) == 0
    assert seen and all(seen)
    assert not default.exists() and not override.exists()


def test_a_single_stage_takes_no_lock_by_default(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    default = tmp_path / "HEAVY_RUN.lock"
    monkeypatch.setattr(gate, "DEFAULT_HEAVY_RUN_LOCK", default)
    seen: list[bool] = []
    _quiet_full_run(monkeypatch, seen, default)
    assert gate.main(["lint"]) == 0
    assert seen == [False]


def test_the_skip_flag_takes_no_lock_and_says_so_twice(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    default = tmp_path / "HEAVY_RUN.lock"
    monkeypatch.setattr(gate, "DEFAULT_HEAVY_RUN_LOCK", default)
    seen: list[bool] = []
    _quiet_full_run(monkeypatch, seen, default)
    assert gate.main(["--all", "--no-heavy-run-lock"]) == 0
    assert seen and not any(seen)
    before, _, summary = capsys.readouterr().out.partition("=== summary")
    assert "heavy-run lock  SKIPPED (--no-heavy-run-lock)" in before
    assert "heavy-run lock  SKIPPED (--no-heavy-run-lock)" in summary


def test_the_owner_line_names_host_pid_start_and_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    default = tmp_path / "HEAVY_RUN.lock"
    monkeypatch.setattr(gate, "DEFAULT_HEAVY_RUN_LOCK", default)
    lines: list[str] = []
    monkeypatch.setattr(gate, "tree_state", lambda: "HEAD the-head-commit  tree clean")
    monkeypatch.setattr(gate, "untracked_shipped_files", lambda: [])

    def fake_run(g: gate.Gate, **kw: object) -> bool:
        lines.append(default.read_text(encoding="utf-8"))
        return True

    monkeypatch.setattr(gate, "run", fake_run)
    assert gate.main(["--all"]) == 0
    line = lines[0]
    assert line.startswith("gate.py host=")
    assert f" pid={os.getpid()} " in line
    assert " started=" in line and " run=" in line


def test_a_held_lock_refusal_names_the_owner_and_how_to_clear_it_by_hand(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    default = tmp_path / "HEAVY_RUN.lock"
    monkeypatch.setattr(gate, "DEFAULT_HEAVY_RUN_LOCK", default)
    owner = "gate.py host=other-box pid=424242 started=2026-01-01T00:00:00+00:00 run=gate --all"
    default.write_text(owner + "\n", encoding="utf-8")
    seen: list[bool] = []
    _quiet_full_run(monkeypatch, seen, default)
    assert gate.main(["--all"]) == 1
    assert seen == [], "no stage may run while the lock is held"
    out = capsys.readouterr().out
    assert "GATE REFUSED: the heavy-run lock is held:" in out
    assert owner in out
    assert f"lock file: {default}" in out
    assert "If process 424242 on host other-box is no longer running, the lock is stale" in out
    assert f"delete {default} by hand" in out
    assert "never removes or takes over a lock it did not create" in out
    assert default.read_text(encoding="utf-8") == owner + "\n", "left exactly as found"


def test_a_stale_looking_lock_is_still_never_removed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A lock whose process is certainly gone (a pid no system hands out, a
    start years ago) is refused just the same -- clearing it is a person's call."""
    default = tmp_path / "HEAVY_RUN.lock"
    monkeypatch.setattr(gate, "DEFAULT_HEAVY_RUN_LOCK", default)
    stale = "gate.py host=gone pid=999999999 started=2000-01-01T00:00:00+00:00 run=x\n"
    default.write_text(stale, encoding="utf-8")
    seen: list[bool] = []
    _quiet_full_run(monkeypatch, seen, default)
    assert gate.main(["--all"]) == 1
    assert gate.main(["--all"]) == 1
    assert default.read_text(encoding="utf-8") == stale


def test_a_lock_replaced_during_the_run_is_left_for_its_new_owner(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Release removes the file only if it still holds this run's own line."""
    default = tmp_path / "HEAVY_RUN.lock"
    monkeypatch.setattr(gate, "DEFAULT_HEAVY_RUN_LOCK", default)
    other = "gate.py host=other-box pid=1 started=2026-01-01T00:00:00+00:00 run=y\n"
    monkeypatch.setattr(gate, "tree_state", lambda: "HEAD the-head-commit  tree clean")
    monkeypatch.setattr(gate, "untracked_shipped_files", lambda: [])

    def fake_run(g: gate.Gate, **kw: object) -> bool:
        default.write_text(other, encoding="utf-8")
        return True

    monkeypatch.setattr(gate, "run", fake_run)
    assert gate.main(["--all"]) == 0
    assert default.read_text(encoding="utf-8") == other


def test_the_message_for_an_owner_line_without_host_or_pid_still_says_how_to_clear_it() -> None:
    lines = gate.held_lock_message(Path("X.lock"), "(lock file exists but could not be read)")
    assert any("If the run named above is no longer running" in line for line in lines)
    assert any("delete X.lock by hand" in line for line in lines)
