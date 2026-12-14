"""`python -m onedoor.export`: audit rows as stored, one JSON object per line.

Every check this covers, both directions: round-trip against the database row,
byte-identical repeat exports, the `.sha256` sidecar verifying, and `--since` filtering
exactly at the boundary.
"""

from __future__ import annotations

import hashlib
import json
from datetime import timedelta
from pathlib import Path
from sqlite3 import Connection

import pytest

from onedoor.export import export_rows, main, write_export
from onedoor.guardrail.decision import decide_and_reserve
from onedoor.guardrail.executor import EngineConfig
from onedoor.store.db import Database
from tests.conftest import FROZEN_NOW, make_request


def _decide(conn: Connection, config: EngineConfig, *, when: object = FROZEN_NOW) -> None:
    decide_and_reserve(make_request("demo.toggle", {"x": 1}), conn=conn, config=config, now=when)  # type: ignore[arg-type]


def test_export_round_trips_every_row(
    conn: Connection, config: EngineConfig, tmp_path: Path
) -> None:
    for i in range(3):
        _decide(conn, config, when=FROZEN_NOW + timedelta(seconds=i))

    expected = [dict(row) for row in conn.execute("SELECT * FROM actions_audit ORDER BY id ASC")]
    assert len(expected) == 3
    # `resumes_audit_id` (migration 0025), `decide_principal` (migration 0029),
    # This list is deliberately kept separate from `canonical_row_record`'s own
    # `OMIT_WHEN_NONE` rather than imported from it: a test that merely replays the
    # production list can never catch a mistake IN that list, since both sides would
    # drift together. Every migration that adds a new omit-when-None column must add
    # it here too, in the same change -- this has already happened once: migration
    # 0054 added `resume_thread_id`/`resume_tool_call_id` to `canonical_row_record`'s
    # own list correctly, but not to this one, so this test failed comparing a
    # database row that still carried those two columns against an export that had
    # already (correctly) dropped them.
    #
    # `resume_digest_expected`/`resume_digest_actual` (migration 0031),
    # `permit_jti` (migration 0032), `untrusted_matched_json` (migration
    # 0034; `unlisted_matched_json`, migration 0061, the same), `sequence_events_considered`/`sequence_rule_matched`/
    # `sequence_history_incomplete` (migration 0037), `plan_ref`/
    # `plan_consumed_count_after`/`plan_consumed_amount_after` (migration
    # 0039), `approvers_json`/`escalated_to`/`escalated_at` (migration
    # 0041), `resume_key_principal_mismatch` (migration 0051), and
    # `resume_thread_id`/`resume_tool_call_id` (migration 0054), and
    # `packet_digest`/`packet_format`/`basis`/`renderer` (migration 0056) are
    # the deliberate exceptions: each omitted by `canonical_row_record`
    # whenever it is None, so an ordinary row (no resumption, no decide key,
    # no resume mismatch, no bound permit, no policy using untrusted-input or
    # sequence checks, no plan match, no cross-principal resume-key lookup,
    # no unknown-outcome hold, no approval resolved) exports as it would
    # without the column existing at all -- see that function's own
    # docstring for why. This row is none of those.
    for row in expected:
        assert row.pop("resumes_audit_id") is None
        assert row.pop("decide_principal") is None
        assert row.pop("resume_digest_expected") is None
        assert row.pop("resume_digest_actual") is None
        assert row.pop("permit_jti") is None
        assert row.pop("untrusted_matched_json") is None
        assert row.pop("unlisted_matched_json") is None
        assert row.pop("sequence_events_considered") is None
        assert row.pop("sequence_rule_matched") is None
        assert row.pop("sequence_history_incomplete") is None
        assert row.pop("plan_ref") is None
        assert row.pop("plan_consumed_count_after") is None
        assert row.pop("plan_consumed_amount_after") is None
        assert row.pop("approvers_json") is None
        assert row.pop("escalated_to") is None
        assert row.pop("escalated_at") is None
        assert row.pop("resume_key_principal_mismatch") is None
        assert row.pop("resume_thread_id") is None
        assert row.pop("resume_tool_call_id") is None
        assert row.pop("packet_digest") is None
        assert row.pop("packet_format") is None
        assert row.pop("basis") is None
        assert row.pop("renderer") is None
        assert row.pop("agent_identity_json") is None

    out = tmp_path / "export.jsonl"
    count = write_export(conn, out)
    assert count == 3

    exported = [json.loads(line) for line in out.read_text(encoding="utf-8").splitlines()]
    assert exported == expected, "every exported row must equal its database row, field for field"


