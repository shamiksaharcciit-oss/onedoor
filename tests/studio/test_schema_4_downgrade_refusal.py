"""What 0.13.2 (`SCHEMA_VERSION = 3`, no accounts tables) actually does
opening a `studio.db` this branch's slice 2 wrote at schema 4 -- tested
against 0.13.2's own real source, not assumed from reading the current
code's refusal branch. Asked on review: does a downgrade refuse clearly, or
silently work while ignoring the new tables?

0.13.2's `onedoor/studio/store.py` is pinned by release, as a byte copy in
`fixtures/store_v0_13_2.py.txt` -- not read from a branch by name. A branch
moves (once `main` takes 0.14.0, `main:` is the schema-4 store), and a CI
checkout has neither local branches nor tags. The copy needs no git, no
network and no particular clone depth. `test_fixture_is_byte_identical_to_the_v0_13_2_tag`
keeps the copy honest wherever the tag is present.
"""

from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest

from onedoor.studio import store as current_store

REPO_ROOT = Path(__file__).resolve().parents[2]
FIXTURE = Path(__file__).resolve().parent / "fixtures" / "store_v0_13_2.py.txt"
PINNED_TAG = "v0.13.2"
PINNED_PATH = "onedoor/studio/store.py"


def _load_v0_13_2_store_module(write_dir: Path) -> object:
    """0.13.2's `onedoor/studio/store.py`, from the fixture, loaded as its own
    isolated module under its own name -- same technique onetrace-console's own
    sabotage tests already use for "run a different version of this exact
    file for real, never just read its source."""
    source = FIXTURE.read_bytes()
    assert b"SCHEMA_VERSION = 3" in source, (
        "the 0.13.2 fixture no longer declares SCHEMA_VERSION = 3 -- this test's "
        "premise (what 0.13.x actually does) needs re-checking."
    )

    module_name = "onedoor_studio_store_v0_13_2_for_downgrade_test"
    module_path = write_dir / f"{module_name}.py"
    module_path.write_bytes(source)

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
def v0_13_2_store_module(tmp_path: Path):
    module = _load_v0_13_2_store_module(tmp_path)
    try:
        yield module
    finally:
        sys.modules.pop(module.__name__, None)


def test_0_13_2_refuses_a_schema_4_store_cleanly(tmp_path: Path, v0_13_2_store_module) -> None:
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

    # 0.13.2's own real open_store, run against that exact file.
    with pytest.raises(v0_13_2_store_module.StudioStoreError, match="schema version 4"):
        v0_13_2_store_module.open_store(db_path)


def _git(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args], cwd=REPO_ROOT, capture_output=True, text=True, check=False
    )


def test_fixture_is_byte_identical_to_the_v0_13_2_tag() -> None:
    """The fixture's git blob id equals the tag's own blob id for that path,
    both computed here at run time -- no id is written in this file. Skips,
    with its reason stated, where the tag is absent (a CI checkout)."""
    tagged = _git("rev-parse", "--verify", "--quiet", f"{PINNED_TAG}:{PINNED_PATH}")
    if tagged.returncode != 0:
        pytest.skip(f"tag {PINNED_TAG} not present in this checkout")

    fixture = _git("hash-object", "--no-filters", str(FIXTURE))
    assert fixture.returncode == 0, fixture.stderr
    assert fixture.stdout.strip() == tagged.stdout.strip(), (
        f"{FIXTURE.name} is not a byte copy of {PINNED_TAG}:{PINNED_PATH}"
    )
