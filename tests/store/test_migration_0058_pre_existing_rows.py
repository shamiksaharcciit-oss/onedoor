"""Migration 0058 (`policies.sensitive_params_json`) touches only the
`policies` table -- `ALTER TABLE policies ADD COLUMN ...` never reaches
`actions_audit` at all. A decision row written before this migration runs
must therefore export byte-identically and digest to the exact same value
after it: nothing about an already-written row's own stored columns, or
the hash taken over them, changes just because the schema gained a column
elsewhere.

What DOES move is `policy_version` on a FRESH decision made after the
migration -- that column is stamped from `policy_current.version_hash`,
a hash over the whole `policies` table's live content, at the moment that
decision is made (`audit.py`; `policy_loader.record_snapshot`). Adding a
real column changes what is being hashed, so every decision made from
here on gets a different `policy_version` than one made the moment
before -- the same way editing any policy's content already moves it
(`_bump_global_policy_version`, used throughout this suite). That is
`tests/guardrail/test_shadow_resumption.py`'s four regenerated
`decision_digest` pins: each is built fresh, every time the test runs,
through the real decide path -- never a row that predates the migration
-- so each one's `policy_version` (and therefore its `decision_digest`,
which is computed over the row's own columns including that one) reflects
whichever policies-table content existed at the moment ITS OWN test run
decided it. Not every decision's digest moved -- only ones decided after
the schema changed, which is every decision this suite now makes, since
the suite runs against today's migrated schema. A row that was already
on disk before today never gets touched at all, which is exactly what
this file checks.
"""

from __future__ import annotations

from pathlib import Path
from zoneinfo import ZoneInfo

from onedoor.connectors import mock
from onedoor.decision_digest import canonical_row_json, decision_digest
from onedoor.guardrail.executor import EngineConfig, evaluate_and_execute
from onedoor.guardrail.registry import ConnectorRegistry
from onedoor.store.db import _MIGRATIONS_DIR, run_migrations
from onedoor.store.db import connect as db_connect
from tests.conftest import FROZEN_NOW, make_request


def test_a_decision_row_written_before_the_migration_is_unchanged_after_it(
    tmp_path: Path,
) -> None:
    path = str(tmp_path / "pre_0058.db")
    conn = db_connect(path)
    conn.execute(
        "CREATE TABLE IF NOT EXISTS schema_migrations "
        "(version TEXT PRIMARY KEY, applied_at TEXT NOT NULL)"
    )
    for migration_path in sorted(_MIGRATIONS_DIR.glob("*.sql")):
        if migration_path.name[:4] == "0058":
            continue
        conn.executescript(migration_path.read_text(encoding="utf-8"))
        conn.execute(
            "INSERT INTO schema_migrations (version, applied_at) VALUES (?, datetime('now'))",
            (migration_path.name,),
        )
    columns_before = {row[1] for row in conn.execute("PRAGMA table_info(policies)")}
    assert "sensitive_params_json" not in columns_before

    # Seeded by a raw INSERT, never today's upsert() -- a policy decided
    # against before this migration existed was necessarily written by
    # whatever code was current then, on the schema as it stood then, not
    # by calling tomorrow's upsert() back in time.
    conn.execute(
        "INSERT INTO policies (action_type, tier, dry_run, compensating_command, updated_at) "
        "VALUES ('demo.pre_migration_probe', 1, 0, 'demo.restore', datetime('now'))"
    )
    registry = ConnectorRegistry()
    registry.register("demo.pre_migration_probe", mock.act_ok)
    config = EngineConfig(
        approval_ttl_seconds=3600,
        connector_timeout_seconds=1.0,
        tz=ZoneInfo("Europe/Amsterdam"),
    )
    result = evaluate_and_execute(
        make_request("demo.pre_migration_probe", {}),
        conn=conn,
        registry=registry,
        config=config,
        now=FROZEN_NOW,
    )
    audit_id = result.audit_id
    assert audit_id is not None

    row_before = conn.execute("SELECT * FROM actions_audit WHERE id=?", (audit_id,)).fetchone()
    bytes_before = canonical_row_json(dict(row_before))
    digest_before = decision_digest(row_before)

    applied = run_migrations(conn)
    assert any(name.startswith("0058") for name in applied)
    columns_after = {row[1] for row in conn.execute("PRAGMA table_info(policies)")}
    assert "sensitive_params_json" in columns_after

    row_after = conn.execute("SELECT * FROM actions_audit WHERE id=?", (audit_id,)).fetchone()
    bytes_after = canonical_row_json(dict(row_after))
    digest_after = decision_digest(row_after)

    assert bytes_after == bytes_before
    assert digest_after == digest_before
