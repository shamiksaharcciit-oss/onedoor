from __future__ import annotations

import logging
import re
import warnings
from datetime import timedelta
from pathlib import Path
from sqlite3 import Connection

import pytest

from onedoor.guardrail import policy_loader
from onedoor.guardrail.models import Bounds, Policy, Tier
from onedoor.guardrail.policy import PolicyStore, dry_run_observers
from tests.conftest import _CONFIG_DIR, FROZEN_NOW

_DOCS_ROOT = Path(__file__).resolve().parents[2] / "docs"


def test_seed_file_is_idempotent(conn: Connection) -> None:
    before = conn.execute("SELECT COUNT(*) c FROM policies").fetchone()["c"]
    policy_loader.load_file(conn, _CONFIG_DIR / "policies.yaml")
    after = conn.execute("SELECT COUNT(*) c FROM policies").fetchone()["c"]
    assert before == after  # re-loading changes nothing


def test_tier1_without_compensation_is_rejected(conn: Connection, tmp_path: Path) -> None:
    bad = tmp_path / "bad.yaml"
    bad.write_text(
        "policies:\n  - action_type: bad.action\n    tier: 1\n    dry_run: false\n",
        encoding="utf-8",
    )
    count_before = conn.execute("SELECT COUNT(*) c FROM policies").fetchone()["c"]
    with pytest.raises(ValueError, match="compensating_command"):
        policy_loader.load_file(conn, bad)
    # Fail-closed: nothing was written.
    count_after = conn.execute("SELECT COUNT(*) c FROM policies").fetchone()["c"]
    assert count_before == count_after


def test_a_tier_0_policy_still_rehearsing_warns_once_by_name(
    conn: Connection, tmp_path: Path
) -> None:
    """0.14.0: tier 0 (OBSERVE) now honours `dry_run`, which defaults true
    for every tier -- a deployer who never set `dry_run: false` on an
    OBSERVE policy is about to find it silently rehearsing instead of
    reading, exactly as every other tier already would. One warning per
    such policy, naming it, at the one load this function always is."""
    path = tmp_path / "rehearsing.yaml"
    path.write_text(
        "policies:\n"
        "  - action_type: demo.still_dry\n"
        "    tier: 0\n"
        "  - action_type: demo.already_live\n"
        "    tier: 0\n"
        "    dry_run: false\n"
        "  - action_type: demo.also_still_dry\n"
        "    tier: 0\n",
        encoding="utf-8",
    )
    with pytest.warns(UserWarning) as caught:
        policy_loader.load_file(conn, path)
    messages = [str(w.message) for w in caught.list]
    assert len(messages) == 2, messages
    assert any("demo.still_dry" in m for m in messages)
    assert any("demo.also_still_dry" in m for m in messages)
    assert not any("demo.already_live" in m for m in messages)


