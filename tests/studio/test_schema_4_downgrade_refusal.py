"""What `main` (0.13.x, `SCHEMA_VERSION = 3`, no accounts tables) actually
does opening a `studio.db` this branch's slice 2 wrote at schema 4 --
tested against `main`'s own real source, not assumed from reading the
current code's refusal branch. Asked on review, 2026-12-07: does a
downgrade refuse clearly, or silently work while ignoring the new tables?
"""

from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest

from onedoor.studio import store as current_store

REPO_ROOT = Path(__file__).resolve().parents[2]


def _load_main_store_module(write_dir: Path) -> object:
    """`main`'s `onedoor/studio/store.py`, loaded as its own isolated
    module under its own name -- same technique onetrace-console's own
    sabotage tests already use for "run a different version of this exact
    file for real, never just read its source."""
    source = subprocess.run(
        ["git", "show", "main:onedoor/studio/store.py"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert "SCHEMA_VERSION = 3" in source, (
        "main's store.py no longer declares SCHEMA_VERSION = 3 -- this test's premise "
        "(what 0.13.x actually does) needs re-checking against whatever main now says."
    )

    module_name = "onedoor_studio_store_main_for_downgrade_test"
    module_path = write_dir / f"{module_name}.py"
    module_path.write_text(source, encoding="utf-8")

    spec = importlib.util.spec_from_file_location(module_name, module_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    try:
        spec.loader.exec_module(module)
    except Exception:
        del sys.modules[module_name]
        raise
    return module


@pytest.fixture
def main_store_module(tmp_path: Path):
    module = _load_main_store_module(tmp_path)
    try:
        yield module
    finally:
        sys.modules.pop(module.__name__, None)


def test_main_refuses_a_schema_4_store_cleanly(tmp_path: Path, main_store_module) -> None:
    db_path = tmp_path / "studio.db"

    # Written for real by the CURRENT branch's store -- schema 4, accounts tables
    # and all, not a hand-crafted stand-in for one.
    conn = current_store.open_store(db_path)
    assert (
        conn.execute("SELECT version FROM studio_schema").fetchone()["version"]
        == current_store.SCHEMA_VERSION
        == 4
    )
    conn.close()

    # main's own real open_store, run against that exact file.
    with pytest.raises(main_store_module.StudioStoreError, match="schema version 4"):
        main_store_module.open_store(db_path)
