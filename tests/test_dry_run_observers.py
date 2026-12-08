"""`python -m onedoor.dry_run_observers`: the read-only command, exercised
end to end against a real database and a real shipped pack."""

from __future__ import annotations

from pathlib import Path

import pytest

from onedoor.dry_run_observers import EXIT_USAGE_ERROR, main
from onedoor.guardrail import policy_loader
from onedoor.guardrail.models import Bounds, Policy, Tier
from onedoor.store.db import Database


def _db_with(tmp_path: Path, *policies: Policy) -> Path:
    path = tmp_path / "check.db"
    database = Database(str(path))
    database.init()
    conn = database.connect()
    for policy in policies:
        policy_loader.upsert(conn, policy)
    conn.close()
    return path


def test_a_database_with_a_rehearsing_observe_policy_is_named_and_exits_1(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = _db_with(
        tmp_path,
        Policy(action_type="demo.still_dry", tier=Tier.OBSERVE, bounds=Bounds()),
    )
    rc = main(["--db", str(path)])
    out = capsys.readouterr().out
    assert rc == 1
    assert "demo.still_dry" in out


def test_a_database_with_no_rehearsing_observe_policy_says_none_and_exits_0(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = _db_with(
        tmp_path,
        Policy(action_type="demo.already_live", tier=Tier.OBSERVE, dry_run=False, bounds=Bounds()),
    )
    rc = main(["--db", str(path)])
    out = capsys.readouterr().out
    assert rc == 0
    assert "none" in out
    assert "demo.already_live" not in out


def test_a_missing_database_is_a_usage_error_not_a_crash(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    rc = main(["--db", str(tmp_path / "nope.db")])
    assert rc == EXIT_USAGE_ERROR


def test_the_shipped_payments_pack_has_none_left_rehearsing(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """`onedoor/templates/payments/policies.yaml`'s own `ledger.read` sets
    `dry_run: false` -- this is the live proof that it still does."""
    rc = main(["--pack", "payments"])
    out = capsys.readouterr().out
    assert rc == 0
    assert "none" in out


def test_an_unknown_pack_name_is_a_usage_error_naming_the_known_ones(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit) as excinfo:
        main(["--pack", "not-a-real-pack"])
    assert excinfo.value.code == EXIT_USAGE_ERROR
    assert "payments" in capsys.readouterr().err


def test_db_and_pack_are_mutually_exclusive(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit):
        main(["--db", "x.db", "--pack", "payments"])
