"""The tests that check what really ships use a fresh build, never `dist/`.

A file already in `dist/` with the very same version -- an earlier build's, made
from a different tree -- must not be what they read.
"""

from __future__ import annotations

import subprocess
import tarfile
from importlib.metadata import version
from pathlib import Path

from tests.fresh_artifacts import build_fresh, session_build_dir

ROOT = Path(__file__).resolve().parent.parent


def test_a_stale_same_version_sdist_in_dist_is_not_picked_up(tmp_path: Path) -> None:
    dist = ROOT / "dist"
    dist.mkdir(exist_ok=True)
    stale = dist / f"onedoor-{version('onedoor')}.tar.gz"
    saved = stale.read_bytes() if stale.exists() else None
    stale.write_bytes(b"a stale sdist an earlier build left behind")
    try:
        built = build_fresh(tmp_path / "out")
        assert dist not in built.sdist.parents and dist not in built.wheel.parents
        assert built.sdist.parent == tmp_path / "out"
        assert built.sdist.read_bytes() != stale.read_bytes()
        with tarfile.open(built.sdist) as t:  # a real archive, not the planted file
            assert any(n.endswith("/pyproject.toml") for n in t.getnames())
    finally:
        if saved is None:
            stale.unlink()
        else:
            stale.write_bytes(saved)


def _status_with_ignored() -> str:
    return subprocess.run(
        ["git", "status", "--porcelain", "--ignored"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout


def test_the_session_build_lives_outside_the_repository(fresh_artifacts) -> None:  # type: ignore[no-untyped-def]
    """Not under the shared `.pytest-tmp` basetemp, nor anywhere else in the tree:
    `git status --ignored` collapses `.pytest-tmp/` to one line, so only the path
    itself can show the build is not in there."""
    for artifact in (fresh_artifacts.sdist, fresh_artifacts.wheel):
        assert ROOT not in artifact.resolve().parents, artifact


def test_a_build_leaves_the_tree_as_it_found_it() -> None:
    """`git status --porcelain --ignored`, before and after a fresh build outside
    the repository: no `build/`, `*.egg-info`, `dist/` change or anything else."""
    before = _status_with_ignored()
    with session_build_dir() as d:
        build_fresh(d / "out")
    assert _status_with_ignored() == before
    assert not d.exists()


def test_the_build_directory_is_unique_and_removed_on_a_normal_exit() -> None:
    with session_build_dir() as first, session_build_dir() as second:
        assert first != second
        assert ROOT not in first.resolve().parents
        (first / "out").mkdir()
        (first / "out" / "artifact.whl").write_bytes(b"x")
    assert not first.exists() and not second.exists()


def test_the_build_directory_is_removed_after_a_failure() -> None:
    seen: list[Path] = []
    try:
        with session_build_dir() as d:
            seen.append(d)
            (d / "partial.tar.gz").write_bytes(b"a build that failed half way")
            raise RuntimeError("the build failed")
    except RuntimeError:
        pass
    assert seen and not seen[0].exists()


def test_the_build_directory_starts_empty(tmp_path: Path) -> None:
    out = tmp_path / "out"
    out.mkdir()
    (out / "leftover.whl").write_bytes(b"x")
    try:
        build_fresh(out)
    except AssertionError as exc:
        assert "is not empty" in str(exc)
    else:
        raise AssertionError("build_fresh must refuse a directory that already holds files")
