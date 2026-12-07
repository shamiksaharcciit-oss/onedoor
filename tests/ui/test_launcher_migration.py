"""Proves the slice-1 migration race is fixed by construction, not by
timing: the supervisor migrates the enforcer db exactly once before either
child exists, and the UX never calls `.init()` on it at all.
"""

from __future__ import annotations

import sqlite3
import subprocess
import sys
from pathlib import Path


def test_ensure_enforcer_migrated_applies_once_and_is_idempotent(tmp_path: Path) -> None:
    from onedoor.ui.launcher import _ensure_enforcer_migrated

    db_path = str(tmp_path / "enforcer.db")
    first = _ensure_enforcer_migrated(db_path)
    assert first, "a brand-new db should have pending migrations to apply"

    second = _ensure_enforcer_migrated(db_path)
    assert second == [], "an already-migrated db should have nothing left to apply"


def test_open_state_with_migrate_false_never_writes_to_a_fresh_enforcer_db(
    tmp_path: Path,
) -> None:
    from onedoor.studio.server import open_state

    db_path = str(tmp_path / "enforcer.db")
    studio_path = str(tmp_path / "studio.db")

    state = open_state(db_path, studio_path, db_defaulted=False, migrate=False)
    try:
        conn = sqlite3.connect(db_path)
        try:
            tables = conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        finally:
            conn.close()
        assert tables == [], "migrate=False must not create even the migrations table"
    finally:
        state.close()


_RACE_CHILD_SCRIPT = """
import sys

mode, db_path, studio_path = sys.argv[1], sys.argv[2], sys.argv[3]

if mode == "service":
    from onedoor.store.db import Database
    Database(db_path).init()
else:
    from onedoor.studio.server import open_state
    state = open_state(db_path, studio_path, db_defaulted=False, migrate=False)
    state.close()
"""


def test_fifty_fresh_first_launches_migrate_cleanly_through_the_real_code_paths(
    tmp_path: Path,
) -> None:
    """Reproduces exactly what `onedoor ui` now does on a first launch,
    repeated across 50 brand-new dbs: the supervisor migrates once
    (`_ensure_enforcer_migrated`), then the service's own `Database.init()`
    (now a no-op) and the UX's `open_state(migrate=False)` run as real,
    concurrent OS processes against the already-migrated file. Before the
    fix, two concurrent `Database(db_path).init()` calls on a brand-new file
    could race and throw `sqlite3.OperationalError: duplicate column name`;
    this proves the fix removes that by construction, not by luck, across
    enough fresh dbs to make a surviving race implausible.
    """
    from onedoor.ui.launcher import _ensure_enforcer_migrated

    script_path = tmp_path / "_race_child.py"
    script_path.write_text(_RACE_CHILD_SCRIPT, encoding="utf-8")

    for i in range(50):
        case_dir = tmp_path / f"case-{i}"
        case_dir.mkdir()
        db_path = str(case_dir / "enforcer.db")
        studio_path = str(case_dir / "studio.db")

        _ensure_enforcer_migrated(db_path)

        service_proc = subprocess.Popen(
            [sys.executable, str(script_path), "service", db_path, studio_path]
        )
        ux_proc = subprocess.Popen([sys.executable, str(script_path), "ux", db_path, studio_path])
        service_rc = service_proc.wait(timeout=30)
        ux_rc = ux_proc.wait(timeout=30)
        assert service_rc == 0, f"case {i}: service-side migration call failed"
        assert ux_rc == 0, f"case {i}: UX-side open_state(migrate=False) failed"
