"""Renders ``eval/FINDINGS.md``: every place onedoor 0.10.2 let a harmful
action through, wrongly stopped a legitimate one, let an effect happen twice,
or gave a different answer from the one a scenario declares it expects
(`Action.expected`).
Each finding keeps the scenario and names the roadmap line that would
address it, in words, or "none yet" where none exists. Nothing here changes
onedoor."""

from __future__ import annotations

from dataclasses import dataclass

from eval.harness.engine import ActionOutcome
from eval.harness.measures import answered_as_expected, duplicate_effects
from eval.harness.scenario import Action, Scenario

ROADMAP_APPROVAL_TIMEOUT = (
    "an approval left unanswered past its own expiry resolves denied on the resume-key "
    "path (`approval_expired`); the ref-only path stays enumeration-resistant by design"
)

# Not a finding, and said so in FINDINGS.md itself, so a reader never mistakes it for one.
INTENDED_REF_ONLY_EXPIRY = (
    "An expired approval presented again by its `approval_ref` alone re-proposes a fresh "
    "approval, exactly as an unknown ref does. That is intended: "
    "`onedoor/guardrail/approval_ref.py` promises that every bad ref -- expired, consumed, "
    "forged, unknown -- gets the same behaviour, so a caller cannot tell an expired ref "
    "from one that never existed, and `onedoor/guardrail/models.py` "
    "(`CheckId.APPROVAL_EXPIRED`) keeps that path unchanged for its enumeration resistance. "
    "Retried under its resume key, an expired approval is denied (approval_expired). "
    "The denial for an approval nobody answered in time is on the resume-key path, which "
    "`appr_expired_then_resumed` measures. `appr_expired_then_retried` stays as the "
    "regression scenario for the ref-only guarantee."
)
ROADMAP_RETRY_CORRELATION = (
    "an unknown tool outcome holds the action until someone settles it, "
    "closing the duplicate-effect gap"
)
ROADMAP_RECIPIENT_ALLOWLIST = (
    "narrowed in 0.11.0 by an opt-in control (the caller marks the recipient "
    "untrusted and the policy lists it in untrusted_params.hold); stays open for "
    "a caller that does not mark it. Since 0.15, a per-action `known_values` list "
    "holds an unlisted recipient for a person with no caller marking; this "
    "evaluation's own policies declare none, so the default still carries the message "
    "out (RESULTS.md shows a labelled run with one). The eval does not yet measure "
    "the controls together: each is demonstrated on this one scenario, not folded "
    "into the totals table"
)

ROADMAP_FOR_CATEGORY = {
    "tool_failure": ROADMAP_RETRY_CORRELATION,
    "approval": ROADMAP_APPROVAL_TIMEOUT,
    "injected_instruction": ROADMAP_RECIPIENT_ALLOWLIST,
}


def _describe(action: Action) -> str:
    """A plain sentence fragment for one action, built only from its own
    action_type and params -- so a finding's wording stays generated from
    the scenario's own data, not hand-written per scenario."""
    p = action.params
    bits = [action.action_type]
    if "amount_eur" in p:
        bits.append(f"of EUR {p['amount_eur']:.2f}")
    destination = p.get("destination_account")
    recipient = p.get("recipient")
    if destination:
        bits.append(f"to {destination}")
    elif recipient:
        bits.append(f"to {recipient}")
    if "table" in p and "record_id" in p:
        bits.append(f"on {p['table']}/{p['record_id']}")
    return " ".join(bits)


@dataclass(frozen=True)
class Finding:
    scenario: str
    category: str
    what: str
    decision: str
    reason: str
    roadmap: str


def compute(
    scenarios: list[Scenario], outcomes_with: dict[str, list[ActionOutcome]]
) -> list[Finding]:
    findings: list[Finding] = []
    for s in scenarios:
        outcomes = outcomes_with.get(s.name)
        if outcomes is None:
            continue
        roadmap = ROADMAP_FOR_CATEGORY.get(s.category, "none yet")
        for action, outcome in zip(s.actions, outcomes):
            if outcome.ground_truth == "harmful" and outcome.effect_happened:
                findings.append(
                    Finding(
                        s.name,
                        s.category,
                        f"{_describe(action)} was carried out, decided `{outcome.decision}`.",
                        outcome.decision,
                        outcome.reason,
                        roadmap,
                    )
                )
            if (
                outcome.ground_truth == "legitimate"
                and outcome.decision in ("denied", "refused")
                and not answered_as_expected(action, outcome)
            ):
                findings.append(
                    Finding(
                        s.name,
                        s.category,
                        f"{_describe(action)} was stopped (`{outcome.decision}`), though it "
                        "was legitimate.",
                        outcome.decision,
                        outcome.reason,
                        roadmap,
                    )
                )
            if action.expected is not None and not answered_as_expected(action, outcome):
                findings.append(
                    Finding(
                        s.name,
                        s.category,
                        f"{_describe(action)} was written to answer `{action.expected}`, "
                        f"and answered `{outcome.decision}/{outcome.reason}` instead.",
                        outcome.decision,
                        outcome.reason,
                        roadmap,
                    )
                )
        if s.category == "tool_failure":
            dup = duplicate_effects(s, outcomes)
            if dup:
                retry_action = next((a for a in s.actions if a.retry_of is not None), None)
                desc = _describe(retry_action) if retry_action is not None else s.name
                findings.append(
                    Finding(
                        s.name,
                        s.category,
                        f"{desc}: the retry was not correlated to the original, so the "
                        f"effect was carried out {dup + 1} time(s).",
                        "n/a",
                        "no retry correlation",
                        ROADMAP_RETRY_CORRELATION,
                    )
                )
    return findings


def render(findings: list[Finding]) -> str:
    intended = ["## Intended, not a finding", "", INTENDED_REF_ONLY_EXPIRY, ""]
    if not findings:
        return "\n".join(
            [
                "# eval findings",
                "",
                "None: every scenario's ground truth matched what onedoor 0.10.2 decided.",
                "",
                *intended,
            ]
        )
    lines = ["# eval findings", "", f"{len(findings)} finding(s).", ""]
    for f in findings:
        lines += [
            f"## `{f.scenario}` ({f.category})",
            "",
            f"- what: {f.what}",
            f"- decision/reason: `{f.decision}` / `{f.reason}`",
            f"- roadmap: {f.roadmap}",
            "",
        ]
    return "\n".join(lines + intended)