def test_two_exports_of_the_same_data_are_byte_identical(
    conn: Connection, config: EngineConfig, tmp_path: Path
) -> None:
    for i in range(4):
        _decide(conn, config, when=FROZEN_NOW + timedelta(seconds=i))

    out1 = tmp_path / "a.jsonl"
    out2 = tmp_path / "b.jsonl"
    write_export(conn, out1)
    write_export(conn, out2)
    assert out1.read_bytes() == out2.read_bytes()


def test_the_sha256_sidecar_verifies(
    conn: Connection, config: EngineConfig, tmp_path: Path
) -> None:
    _decide(conn, config)
    out = tmp_path / "export.jsonl"
    write_export(conn, out)

    sidecar = tmp_path / "export.jsonl.sha256"
    assert sidecar.exists()
    digest, _, name = sidecar.read_text(encoding="utf-8").strip().partition("  ")
    assert name == out.name
    assert digest == hashlib.sha256(out.read_bytes()).hexdigest()


def test_since_filters_correctly_at_the_boundary(conn: Connection, config: EngineConfig) -> None:
    before = FROZEN_NOW
    boundary = FROZEN_NOW + timedelta(seconds=1)
    after = FROZEN_NOW + timedelta(seconds=2)
    _decide(conn, config, when=before)
    _decide(conn, config, when=boundary)
    _decide(conn, config, when=after)

    rows = export_rows(conn, since=boundary)
    assert len(rows) == 2, "the boundary row and everything after it, never the row before"
    kept_times = {row["created_at"] for row in rows}
    assert all(t >= boundary.isoformat() for t in kept_times)

    just_after_boundary = boundary + timedelta(microseconds=1)
    rows_after = export_rows(conn, since=just_after_boundary)
    assert len(rows_after) == 1, "one microsecond past the boundary row excludes it"


def test_since_orders_a_fractional_instant_after_the_same_whole_second(
    conn: Connection, config: EngineConfig
) -> None:
    """A row at `T` (no microseconds) and one at `T + 0.5s` (fractional, same second):
    the fractional row is chronologically later and must not be excluded by `--since T`,
    and `--since (T + 0.5s)` must exclude the whole-second row that preceded it."""
    whole_second = FROZEN_NOW.replace(microsecond=0)
    fractional = FROZEN_NOW.replace(microsecond=500_000)
    _decide(conn, config, when=whole_second)
    _decide(conn, config, when=fractional)

    assert len(export_rows(conn, since=whole_second)) == 2
    assert len(export_rows(conn, since=fractional)) == 1
    assert export_rows(conn, since=fractional)[0]["created_at"] == fractional.isoformat()


def test_cli_writes_export_and_sidecar(tmp_path: Path, config: EngineConfig) -> None:
    db_path = tmp_path / "cli.db"
    database = Database(str(db_path))
    database.init()
    conn = database.connect()
    try:
        _decide(conn, config)
    finally:
        conn.close()

    out = tmp_path / "cli-export.jsonl"
    rc = main(["--store", str(db_path), "--out", str(out)])
    assert rc == 0
    assert out.exists()
    assert (tmp_path / "cli-export.jsonl.sha256").exists()
    assert len(out.read_text(encoding="utf-8").splitlines()) == 1


def test_no_float_ever_appears_in_an_exported_row(conn: Connection, config: EngineConfig) -> None:
    _decide(conn, config)
    for row in export_rows(conn):
        for value in row.values():
            assert not isinstance(value, float), f"a float leaked into an export row: {row!r}"


def test_missing_store_is_a_clear_argument_error(tmp_path: Path) -> None:
    with pytest.raises(SystemExit):
        main(["--store", str(tmp_path / "does-not-exist.db"), "--out", str(tmp_path / "o.jsonl")])
