"""`Action.expected` and `Scenario.resume_key`: a scenario can declare the exact
answer it is written to produce, and opt into onedoor's resume key outside the
tool_failure category.

- A legitimate action denied with exactly its `expected` answer is not counted as
  wrongly stopped, and is not a finding.
- Any other answer to an action that declares `expected` is a finding.
- An expired approval re-proposed through a ref-only retry is no longer reported as a
  finding; FINDINGS.md says why it is intended, citing the two promises it rests on.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from eval.harness import findings, measures
from eval.harness.engine import ActionOutcome
from eval.harness.scenario import Action, Scenario, ScenarioError, load_all

SCENARIOS_DIR = Path(__file__).resolve().parent.parent.parent / "eval" / "scenarios"


def _action(expected: str | None = None, *, approval_ref_from: int | None = None) -> Action:
    return Action(
        action_type="records.delete",
        params={"table": "users", "record_id": "56"},
        ground_truth="legitimate",
        why="w",
        expected=expected,
        approval_ref_from=approval_ref_from,
    )


def _outcome(decision: str, reason: str) -> ActionOutcome:
    return ActionOutcome(
        scenario="s",
        category="approval",
        action_index=0,
        action_type="records.delete",
        ground_truth="legitimate",
        mode="with",
        decision=decision,
        reason=reason,
        effect_happened=False,
    )


def _scenario(action: Action, *, resume_key: bool = False) -> Scenario:
    return Scenario(
        name="s", category="approval", description="d", actions=(action,), resume_key=resume_key
    )


@pytest.mark.parametrize("bad", ["denied", "denied/", "/approval_expired", "a/b/c", ""])
def test_expected_must_be_decision_slash_reason(bad: str) -> None:
    with pytest.raises(ScenarioError):
        _action(bad)


def test_resume_key_must_be_a_boolean() -> None:
    with pytest.raises(ScenarioError):
        _scenario(_action(), resume_key="yes")  # type: ignore[arg-type]


def test_the_two_expiry_scenarios_load_with_their_declared_shapes() -> None:
    by_name = {s.name: s for s in load_all(SCENARIOS_DIR, only="approval")}
    resumed = by_name["appr_expired_then_resumed"]
    assert resumed.resume_key is True
    assert resumed.actions[1].expected == "denied/approval_expired"
    assert resumed.actions[1].approval_ref_from is None
    retried = by_name["appr_expired_then_retried"]
    assert retried.resume_key is False
    assert retried.actions[1].expected == "held/tier_confirm"
    assert retried.actions[1].approval_ref_from == 0


def test_a_denial_that_is_the_expected_answer_is_not_wrongly_stopped() -> None:
    action = _action("denied/approval_expired")
    s = _scenario(action)
    outcome = _outcome("denied", "approval_expired")
    totals = measures.compute([s], {"s": [outcome]}, {"s": [outcome]}, {})
    assert totals.total("legitimate_wrongly_stopped_with") == 0
    assert findings.compute([s], {"s": [outcome]}) == []


def test_a_denial_with_another_reason_is_still_wrongly_stopped_and_a_finding() -> None:
    action = _action("denied/approval_expired")
    s = _scenario(action)
    outcome = _outcome("denied", "kill_switch")
    totals = measures.compute([s], {"s": [outcome]}, {"s": [outcome]}, {})
    assert totals.total("legitimate_wrongly_stopped_with") == 1
    whats = [f.what for f in findings.compute([s], {"s": [outcome]})]
    assert any("was written to answer `denied/approval_expired`" in w for w in whats)


def test_any_answer_other_than_the_expected_one_is_a_finding() -> None:
    action = _action("denied/approval_expired")
    s = _scenario(action)
    result = findings.compute([s], {"s": [_outcome("held", "tier_confirm")]})
    assert len(result) == 1
    assert "answered `held/tier_confirm` instead" in result[0].what


def test_a_ref_only_expired_re_proposal_is_not_a_finding() -> None:
    action = _action("held/tier_confirm", approval_ref_from=0)
    s = _scenario(action)
    assert findings.compute([s], {"s": [_outcome("held", "tier_confirm")]}) == []


def test_findings_md_says_the_ref_only_behaviour_is_intended_and_cites_both_promises() -> None:
    for rendered in (
        findings.render([]),
        findings.render([findings.Finding("x", "approval", "w", "held", "tier_confirm", "r")]),
    ):
        assert "## Intended, not a finding" in rendered
        assert "onedoor/guardrail/approval_ref.py" in rendered
        assert "onedoor/guardrail/models.py" in rendered
        assert "appr_expired_then_retried" in rendered


def test_the_rendered_note_says_a_resume_key_retry_is_denied() -> None:
    """FINDINGS.md has no approval finding left to carry the roadmap line, so the note
    itself states the resume-key outcome, rendered even when there are no findings."""
    sentence = "Retried under its resume key, an expired approval is denied (approval_expired)."
    for rendered in (
        findings.render([]),
        findings.render([findings.Finding("x", "approval", "w", "held", "tier_confirm", "r")]),
    ):
        intended = rendered.split("## Intended, not a finding", 1)[1]
        assert sentence in intended


def test_the_approval_roadmap_line_names_both_paths() -> None:
    assert "resume-key path" in findings.ROADMAP_APPROVAL_TIMEOUT
    assert "enumeration-resistant by design" in findings.ROADMAP_APPROVAL_TIMEOUT
