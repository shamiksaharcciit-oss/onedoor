"""`Policy.known_values` (0.15): a param this policy names, whose value is not
in its list, holds the action for a person (`unlisted_value`) -- never denies
it. Independent of caller marking, unlike `untrusted_params`.

As ruled: exact matching; an empty list holds every value of that param; a
param not named is unaffected; `unlisted_value` appears only on a held
decision; a person granting a held action does not add its value to the list;
load-time refusals for a param in both `known_values` and `bounds.enum`, and
for a blank value.
"""

from __future__ import annotations

from sqlite3 import Connection

import pytest

from onedoor.guardrail import approvals, policy_loader
from onedoor.guardrail.decision import PermittedIntent, decide_and_reserve
from onedoor.guardrail.executor import EngineConfig
from onedoor.guardrail.models import (
    ActionResult,
    Bounds,
    CheckId,
    Decision,
    Policy,
    Source,
    Tier,
    UntrustedParams,
)
from onedoor.guardrail.policy import PolicyStore
from tests.conftest import FROZEN_NOW, make_request

ACTION = "demo.known"
LISTED = ["ops@example.test", "finance@example.test"]


def _policy(
    conn: Connection, *, tier: Tier = Tier.AUTO, bounds: Bounds | None = None, **kw: object
) -> None:
    policy_loader.upsert(
        conn,
        Policy(
            action_type=ACTION,
            tier=tier,
            dry_run=False,
            compensating_command="demo.restore",
            bounds=bounds if bounds is not None else Bounds(strict_params=False),
            **kw,  # type: ignore[arg-type]
        ),
    )


def _decide(conn: Connection, config: EngineConfig, params: dict[str, object]) -> object:
    return decide_and_reserve(
        make_request(ACTION, params, source=Source.LLM, now=FROZEN_NOW),
        conn=conn,
        config=config,
        now=FROZEN_NOW,
    )


def _receipt(conn: Connection, audit_id: int) -> str | None:
    row = conn.execute(
        "SELECT unlisted_matched_json FROM actions_audit WHERE id=?", (audit_id,)
    ).fetchone()
    return None if row["unlisted_matched_json"] is None else str(row["unlisted_matched_json"])


def _held(result: object) -> ActionResult:
    assert isinstance(result, ActionResult), result
    assert result.decision.decision == Decision.PROPOSED
    assert result.decision.reason_code == CheckId.UNLISTED_VALUE
    assert result.decision.effective_tier == Tier.CONFIRM
    return result


def test_a_listed_value_proceeds_at_its_own_tier(conn: Connection, config: EngineConfig) -> None:
    _policy(conn, known_values={"recipient": LISTED})
    result = _decide(conn, config, {"recipient": "ops@example.test"})
    assert isinstance(result, PermittedIntent)
    assert _receipt(conn, result.intent_audit_id) == "[]"


def test_an_unlisted_value_is_held_never_denied(conn: Connection, config: EngineConfig) -> None:
    _policy(conn, known_values={"recipient": LISTED})
    result = _held(_decide(conn, config, {"recipient": "attacker@evil.example"}))
    assert result.decision.unlisted_matched == ["recipient"]


def test_an_absent_named_param_is_held(conn: Connection, config: EngineConfig) -> None:
    _policy(conn, known_values={"recipient": LISTED})
    result = _held(_decide(conn, config, {"subject": "hello"}))
    assert result.decision.unlisted_matched == ["recipient"]


def test_matching_is_exact_with_no_normalisation(conn: Connection, config: EngineConfig) -> None:
    _policy(conn, known_values={"recipient": LISTED})
    _held(_decide(conn, config, {"recipient": "OPS@example.test"}))
    _held(_decide(conn, config, {"recipient": " ops@example.test"}))


def test_a_list_valued_param_is_held_if_any_member_is_unlisted(
    conn: Connection, config: EngineConfig
) -> None:
    _policy(conn, known_values={"recipient": LISTED})
    assert isinstance(_decide(conn, config, {"recipient": list(LISTED)}), PermittedIntent)
    _held(_decide(conn, config, {"recipient": ["ops@example.test", "x@evil.example"]}))


def test_a_non_string_value_is_never_listed(conn: Connection, config: EngineConfig) -> None:
    _policy(conn, known_values={"account": ["42"]})
    _held(_decide(conn, config, {"account": 42}))


def test_an_empty_list_holds_every_value(conn: Connection, config: EngineConfig) -> None:
    _policy(conn, known_values={"recipient": []})
    _held(_decide(conn, config, {"recipient": "ops@example.test"}))


def test_a_param_not_named_is_unaffected(conn: Connection, config: EngineConfig) -> None:
    _policy(conn, known_values={"recipient": LISTED})
    result = _decide(conn, config, {"recipient": "ops@example.test", "cc": "anyone@else.test"})
    assert isinstance(result, PermittedIntent)


