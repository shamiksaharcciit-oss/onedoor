"""The gate's fence stage: declared seventh, in order, and fail-closed without its checkout.

The stage itself needs a private checkout that this repository does not carry, so what is
tested here is everything that does not: that the gate declares exactly seven stages in
order with the fence stage last, that the stage's pass rule (`verdict`) accepts only a
scan with a count, no uncovered hit and no stale exception, and that every way the
checkout can be missing or untrustworthy is a failure with one fixed line, never a skip.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from scripts import fence_gate, gate

SEVEN = ("lint", "format", "types", "tests", "shipped_text", "packaging_parity", "fence")

PASSING_SCAN = (
    "scanned 783 text files, skipped 12 binary files\n"
    "fence hits total: 66, covered by an exception: 66, exceptions on file: 66\n"
    "\n"
    "UNCOVERED FENCE HITS: 0\n"
    "\n"
    "STALE EXCEPTIONS: 0\n"
    "\n"
    "REVIEW ONLY: 0\n"
)


def test_the_gate_declares_exactly_seven_stages_in_order() -> None:
    assert tuple(g.name for g in gate.GATES) == SEVEN


def test_the_fence_stage_runs_the_fence_gate_module() -> None:
    fence = next(g for g in gate.GATES if g.name == "fence")
    assert fence.command[1:] == ("-m", "scripts.fence_gate")


def test_the_fence_contract_matches_the_pass_line_and_not_the_fail_line() -> None:
    fence = next(g for g in gate.GATES if g.name == "fence")
    ok = fence_gate.verdict(PASSING_SCAN, 0)
    assert ok is not None
    assert fence.satisfied_by(ok)
    assert not fence.satisfied_by(
        "FENCE GATE FAIL: the scan's checkout is missing or not clean (x)"
    )


def test_a_clean_scan_passes_with_its_count() -> None:
    assert fence_gate.verdict(PASSING_SCAN, 0) == (
        "FENCE GATE OK: 783 text files scanned, 0 uncovered, 0 stale"
    )


@pytest.mark.parametrize(
    ("output", "returncode"),
    [
        (PASSING_SCAN, 1),
        (PASSING_SCAN.replace("UNCOVERED FENCE HITS: 0", "UNCOVERED FENCE HITS (2)"), 0),
        (PASSING_SCAN.replace("STALE EXCEPTIONS: 0", "STALE EXCEPTIONS (1)"), 0),
        (PASSING_SCAN.replace("scanned 783", "scanned 0"), 0),
        ("", 0),
    ],
    ids=["nonzero-exit", "uncovered", "stale", "zero-scanned", "no-output"],
)
def test_anything_short_of_a_clean_counted_scan_fails(output: str, returncode: int) -> None:
    assert fence_gate.verdict(output, returncode) is None


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(  # noqa: S603 - fixed argv
        ["git", *args],  # noqa: S607
        cwd=cwd,
        check=True,
        capture_output=True,
    )


def _checkout(tmp_path: Path, files: tuple[str, ...]) -> Path:
    repo = tmp_path / "channel"
    repo.mkdir()
    _git(repo, "init", "-q")
    for rel in files:
        target = repo / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("placeholder\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(
        repo,
        "-c",
        "user.name=t",
        "-c",
        "user.email=t@example.invalid",
        "-c",
        "commit.gpgsign=false",
        "commit",
        "-q",
        "-m",
        "tools",
    )
    return repo


def test_an_unset_checkout_fails() -> None:
    assert fence_gate.channel_problem(None) == "ONEDOOR_FENCE_CHANNEL is not set"


def test_a_missing_checkout_fails(tmp_path: Path) -> None:
    assert fence_gate.channel_problem(str(tmp_path / "absent")) == (
        "ONEDOOR_FENCE_CHANNEL names no directory"
    )


def test_a_tool_file_not_committed_fails(tmp_path: Path) -> None:
    repo = _checkout(tmp_path, fence_gate.TOOL_FILES[:2])
    assert fence_gate.channel_problem(str(repo)) == (
        f"{fence_gate.EXCEPTIONS} is not committed in the checkout"
    )


def test_a_modified_tool_file_fails(tmp_path: Path) -> None:
    repo = _checkout(tmp_path, fence_gate.TOOL_FILES)
    (repo / fence_gate.TERMS).write_text("changed\n", encoding="utf-8")
    assert fence_gate.channel_problem(str(repo)) == (
        f"{fence_gate.TERMS} has uncommitted changes in the checkout"
    )


def test_a_deleted_tool_file_fails(tmp_path: Path) -> None:
    repo = _checkout(tmp_path, fence_gate.TOOL_FILES)
    _git(repo, "rm", "-q", fence_gate.SCAN)
    _git(
        repo,
        "-c",
        "user.name=t",
        "-c",
        "user.email=t@example.invalid",
        "-c",
        "commit.gpgsign=false",
        "commit",
        "-q",
        "-m",
        "drop",
    )
    assert fence_gate.channel_problem(str(repo)) == (
        f"{fence_gate.SCAN} is not present at the checkout's HEAD"
    )


def test_a_clean_checkout_is_trusted(tmp_path: Path) -> None:
    repo = _checkout(tmp_path, fence_gate.TOOL_FILES)
    assert fence_gate.channel_problem(str(repo)) is None


def test_the_stage_fails_closed_without_its_checkout(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv(fence_gate.CHANNEL_ENV, raising=False)
    assert fence_gate.main() == 1
    out = capsys.readouterr().out
    assert out.strip() == (
        "FENCE GATE FAIL: the scan's checkout is missing or not clean "
        "(ONEDOOR_FENCE_CHANNEL is not set)"
    )
