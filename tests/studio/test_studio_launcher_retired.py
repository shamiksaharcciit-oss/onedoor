"""`python -m onedoor.studio` is retired in 0.16: it served the Studio without sign-in.

What a person who still types it gets is pinned here exactly: the retirement, said
on stderr with exit code 2, and the `onedoor ui` line to run instead. Nothing is
opened, migrated or bound, whatever arguments come with it. The line it prints is only
useful if `onedoor ui` really takes every flag on it, so its `--help` is pinned too.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from onedoor.ui import launcher

RETIRED_TEXT = (
    "python -m onedoor.studio was retired in onedoor 0.16: it served the Studio without sign-in.\n"
    "Run the Studio behind sign-in with onedoor ui, which takes the same --db and --studio-db flags:\n"
    "  onedoor ui --db onedoor.db --studio-db studio.db --policies policies.yaml\n"
)

# The flags on the stub's `onedoor ui` line, each as its own line of `onedoor ui --help`.
HELP_LINES = ("  --db DB", "  --studio-db STUDIO_DB", "  --policies POLICIES")


def _run_retired(cwd: Path, *args: str) -> tuple[int | None, str, str]:
    """Run `python -m onedoor.studio` in `cwd`. A launcher that still serves never
    exits by itself: it is stopped after 20 s and reported with no exit code, so the
    assertions below fail on it rather than the run hanging."""
    proc = subprocess.Popen(
        [sys.executable, "-m", "onedoor.studio", *args],
        cwd=cwd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
    )
    try:
        out, err = proc.communicate(timeout=20)
    except subprocess.TimeoutExpired:
        proc.kill()
        out, err = proc.communicate()
        return None, out, err
    return proc.returncode, out, err


@pytest.mark.parametrize(
    "args",
    [(), ("--db", "x.db", "--studio-db", "y.db")],
    ids=["no-arguments", "db-and-studio-db"],
)
def test_the_retired_launcher_says_so_and_exits_2(tmp_path: Path, args: tuple[str, ...]) -> None:
    rc, out, err = _run_retired(tmp_path, *args)
    assert rc == 2
    assert err.replace("\r\n", "\n") == RETIRED_TEXT
    assert out == ""


def test_the_retired_launcher_creates_no_file(tmp_path: Path) -> None:
    _run_retired(tmp_path)
    _run_retired(tmp_path, "--db", "x.db", "--studio-db", "y.db")
    assert sorted(p.name for p in tmp_path.iterdir()) == []


def test_onedoor_ui_help_lists_every_flag_the_retired_launcher_names(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("COLUMNS", "200")
    with pytest.raises(SystemExit) as exited:
        launcher.main(["ui", "--help"])
    assert exited.value.code == 0
    lines = capsys.readouterr().out.splitlines()
    for line in HELP_LINES:
        assert line in lines