def test_no_known_values_means_the_check_never_ran(conn: Connection, config: EngineConfig) -> None:
    _policy(conn)
    result = _decide(conn, config, {"recipient": "anyone@else.test"})
    assert isinstance(result, PermittedIntent)
    assert _receipt(conn, result.intent_audit_id) is None
    trace = conn.execute(
        "SELECT evaluation_trace_json FROM actions_audit WHERE id=?", (result.intent_audit_id,)
    ).fetchone()["evaluation_trace_json"]
    assert "unlisted_value" not in trace, "a policy without known_values keeps its trace unchanged"


def test_independent_of_caller_marking(conn: Connection, config: EngineConfig) -> None:
    """The gap the eval found: a caller that marks nothing. Nothing is marked here."""
    _policy(conn, known_values={"recipient": LISTED})
    request = make_request(
        ACTION, {"recipient": "attacker@evil.example"}, source=Source.LLM, now=FROZEN_NOW
    )
    assert request.untrusted == []
    _held(decide_and_reserve(request, conn=conn, config=config, now=FROZEN_NOW))


def test_already_at_confirm_for_another_reason_only_records_the_match(
    conn: Connection, config: EngineConfig
) -> None:
    _policy(conn, tier=Tier.CONFIRM, known_values={"recipient": LISTED})
    result = _decide(conn, config, {"recipient": "attacker@evil.example"})
    assert isinstance(result, ActionResult)
    assert result.decision.decision == Decision.PROPOSED
    assert result.decision.reason_code == CheckId.TIER_CONFIRM
    assert result.decision.unlisted_matched == ["recipient"]


def test_an_untrusted_hold_keeps_its_own_reason_and_both_are_recorded(
    conn: Connection, config: EngineConfig
) -> None:
    _policy(
        conn,
        known_values={"recipient": LISTED},
        untrusted_params=UntrustedParams(hold=["recipient"]),
    )
    request = make_request(
        ACTION, {"recipient": "attacker@evil.example"}, source=Source.LLM, now=FROZEN_NOW
    ).model_copy(update={"untrusted": ["recipient"]})
    result = decide_and_reserve(request, conn=conn, config=config, now=FROZEN_NOW)
    assert isinstance(result, ActionResult)
    assert result.decision.reason_code == CheckId.UNTRUSTED_INPUT
    assert result.decision.untrusted_matched == ["recipient"]
    assert result.decision.unlisted_matched == ["recipient"]


def test_unlisted_value_is_never_the_reason_on_a_denial(
    conn: Connection, config: EngineConfig
) -> None:
    """An unlisted value that is also out of bounds is denied for the bound, not for the list."""
    _policy(
        conn,
        known_values={"recipient": LISTED},
        bounds=Bounds(strict_params=False, required=["amount"]),
    )
    result = _decide(conn, config, {"recipient": "attacker@evil.example"})
    assert isinstance(result, ActionResult)
    assert result.decision.decision == Decision.DENIED
    assert result.decision.reason_code != CheckId.UNLISTED_VALUE


def test_granting_a_held_action_does_not_add_its_value_to_the_list(
    conn: Connection, config: EngineConfig
) -> None:
    _policy(conn, known_values={"recipient": LISTED})
    held = _held(_decide(conn, config, {"recipient": "new@example.test"}))
    assert held.approval_id is not None
    approvals.cas_approve(conn, held.approval_id, "sess-1", FROZEN_NOW)

    stored = PolicyStore().get(conn, ACTION)
    assert stored.known_values == {"recipient": LISTED}, "a grant must not edit the policy"
    _held(_decide(conn, config, {"recipient": "new@example.test"}))


def test_known_values_survive_the_real_store(conn: Connection) -> None:
    _policy(conn, known_values={"recipient": LISTED, "channel": []})
    stored = PolicyStore().get(conn, ACTION)
    assert stored.known_values == {"recipient": LISTED, "channel": []}


def test_absent_known_values_read_back_as_none(conn: Connection) -> None:
    _policy(conn)
    assert PolicyStore().get(conn, ACTION).known_values is None


def test_a_param_in_both_known_values_and_bounds_enum_is_refused(conn: Connection) -> None:
    with pytest.raises(ValueError, match="both known_values"):
        _policy(
            conn,
            known_values={"recipient": LISTED},
            bounds=Bounds(strict_params=False, enum={"recipient": LISTED}),
        )


@pytest.mark.parametrize("bad", ["", "   "])
def test_a_blank_value_is_refused(conn: Connection, bad: str) -> None:
    with pytest.raises(ValueError, match="blank value"):
        _policy(conn, known_values={"recipient": ["ops@example.test", bad]})


def test_the_receipt_column_records_the_match(conn: Connection, config: EngineConfig) -> None:
    _policy(conn, known_values={"recipient": LISTED})
    _held(_decide(conn, config, {"recipient": "attacker@evil.example"}))
    stored = conn.execute(
        "SELECT unlisted_matched_json, reason_code FROM actions_audit ORDER BY id DESC LIMIT 1"
    ).fetchone()
    assert stored["unlisted_matched_json"] == '["recipient"]'
    assert stored["reason_code"] == "unlisted_value"
