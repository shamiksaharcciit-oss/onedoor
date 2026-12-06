"""scripts.gate's optional heavy-run lock: an atomic, opt-in guard via the
ONEDOOR_HEAVY_RUN_LOCK environment variable, so a second full gate run on the
same machine refuses at the start instead of silently contending with the
first one for CPU/IO -- structural now, rather than a convention a caller has
to remember to follow by hand.

Unset (the default for anyone else running this gate): no locking at all.
This is a convenience for one person's own machine running several onedoor
worktrees side by side, never a behavior change for an ordinary clone.
"""

from __future__ import annotations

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
