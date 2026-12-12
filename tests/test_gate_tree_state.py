"""The gate names the commit it gated and whether the tree matched it, at the start
and again in the summary, so a gate log is a claim about one exact commit only when
it says the tree was clean."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from scripts import gate

SHA = "the-head-commit"  # describe_tree formats whatever git gave it


def test_a_clean_tree_names_the_commit() -> None:
    assert gate.describe_tree(SHA, []) == f"HEAD {SHA}  tree clean"
    assert gate.describe_tree(SHA, ["", "  "]) == f"HEAD {SHA}  tree clean"


def test_staged_unstaged_and_untracked_are_each_counted() -> None:
    porcelain = [
        "M  scripts/gate.py",  # staged
        " M README.md",  # unstaged
        "MM tests/conftest.py",  # both
        "A  tests/new.py",  # staged
        "?? scratch.txt",  # untracked
    ]
    line = gate.describe_tree(SHA, porcelain)
    assert line.startswith(f"HEAD {SHA}  tree NOT clean: ")
    assert "3 staged, 2 unstaged, 1 untracked" in line


def test_outside_a_git_checkout_nothing_is_claimed() -> None:
    line = gate.describe_tree(None, [])
    assert "not a git checkout" in line
    assert "clean" not in line


def test_this_repositorys_state_is_read_for_real() -> None:
    found = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=gate._REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    if found.returncode != 0:
        pytest.skip("not a git checkout (an sdist): no HEAD to read")
    head = found.stdout.strip()
    assert gate.tree_state().startswith(f"HEAD {head}  tree ")


def _fake_states(monkeypatch: pytest.MonkeyPatch, states: list[str], lock_dir: Path) -> None:
    seq = iter(states)
    # A full run takes the shared lock by default; a test must never touch the real one.
    monkeypatch.setattr(gate, "DEFAULT_HEAVY_RUN_LOCK", lock_dir / "HEAVY_RUN.lock")
    monkeypatch.setattr(gate, "tree_state", lambda: next(seq))
    monkeypatch.setattr(gate, "untracked_shipped_files", lambda: [])
    monkeypatch.setattr(gate, "run", lambda g, **kw: True)
    monkeypatch.delenv(gate.HEAVY_RUN_LOCK_ENV, raising=False)


def test_the_state_is_printed_at_the_start_and_in_the_summary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    state = f"HEAD {SHA}  tree clean"
    _fake_states(monkeypatch, [state, state], tmp_path)
    assert gate.main(["--all"]) == 0
    out = capsys.readouterr().out
    before, _, summary = out.partition("=== summary")
    assert f"  gated        {state}" in before
    assert f"  gated        {state}" in summary
    assert "changed during this run" not in out


def test_a_change_during_the_run_is_reported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    start = f"HEAD {SHA}  tree clean"
    end = f"HEAD {SHA}  tree NOT clean: 0 staged, 1 unstaged, 0 untracked (git status --porcelain)"
    _fake_states(monkeypatch, [start, end], tmp_path)
    gate.main(["--all"])
    summary = capsys.readouterr().out.partition("=== summary")[2]
    assert f"  gated        {start}" in summary
    assert f"  now          {end}" in summary
    assert "the commit or the tree changed during this run" in summary


def test_a_single_gate_prints_the_state_before_it_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    state = f"HEAD {SHA}  tree clean"
    _fake_states(monkeypatch, [state], tmp_path)
    assert gate.main(["lint"]) == 0
    assert f"  gated        {state}" in capsys.readouterr().out
