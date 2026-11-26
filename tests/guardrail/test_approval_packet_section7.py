"""approval-packet-v1.md Section 7 (migration `0056`, 0.13): the four
values carried on the decision that resolves an approval, never as packet
members. This is the plumbing commit 4 (0.13) adds -- the columns, the
`decision_digest` omission, the `bound_permit` claim and the export line --
no caller wires a real packet into `create`/`cas_approve`/`deny` yet (that
is commit 5), so every case here passes the values straight to the
lower-level function being tested.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from uuid import uuid4

from onedoor.decision_digest import decision_digest
from onedoor.export import write_export
from onedoor.guardrail import audit
from onedoor.guardrail.models import CheckId, Decision, PolicyDecision, Tier
from onedoor.store.db import _MIGRATIONS_DIR, run_migrations
from tests.conftest import make_request


def test_a_resolving_decision_can_carry_all_four_values(conn: sqlite3.Connection) -> None:
    req = make_request("payments.transfer")
    decision = PolicyDecision(
        decision=Decision.DENIED,
        effective_tier=Tier.CONFIRM,
        nominal_tier=Tier.CONFIRM,
        reason_code=CheckId.BOUNDS,
    )
    audit_id = audit.append(
        conn,
        req,
        decision,
        kind="decision",
        now=req.created_at,
        packet_digest="sha-256=:WlKxX4hLZP1GvgYj9qN6sGKkg/rc8L/8uDRC45V0Bcg=:",
        packet_format="onedoor-approval-packet/1",
        basis="stated_by_caller",
        renderer="onedoor-studio-approval-view/1",
    )
    row = conn.execute("SELECT * FROM actions_audit WHERE id=?", (audit_id,)).fetchone()
    assert row["packet_digest"] == "sha-256=:WlKxX4hLZP1GvgYj9qN6sGKkg/rc8L/8uDRC45V0Bcg=:"
    assert row["packet_format"] == "onedoor-approval-packet/1"
    assert row["basis"] == "stated_by_caller"
    assert row["renderer"] == "onedoor-studio-approval-view/1"


def test_a_decision_that_never_resolves_an_approval_leaves_all_four_null(
    conn: sqlite3.Connection,
) -> None:
    req = make_request("demo.read")
    decision = PolicyDecision(
        decision=Decision.EXECUTED,
        effective_tier=Tier.OBSERVE,
        nominal_tier=Tier.OBSERVE,
        reason_code=CheckId.KILL_SWITCH,
    )
    audit_id = audit.append(conn, req, decision, kind="decision", now=req.created_at)
    row = conn.execute("SELECT * FROM actions_audit WHERE id=?", (audit_id,)).fetchone()
    assert row["packet_digest"] is None
    assert row["packet_format"] is None
    assert row["basis"] is None
    assert row["renderer"] is None


def test_renderer_stays_absent_from_the_export_line_when_unset_but_the_other_three_appear(
    conn: sqlite3.Connection, tmp_path: Path
) -> None:
    req = make_request("payments.transfer")
    decision = PolicyDecision(
        decision=Decision.DENIED,
        effective_tier=Tier.CONFIRM,
        nominal_tier=Tier.CONFIRM,
        reason_code=CheckId.BOUNDS,
    )
    audit.append(
        conn,
        req,
        decision,
        kind="decision",
        now=req.created_at,
        packet_digest="sha-256=:WlKxX4hLZP1GvgYj9qN6sGKkg/rc8L/8uDRC45V0Bcg=:",
        packet_format="onedoor-approval-packet/1",
        basis="stated_by_caller",
        # renderer omitted: nothing drew a page for this decision.
    )
    out = tmp_path / "export.jsonl"
    write_export(conn, out)
    exported = [json.loads(line) for line in out.read_text(encoding="utf-8").splitlines()]
    row = next(r for r in exported if r["request_id"] == str(req.request_id))
    assert row["packet_digest"] == "sha-256=:WlKxX4hLZP1GvgYj9qN6sGKkg/rc8L/8uDRC45V0Bcg=:"
    assert row["packet_format"] == "onedoor-approval-packet/1"
    assert row["basis"] == "stated_by_caller"
    assert "renderer" not in row, "an unset Section 7 value must be OMITTED, never null"


def test_all_four_are_absent_from_the_export_line_for_an_ordinary_row(
    conn: sqlite3.Connection, tmp_path: Path
) -> None:
    req = make_request("demo.read")
    decision = PolicyDecision(
        decision=Decision.EXECUTED,
        effective_tier=Tier.OBSERVE,
        nominal_tier=Tier.OBSERVE,
        reason_code=CheckId.KILL_SWITCH,
    )
    audit.append(conn, req, decision, kind="decision", now=req.created_at)
    out = tmp_path / "export.jsonl"
    write_export(conn, out)
    exported = [json.loads(line) for line in out.read_text(encoding="utf-8").splitlines()]
    row = next(r for r in exported if r["request_id"] == str(req.request_id))
    for key in ("packet_digest", "packet_format", "basis", "renderer"):
        assert key not in row


def _apply_migrations_up_to(conn: sqlite3.Connection, *, before: str) -> None:
    conn.execute(
        "CREATE TABLE IF NOT EXISTS schema_migrations "
        "(version TEXT PRIMARY KEY, applied_at TEXT NOT NULL)"
    )
    for path in sorted(_MIGRATIONS_DIR.glob("*.sql")):
        if path.name >= before:
            continue
        conn.executescript(path.read_text(encoding="utf-8"))
        conn.execute(
            "INSERT INTO schema_migrations (version, applied_at) VALUES (?, datetime('now'))",
            (path.name,),
        )


def _legacy_row(conn: sqlite3.Connection, *, request_id: str) -> None:
    conn.execute(
        "INSERT INTO actions_audit "
        "(request_id, kind, action_type, source, params_json, decision, reason_code, "
        "nominal_tier, effective_tier, created_at, protocol) "
        "VALUES (?, 'exec_intent', 'demo.legacy', 'ui', '{}', 'executed', 'passed', 1, 1, "
        "'2026-07-05T12:00:00Z', 'aadp/0.2')",
        (request_id,),
    )


def test_a_pre_0056_row_keeps_its_decision_digest_after_0056(tmp_path: Path) -> None:
    """Mirrors `test_decision_digest_stability_v6.py`'s own `/6` case, for
    migration `0056`: a row sealed before this migration must not change
    `decision_digest` the moment `ALTER TABLE` gives it four new NULL
    columns.
    """
    conn = sqlite3.connect(str(tmp_path / "legacy.db"))
    conn.row_factory = sqlite3.Row
    _apply_migrations_up_to(conn, before="0056_approval_packet_section7.sql")

    columns_before = {r["name"] for r in conn.execute("PRAGMA table_info(actions_audit)")}
    assert "packet_digest" not in columns_before, "schema is not actually pre-0056"

    request_id = str(uuid4())
    _legacy_row(conn, request_id=request_id)
    row_before = conn.execute(
        "SELECT * FROM actions_audit WHERE request_id=?", (request_id,)
    ).fetchone()
    digest_before = decision_digest(row_before)

    applied = run_migrations(conn)
    assert "0056_approval_packet_section7.sql" in applied

    row_after = conn.execute(
        "SELECT * FROM actions_audit WHERE request_id=?", (request_id,)
    ).fetchone()
    assert row_after["packet_digest"] is None
    digest_after = decision_digest(row_after)
    assert digest_after == digest_before, "decision_digest moved when 0056 only added NULL columns"
    conn.close()
