"""A fresh sdist and wheel, built for the tests that check what really ships.

Built from the STAGED tree (`scripts.packaging_parity_gate.export_staged_tree`)
into a new, empty temporary directory, with this venv's own pinned build tools
and no isolation (no network). Nothing here ever reads `dist/`: whatever an
earlier build left there -- even a file with the very same version -- is not
what these tests check.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from scripts.packaging_parity_gate import export_staged_tree


@contextmanager
def session_build_dir() -> Iterator[Path]:
    """A new directory in the system temp directory, unique to this caller
    (`tempfile.mkdtemp`) and outside the repository; removed on the way out,
    even when the body raises. A directory that cannot be removed fails loudly
    rather than being left behind."""
    path = Path(tempfile.mkdtemp(prefix="onedoor-fresh-build-"))
    try:
        yield path
    finally:
        shutil.rmtree(path)
        assert not path.exists(), f"{path} was not removed"


@dataclass(frozen=True)
class Artifacts:
    sdist: Path
    wheel: Path


def build_fresh(out_dir: Path) -> Artifacts:
    """`out_dir` must not exist yet, or be empty: what it holds afterwards is
    exactly this build's sdist and wheel."""
    out_dir.mkdir(parents=True, exist_ok=True)
    assert not any(out_dir.iterdir()), f"{out_dir} is not empty"
    source = out_dir.parent / f"{out_dir.name}-src"
    source.mkdir()
    export_staged_tree(source)
    subprocess.run(
        [sys.executable, "-m", "build", "--no-isolation", "--outdir", str(out_dir)],
        cwd=source,
        capture_output=True,
        text=True,
        check=True,
    )
    sdists = list(out_dir.glob("*.tar.gz"))
    wheels = list(out_dir.glob("*.whl"))
    assert len(sdists) == 1 and len(wheels) == 1, sorted(p.name for p in out_dir.iterdir())
    return Artifacts(sdist=sdists[0], wheel=wheels[0])
