"""The build backend: a floor in pyproject.toml, an exact pin in the release recipe.

`[build-system] requires` stays a floor on purpose -- an sdist installer is never
held to this repository's own release pins -- and 77 is what an SPDX licence
string (PEP 639) needs. The release recipe (`requirements-build.txt`,
`tools/build_release.py`) pins the exact versions a release is built with, and
the two must agree.
"""

from __future__ import annotations

import re
import subprocess
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _pyproject() -> dict:  # type: ignore[type-arg]
    return tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))


def test_the_licence_is_an_spdx_string() -> None:
    assert _pyproject()["project"]["license"] == "Apache-2.0"


def test_the_build_backend_is_a_floor_never_a_pin() -> None:
    requires = _pyproject()["build-system"]["requires"]
    assert requires == ["setuptools>=77"]
    assert not any("==" in r for r in requires)


def test_the_recipe_and_its_requirements_file_pin_the_same_versions() -> None:
    sys.path.insert(0, str(ROOT / "tools"))
    import build_release  # noqa: PLC0415

    pinned = dict(
        re.findall(
            r"^([A-Za-z0-9_.-]+)==([^\s]+)",
            (ROOT / "requirements-build.txt").read_text(encoding="utf-8"),
            re.MULTILINE,
        )
    )
    for package, version in build_release.REQUIRED_VERSIONS.items():
        assert pinned.get(package) == version, (package, pinned.get(package), version)
    assert build_release.REQUIRED_VERSIONS["setuptools"] == "84.2.1"


def test_the_staged_tree_builds_metadata_with_the_licence_expression(tmp_path: Path) -> None:
    """The wheel's own metadata, built from the STAGED tree (the parity gate's own
    export) by the venv's pinned setuptools with no isolation -- not from HEAD, which
    `tools/build_release.py` builds by design and which a pre-commit gate cannot see."""
    sys.path.insert(0, str(ROOT))
    from scripts.packaging_parity_gate import export_staged_tree  # noqa: PLC0415

    source = tmp_path / "src"
    source.mkdir()
    export_staged_tree(source)
    out = tmp_path / "meta"
    out.mkdir()
    script = (
        "import sys; from setuptools import build_meta; "
        "print(build_meta.prepare_metadata_for_build_wheel(sys.argv[1]))"
    )
    done = subprocess.run(
        [sys.executable, "-c", script, str(out)],
        cwd=source,
        capture_output=True,
        text=True,
        check=True,
    )
    dist_info = done.stdout.strip().splitlines()[-1]
    metadata = (out / dist_info / "METADATA").read_text(encoding="utf-8")
    assert "License-Expression: Apache-2.0" in metadata