def test_the_same_warning_reaches_the_logger_even_with_python_warnings_filtered(
    conn: Connection, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """`warnings.warn` alone is not enough: `-W ignore` / `PYTHONWARNINGS=ignore`
    (plenty of real deployments run with warnings filtered, intentionally or
    not) would silence it, and a startup message that only an interactive
    `pytest.warns` can observe is not the "lands in the startup log" message
    this is supposed to be. Filtered here with `warnings.simplefilter("ignore")`
    -- the message must still reach `caplog` at WARNING, by name."""
    path = tmp_path / "rehearsing.yaml"
    path.write_text("policies:\n  - action_type: demo.still_dry\n    tier: 0\n", encoding="utf-8")
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        with caplog.at_level(logging.WARNING, logger="onedoor.guardrail.policy_loader"):
            policy_loader.load_file(conn, path)
    records = [r for r in caplog.records if r.name == "onedoor.guardrail.policy_loader"]
    assert any(
        r.levelno == logging.WARNING and "demo.still_dry" in r.getMessage() for r in records
    ), [r.getMessage() for r in records]


def test_dry_run_observers_reads_the_same_is_dry_formula_decide_does() -> None:
    """A policy's own `dry_run_until` window makes `dry_run_observers` agree
    with `decision.py`'s own `is_dry` -- not just the plain `dry_run` flag --
    and a non-OBSERVE tier is never named here even when it is rehearsing,
    since this function is specifically about the tier that is NEW to
    honouring dry-run in 0.14.0, not every rehearsing policy there is."""
    live = Policy(action_type="a.live", tier=Tier.OBSERVE, dry_run=False, bounds=Bounds())
    still_dry = Policy(action_type="a.dry", tier=Tier.OBSERVE, bounds=Bounds())
    window_open = Policy(
        action_type="a.window_open",
        tier=Tier.OBSERVE,
        dry_run=False,
        dry_run_until=FROZEN_NOW + timedelta(hours=1),
        bounds=Bounds(),
    )
    window_closed = Policy(
        action_type="a.window_closed",
        tier=Tier.OBSERVE,
        dry_run=False,
        dry_run_until=FROZEN_NOW - timedelta(hours=1),
        bounds=Bounds(),
    )
    rehearsing_tier_1 = Policy(
        action_type="a.tier1_dry",
        tier=Tier.AUTO,
        compensating_command="a.undo",
        bounds=Bounds(),
    )
    observed = dry_run_observers(
        [live, still_dry, window_open, window_closed, rehearsing_tier_1], FROZEN_NOW
    )
    assert [p.action_type for p in observed] == ["a.dry", "a.window_open"]


def test_bounds_and_caps_round_trip(conn: Connection) -> None:
    policy = PolicyStore().get(conn, "demo.toggle")
    assert policy.bounds.required == ["target", "state"]
    assert policy.compensating_command == "demo.restore"
    capped = PolicyStore().get(conn, "demo.capped")
    assert capped.caps.daily_rate == 2


def test_a_compensating_command_naming_nothing_is_rejected(
    conn: Connection, tmp_path: Path
) -> None:
    """An undo of this action would have nowhere to go -- caught when the
    policy loads, not only when an operator actually attempts the undo."""
    bad = tmp_path / "bad_reversal.yaml"
    bad.write_text(
        "policies:\n"
        "  - action_type: ghost.action\n"
        "    tier: 1\n"
        "    dry_run: false\n"
        "    compensating_command: ghost.nowhere\n",
        encoding="utf-8",
    )
    count_before = conn.execute("SELECT COUNT(*) c FROM policies").fetchone()["c"]
    with pytest.raises(ValueError, match="compensating_command 'ghost.nowhere'"):
        policy_loader.load_file(conn, bad)
    count_after = conn.execute("SELECT COUNT(*) c FROM policies").fetchone()["c"]
    assert count_before == count_after  # fail-closed: nothing was written


def test_two_policies_naming_each_other_as_their_own_reversal_both_load(
    conn: Connection, tmp_path: Path
) -> None:
    """The common shape -- A's reversal is B, B's reversal is A -- must
    validate regardless of which one happens to be checked first, since
    neither exists in the table yet when the file is loaded."""
    pair = tmp_path / "pair.yaml"
    pair.write_text(
        "policies:\n"
        "  - action_type: pair.forward\n"
        "    tier: 1\n"
        "    dry_run: false\n"
        "    compensating_command: pair.reverse\n"
        "  - action_type: pair.reverse\n"
        "    tier: 1\n"
        "    dry_run: false\n"
        "    compensating_command: pair.forward\n",
        encoding="utf-8",
    )
    assert policy_loader.load_file(conn, pair) == 2


def test_a_reversal_already_in_the_table_satisfies_a_new_policy(
    conn: Connection, tmp_path: Path
) -> None:
    """A policy's own reversal need not be declared in the SAME file -- one
    already loaded (here, the real config's own `demo.restore`) satisfies it
    too."""
    extra = tmp_path / "extra.yaml"
    extra.write_text(
        "policies:\n"
        "  - action_type: extra.action\n"
        "    tier: 1\n"
        "    dry_run: false\n"
        "    compensating_command: demo.restore\n",
        encoding="utf-8",
    )
    assert policy_loader.load_file(conn, extra) == 1


def test_upsert_called_directly_does_not_check_the_reversal_target() -> None:
    """`upsert`'s own direct `validate_policy` call passes no
    `known_action_types` -- it validates one policy with no view of what
    else exists, so it cannot reject one for a fact it has no way to know.
    `load_file` is where this check actually runs."""
    from onedoor.guardrail.models import Bounds, Policy, Tier

    policy = Policy(
        action_type="solo.action",
        tier=Tier.AUTO,
        dry_run=False,
        compensating_command="solo.nowhere",
        bounds=Bounds(strict_params=False),
    )
    policy_loader.validate_policy(policy)  # must not raise


def test_an_empty_compensating_command_is_not_a_dangling_reversal() -> None:
    """A policy that declares `compensating_command=""` means it has none --
    the same falsy check the presence rule above already uses -- not a
    target to resolve. A fixture using the empty string for "no reversal"
    (an OBSERVE action, which needs none at all) must load regardless of
    what `known_action_types` does or does not contain, including an empty
    set."""
    from onedoor.guardrail.models import Bounds, Policy, Tier

    policy = Policy(
        action_type="reports.read",
        tier=Tier.OBSERVE,
        dry_run=False,
        compensating_command="",
        bounds=Bounds(strict_params=False),
    )
    policy_loader.validate_policy(policy, known_action_types=frozenset())  # must not raise


def test_the_policy_reference_names_the_real_load_and_decision_time_behavior() -> None:
    """`docs/policy-reference.md`'s own compensating_command field note once
    said the named action type is "not checked to exist, at load time or at
    decision time" -- true before this fix, false after it (`load_file`
    now refuses an undeclared target). A doc that still said so would send an
    operator looking for a safety net that `load_file` already provides, or
    away from the gap that genuinely remains (a policy loaded through
    `upsert` directly, bypassing that check). Pinned here rather than left to
    drift again the way the vocabulary list once did (see
    `test_reason_vocabulary.py`'s own history of the same failure mode)."""
    doc = (_DOCS_ROOT / "policy-reference.md").read_text(encoding="utf-8")
    flat = re.sub(r"\s+", " ", doc)  # line-wrap-proof: word boundaries only

    # The corrected claims, word for word (modulo wrapping).
    assert (
        "`load_file` — the batch loader run at boot — refuses a policy whose "
        "compensating_command names no action type anywhere in the table or "
        "the same file"
    ) in flat
    assert "does **not** check this" in flat
    assert "denied exactly like any other unregistered action type" in flat
    assert "default_deny" in flat

    # The superseded claim must not survive anywhere in the current text.
    assert not re.search(r"not checked to exist, at load time or at decision time", flat)
